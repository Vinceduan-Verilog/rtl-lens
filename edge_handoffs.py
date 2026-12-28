"""Separate internal transfer candidates from AXI channel samples.

These are independent pre-edge observations, never an inferred transaction.
"""
import re
from collections import Counter, deque
from decimal import Decimal

import causal_segments
import channel_review
import early_state
import first_anomaly as onset
import reverse_transaction as rev
from consumption_review import _CONFLICT, _SUPPORTED, _gates, _transfer

_BUS = {"aw", "w", "b", "ar", "r"}
_AXI_ID = re.compile(r"(aw|ar|w|r|b)_?id", re.I | re.ASCII)
_SEPARATE_GATE = re.compile(r"(?:aw|ar|b)_?(?:valid|ready|fire)", re.I | re.ASCII)
_INTERNAL = {"default", "out", "in", "issue", "wr", "write", "send", "cmd", "req"}
_CONTROL = ("fence", "end_frame", "end_column", "last", "commit", "advance")
_SKIP = {"APB", "CSR", "ACCESS", "READBACK", "REG_READ", "WRITE", "READ"}


def _fifo(p):
    """Which R/W names may be FIFO ports rather than independent AXI channels?"""
    if p.label.upper() in {"FIFO", "POP", "DEQUEUE", "ENQUEUE", "PUSH"}:
        return {"r", "w"}
    ports = set()
    for name, keys, flag, axi in (
        ("r", {"rp", "rptr", "r_ptr", "pop"}, "empty", {"rresp", "r_resp", "rlast", "r_last"}),
        ("w", {"wp", "wptr", "w_ptr", "push"}, "full", {"wstrb", "w_strb", "wlast", "w_last"}),
    ):
        if p.fields.keys() & keys:
            ports.add(name)
        elif (flag in p.fields and p.get(flag) in (None, 0, 1)
              and p.label.upper() not in {"AXI", "AXI4", "AXI3"} and not p.fields.keys() & axi):
            ports.add(name)
    return ports


def _transfers(probe):
    if probe.phase != "pre" or not probe.scope or not probe.clock or probe.label.upper() in _SKIP:
        return (), ()
    accepted = set(causal_segments._accepted(probe))
    if not accepted:
        return (), ()
    groups = channel_review.groups(probe.fields)
    fifo = _fifo(probe)
    bus = sorted(k for k in (_BUS & accepted) - fifo
                 if groups[k].keys() <= {"valid", "ready", "fire"})
    # A lone fire on a transport probe is not an upstream interface.
    if fifo or groups.keys() & _BUS:
        return (), bus
    inner = sorted(_INTERNAL & accepted)
    if not inner or len(inner) != len(accepted) or len(inner) > 2:
        return (), ()
    # An explicit local write_fire may coexist with a full valid/ready pair.
    # Show both successful gates without fabricating an alias.
    if len(inner) > 1 and ("default" not in inner or not {"valid", "ready"} <= groups["default"].keys()):
        return (), ()
    if "default" in inner and "fire" not in groups["default"] and not any(
            key in probe.fields for key in ("addr", "bytes", "payload", "data") + _CONTROL):
        return (), ()
    if any(k in probe.fields and probe.get(k) != 1 for k in ("active", "advance")):
        return (), ()
    return inner, ()


def _point(p, channels):
    result = dict(line=p.line, time=str(p.tick), clock=p.clock, scope=p.scope,
                  channels=channels)
    for name in ("addr", "awaddr", "araddr", "wstrb"):
        number = p.get(name)
        if number is not None:
            result[name] = hex(number)
    flags = [key for key in _CONTROL if p.get(key) == 1]
    if flags:
        result["controls"] = flags
    return result


def _same_domain(a, b, owners, *, nearby=False):
    if a.clock != b.clock or onset._polarity(a) != onset._polarity(b):
        return False
    left, right = owners[a.line], owners[b.line]
    if left == right:
        return True
    # Independent internal probes need not expose a downstream AXI ID.
    # Corrections still require the same complete, known identity on both rows.
    if not nearby or any(left[k] != right[k] for k in left.keys() & right.keys()):
        return False
    seen = set()
    for k in left.keys() | right.keys():
        name = _AXI_ID.fullmatch(k)
        if name:
            if name[1].lower() in seen or type(left.get(k, right.get(k))) is not int:
                return False
            seen.add(name[1].lower())
        elif k not in left or k not in right:
            return False
    return True


def _compatible(a, b, owners, *, nearby=False):
    if a.scope == b.scope or not _same_domain(a, b, owners, nearby=nearby):
        return False
    # Flat monitor labels have no hierarchy to compare. Qualified paths must
    # be siblings or a parent and child, never different subtrees.
    left, right = (re.split(r"[./:\[]", p.scope) for p in (a, b))
    return left[:-1] == right[:-1] or left[:-1] == right or right[:-1] == left


_LOCAL = re.compile(r"(?:内部|本地|上游|局部|internal|local).{0,16}(?:接纳|消费|握手|accept|fire)", re.I)
_ACTION = re.compile(
    r"(?:(?:消费|接纳|出队|弹出|握手)|"
    r"(?<![a-z_])(?:consumed|accepted|dequeued|handshake|transferred|fire)(?![a-z_]))"
    r"(?!\s*(?:[=：:]|前|后|条件|信号|请求|使能|逻辑|端|侧|者|机会|检查|标志|路径|"
    r"(?:的\s*)?(?:沿|边沿|时|周期|记录|证据|位置|接口|阶段|样本|采样|拍|行)|"
    r"(?:edge|time|cycle|condition|signal|request)s?\b))", re.I | re.ASCII)
_MORE_LINES = re.compile(
    r"\s*行?\s*(?:[/／、,，+&]|和|与|及|到)\s*[Ll第#]?\s*[1-9]\d*(?!\w|\.\d|\s*[fpnum]?s\b)",
    re.I | re.ASCII)
_CAUTION = re.compile(
    r"[?？若或未否待误不没无勿非别]|区分|假设|可能|如果|示例|反例|之前|之后|下一|上一|随后|仅当|"
    r"需要|失败|避免|禁止|严禁|取消|撤销|拒绝|预期|预计|期望|应当|应该|假如|建议|推测|→|->|"
    r"防止|n['’]t\b|"
    r"\b(?:if|no|not|never|may|might|before|after|next|previous|waiting|should|would|could|"
    r"cancel\w*|fail\w*|refus\w*|declin\w*|expect\w*|reject\w*|assum\w*|cannot)\b",
    re.I | re.ASCII)
_AXI = re.compile(r"(?<![a-z0-9_])(aw|ar|w|b|r)(?![a-z0-9_])", re.I)


def _claims(contexts):
    """Only a single affirmative statement bound to one physical log line."""
    import chain_coverage

    for line, texts in contexts.items():
        claims = set()
        for text in dict.fromkeys(texts):
            if text.lstrip().startswith((">", "//")) or not _ACTION.search(text):
                continue
            if (len(text) > 512 or _CAUTION.search(text) or chain_coverage.references(text) != [line]
                    or any(_MORE_LINES.match(text, ref.end())
                           for ref in chain_coverage._INLINE.finditer(text))):
                break
            channels = set(_AXI.findall(text.lower()))
            local = bool(_LOCAL.search(text))
            queue = bool(re.search(r"出队|弹出|dequeued", text, re.I))
            bus = bool(channels or re.search(r"总线|AXI|\bbus\b", text, re.I))
            if len(channels) > 1 or sum((local, queue, bus)) > 1:
                break
            action = "internal" if local else "dequeue" if queue else "bus" if bus else "transfer"
            claims.add((action, next(iter(channels), None)))
        else:
            if len(claims) == 1:
                yield (line, *claims.pop())


def _observations(p):
    """Classify gates independently. FIFO read ports can also use RVALID/RREADY."""
    if p.phase != "pre" or not p.scope or not p.clock or p.label.upper() in _SKIP - {"READ"}:
        return
    groups = channel_review.groups(p.fields)
    fifo = _fifo(p)
    if "r" in fifo and "r" in groups:
        # Keep empty/pop and every ambiguous alias in the FIFO gate check.
        read = {k: v for k, v in p.fields.items() if not _SEPARATE_GATE.fullmatch(k)}
        yield "dequeue", "r", _transfer(read)[0]
    for channel, bits in groups.items():
        if (channel in fifo
                or fifo and channel == "default" and ("r" in groups or p.port != "r")
                or channel in _BUS and bits.keys() - {"valid", "ready", "fire"}):
            continue
        if "pop" in bits or (fifo and channel == "default"):
            action = "dequeue"
        elif channel in _BUS:
            action = "bus"
        elif channel == "default" and groups.keys() & _BUS:
            continue
        else:
            action = "internal"
            if any(k in p.fields and p.get(k) != 1 for k in ("active", "advance")):
                continue
        yield action, channel, _gates(bits)[0]


def _controls(p, name):
    groups = channel_review.groups(p.fields)
    bits = groups.get(name, {})
    if name == "r" and "r" in _fifo(p):
        return {**groups.get("default", {}), **bits}
    return bits


def _correction(p, nearby, owners, action, channel):
    def matching(q):
        return [(name, status) for kind, name, status in _observations(q)
                if action in ("transfer", kind) and channel in (None, name)]

    gates = matching(p)
    if p.phase == "post" and p.label.upper() not in _SKIP:
        kind = "post_sample"
    elif len(gates) == 1 and gates[0][1] == _CONFLICT:
        kind, channel = "blocked", gates[0][0]
    elif not gates and action != "transfer" and any(
            s == _SUPPORTED for _, _, s in _observations(p)):
        kind = "different_source"
    else:
        return
    issue = dict(kind=kind, line=p.line, action=action, channel=channel, time=str(p.tick))
    options = []
    cycle = p.get("cycle")
    controls = _controls(p, channel) if kind == "blocked" else {}
    for q in nearby:
        if q.phase != "pre":
            if (kind == "blocked" and q.scope == p.scope and q.line > p.line
                    and not owners[q.line].items() <= owners[p.line].items()):
                break
            continue
        n = q.get("cycle")
        if kind == "different_source":
            if q.tick != p.tick or n != cycle or not _compatible(p, q, owners):
                continue
        elif q.scope != p.scope:
            continue
        elif kind == "post_sample":
            if q.tick != p.tick or n != cycle or not _same_domain(p, q, owners):
                continue
        elif q.tick <= p.tick:
            continue
        elif (q.label != p.label or not _same_domain(p, q, owners)
              or n != (cycle + 1 if cycle is not None else None)):
            break
        selected = matching(q)
        if kind == "blocked":
            cycle = n
            observed = _controls(q, channel)
            if not selected or controls.keys() - observed.keys() or observed.get("valid") == 0:
                break
            keys = ("payload", "data", "addr", channel + "data", channel + "addr",
                    channel + "_data", channel + "_addr", channel + "_payload")
            if any((k in p.fields or k in q.fields)
                   and (p.get(k) is None or p.get(k) != q.get(k)) for k in keys):
                break
            if selected[0][1] == _CONFLICT:
                continue
            if selected[0][1] != _SUPPORTED:
                break
        options.extend((q, name) for name, status in selected if status == _SUPPORTED)
        if kind == "blocked":
            break
    if len(options) == 1:
        q, name = options[0]
        issue.update(candidate_line=q.line, candidate_time=str(q.tick), candidate_channel=name)
    elif kind == "different_source":
        return
    return issue


def review(rows, samples, cited, witness=None, contexts=None):
    """Bound comparisons to a single continuous epoch per nearby observation."""
    requested = set(cited)
    times = {Decimal(x["claimed"]) for x in (witness or {}).get("items", [])
             if x.get("status") in ("unknown", "contradicted")
             and re.fullmatch(r"[0-9]{1,50}(?:\.[0-9]{1,33})?", x.get("claimed", ""))}
    if not (requested or times) or not samples:
        return {}
    valid = {s["line"] for s in samples}
    groups = rev._window(rows)
    counts = Counter((p.tick, p.clock, p.scope) for p, _ in groups.values() if p.phase == "pre")
    selected, attention, inner_lines = {}, set(), set()
    claims = {line: (action, name) for line, action, name in _claims(contexts or {}) if line in valid}
    corrections = []
    previous = None
    # Neighbourhood hints only. Never pair an address with a data beat.
    recent = deque(maxlen=16)
    for anchor, group in groups.values():
        if previous is group:
            continue
        previous = group
        recent.clear()
        barriers = {p.tick for p in group if p.phase == "@barrier" or p.line not in valid}
        barriers.update(p.tick for p in group if counts[p.tick, p.clock, p.scope] > 1)
        owners = {}
        for p in group:
            owners[p.line], start, end = early_state._context(p)
            if (p.row.get("barrier") or start or end or owners[p.line] is None
                    or "cycle" in p.fields and p.get("cycle") is None):
                barriers.add(p.tick)
        for index, p in enumerate(group):
            if p.tick in barriers:
                recent.clear()
                continue
            if p.line in claims and len(corrections) < 4:
                lo, hi = index, index + 1
                while lo > max(0, index - 16) and group[lo - 1].tick not in barriers:
                    lo -= 1
                while hi < min(len(group), index + 17) and group[hi].tick not in barriers:
                    hi += 1
                issue = _correction(p, group[lo:hi], owners, *claims[p.line])
                if issue:
                    corrections.append(issue)
                    attention.add(p.line)
                    if "candidate_line" in issue:
                        attention.add(issue["candidate_line"])
            inner, bus = _transfers(p)
            if inner:
                recent.append((p, inner))
            if not bus:
                continue
            local_claim = claims.get(p.line, (None,))[0] == "internal"
            claim = p.tick in times or local_claim
            for q, gates in reversed(recent):
                if p.line - q.line > 16:
                    break
                if not (claim or p.line in requested or q.line in requested):
                    continue
                if not _compatible(p, q, owners, nearby=True):
                    continue
                selected[p.line] = (p, bus)
                selected[q.line] = (q, gates)
                inner_lines.add(q.line)
                if claim and q.tick < p.tick:
                    attention.update((q.line, p.line))
                break
    if not selected and not corrections:
        return {}

    def priority(line):
        p = selected[line][0]
        return (line not in attention, not any(p.get(k) == 1 for k in _CONTROL[:3]),
                line not in requested, -line)

    def detail(lines):
        chosen = sorted(sorted(lines, key=priority)[:4])
        return [_point(*selected[n]) for n in chosen]

    return dict(status="inspect", partial=True, internal=detail(inner_lines),
                **({"corrections": corrections} if corrections else {}),
                bus=detail(selected.keys() - inner_lines), check_lines=sorted(attention)[:8],
                omitted=max(len(inner_lines)-4, 0) + max(len(selected)-len(inner_lines)-4, 0),
                scope="Nearby independent pre-edge samples. Verify scope and RTL gating before using "
                      "a bus time for a local assertion. No ownership, order or AW/W pairing inferred.")
