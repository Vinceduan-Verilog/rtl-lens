"""Review a bounded sampled FIFO crossing. No inferred edges or RTL ownership."""

import re
from collections import defaultdict, deque
from itertools import groupby, islice

import reverse_transaction as rev
from consumption_review import _CONFLICT, _SUPPORTED
from reset_barrier import affects
from transaction_selfcheck import _literal

_TAGS = ("txn", "token", "tag")
# A matching job number is insufficient to identify one FIFO entry.
_CONTEXT = ("epoch", "generation", "txn_id", "transaction", "transaction_id", "job",
            "job_id", "task", "task_id", "run_id", "seq", "seq_id", "channel", "channel_id")
_PAYLOAD = ("header", "data", "detail")
_IDS = ("pointer", "slot", *_TAGS)
_STATE = ("busy", "done", "error", "status", "state", "flags", "pending", "count",
          "busy_bits", "done_bits", "error_bits", "hits", "fault", "code", "irq",
          "busy_reg", "done_reg", "error_reg")
_RECORD = re.compile(r"record_?([0-9]{1,5})")
_ALIASES = {"data": ("data", "payload"), "header": ("header", "hdr"), "detail": ("detail",)}


def _fields(p):
    """Keep header and detail separate. Never decode an undocumented layout."""
    out = {}
    for key in (*_TAGS, *_CONTEXT, "ch", "id", "slot"):
        if key in p.fields:
            out[key] = _literal(p.fields[key]) if key in _TAGS or key in _CONTEXT else p.get(key)
    for key, value in p.fields.items():
        if key.lower() in rev._FIFO_CONTEXT:
            out[key] = _literal(value)
    for key, aliases in _ALIASES.items():
        names = set(aliases)
        if p.port in ("r", "w"):
            names.update(p.port + sep + name for name in aliases for sep in ("", "_"))
            if key == "data":
                names.update(k for k in p.fields if k.endswith("_" + p.port + "data"))
        present = names & p.fields.keys()
        if present:
            out[key] = p.get(next(iter(present))) if len(present) == 1 else None
    if p.port in ("r", "w"):
        names = {p.port + suffix for suffix in ("p", "ptr", "_ptr")} & p.fields.keys()
        if names:
            out["pointer"] = p.get(next(iter(names))) if len(names) == 1 else None
    return out


def _blocked(p):
    if p.gate != _CONFLICT or p.get("fire") == 1:
        return ()
    bits = {k: p.get(k) for k in ("valid", "ready", "fire", "empty", "pop", "full", "push")}
    for key in ("valid", "ready"):
        if bits[key] is None:
            bits[key] = next((p.get(n) for n in (p.port+key, p.port+"_"+key) if n in p.fields), None)
    if bits["valid"] == bits["ready"] == 1:
        return ()
    return tuple(k for k, v in bits.items() if v == int(k in ("empty", "full")))


def _sync(w, reads):
    """Only use observed, ordered first and second stage matches on an isolated write."""
    ptr = w.get("wg_next")
    if ptr is None:
        return False
    first = second = False
    for p in reads:
        a, b = p.get("wg_r1"), p.get("wg_r2")
        if a is None or b is None or (first and a != ptr) or (second and b != ptr):
            return False
        if b == ptr and not first:
            return False
        first, second = a == ptr, b == ptr
    return second


def _compare(w, waits, r, isolated):
    points = [w, *waits, r]
    values = [_fields(p) for p in points]
    keys = set().union(*values)
    reasons = []
    basis = []
    for key in sorted(keys):
        observed = {v.get(key) for v in values}
        if None in observed or len(observed) != 1:
            reasons.append(key + "_missing_or_changed")
        else:
            basis.append(key)
    if isolated and "wg_next" in w.fields and any("wg_r2" in p.fields for p in points):
        if _sync(w, points[1:]):
            basis.append("sync1_then_sync2")
        else:
            reasons.append("sync_unresolved")
    if not set(basis).intersection((*_IDS, "sync1_then_sync2")):
        reasons.append("identity_missing")
    if not set(basis).intersection(_PAYLOAD):
        reasons.append("payload_missing")
    if any(not rev._same_clock(p, r) for p in waits) or w.tick >= points[1].tick:
        reasons.append("clock_or_order")
    return basis, reasons


def _distinct(a, b):
    """Payload cannot disambiguate two outstanding writes."""
    keys = set(_IDS) & a.keys() & b.keys()
    return bool(keys) and all(a[k] is not None and b[k] is not None and a[k] != b[k] for k in keys)


def _paths(probes):
    ports = defaultdict(list)
    boundaries = list(rev._fifo_fences(probes))
    for p in probes:
        if p.port:
            ports[p.scope].append(p)
    for scope, stream in ports.items():
        if not any(p.port == "w" for p in stream) or not any(p.port == "r" for p in stream):
            continue
        # Avoid treating AXI channels on unrelated clocks as a FIFO.
        if not any(p.label.upper() in rev._READS | rev._WRITES | {"FIFO"}
                   or p.fields.keys() & {"wp", "rp", "wg_next", "wg_r2", "empty", "full",
                                         "push", "pop", "wptr", "rptr"} for p in stream):
            continue
        queue, waits = deque(), []
        fences = deque((p.tick, hard) for p, hard in boundaries if affects(p.scope, scope))
        ids = {p.line: _fields(p) for p in stream if p.port == "w"}
        isolated = True
        for _, group in groupby(stream, key=lambda p: p.tick):
            batch = list(group)
            p = batch[0]
            skip = False
            while fences and fences[0][0] <= p.tick:
                at, hard = fences.popleft()
                skip |= hard and at == p.tick
                queue.clear()
                waits.clear()
            if (skip or len(batch) != 1 or p.port == "?" or
                    (p.gate != _SUPPORTED and not _blocked(p))):
                queue.clear()
                waits.clear()
                continue
            if p.port == "w":
                if p.gate == _SUPPORTED:
                    isolated = not queue
                    queue.append(p)
                continue
            if not queue:
                continue
            if p.gate == _CONFLICT:
                waits.append(p)
                continue
            w = queue.popleft()
            if w.clock == p.clock:
                queue.clear()
                waits.clear()
                continue
            opts = [q for q in queue if not rev._same_clock(w, q)
                    or not _distinct(ids[w.line], ids[q.line])]
            basis, gaps = _compare(w, waits, p, isolated)
            if opts:
                gaps.append("ambiguous_writes")
            if gaps:
                queue.clear()
            yield w, waits, p, opts, basis, gaps
            waits = []


def _state_keys(p):
    return any(k in _STATE or _RECORD.fullmatch(k) for k in p.fields)


def _record(post, identity):
    """A data match can suggest a record index, never a packed channel layout."""
    records = [(int(m[1]), k, post.get(k)) for k in post.fields if (m := _RECORD.fullmatch(k))]
    if not records:
        return None, ""
    detail = identity.get("detail")
    if not detail:
        return None, "record_needs_nonzero_detail"
    matches = [(i, k) for i, k, v in records if v == detail]
    if (len(matches) != 1 or len({i for i, _, _ in records}) != len(records)
            or any(v is None for _, _, v in records)):
        return None, "record_ambiguous_or_missing"
    if "ch" in identity and identity["ch"] != matches[0][0]:
        return None, "check_record_index"
    return matches[0], ""


def _state(probes, read):
    """Adjacent state observations are leads. A later post has no implied NBA time."""
    after = [q for q in probes if q.tick > read.tick]
    ticks = {read.tick}
    if after:
        ticks.add(after[0].tick)
    nearby = [q for q in probes if q.tick in ticks and rev._near(read, q)]
    posts = [q for q in nearby if q.phase == "post" and q.line > read.line
             and _state_keys(q)]
    posts = [q for q in posts if q.tick == read.tick] or posts
    if len(posts) != 1:
        return {}, "ambiguous_state" if posts else "state_missing"
    post = posts[0]
    peers = [q for q in probes if q.tick == read.tick and q.port == "r"
             and not _blocked(q) and rev._near(q, post)]
    if len(peers) != 1:
        return {}, "ambiguous_consumer"
    before = [q for q in nearby if q.phase == "pre" and q.scope == post.scope
              and q.tick == read.tick and q.line < post.line]
    if len(before) > 1:
        return {}, "ambiguous_state"
    if post.tick != read.tick and any(q.tick == post.tick and q.phase == "pre" for q in nearby):
        return {}, "intervening_pre"
    identity = _fields(read)
    record, reason = _record(post, identity)
    if reason:
        return {}, reason
    basis = set()
    if record:
        basis.add("record_detail")
    for p in [*before, post]:
        other = _fields(p)
        for key in other.keys() & identity.keys():
            if other[key] is None or identity[key] != other[key]:
                return {}, "state_identity_changed"
            if (key not in _CONTEXT and key.lower() not in rev._FIFO_CONTEXT
                    and p is not read and (key != "detail" or other[key] != 0)):
                basis.add(key)
    state = dict(post=post.line, timing="same_tick" if post.tick == read.tick else "later_candidate",
                 basis=sorted(basis))
    if record:
        state["record_index"] = record[0]
    if before:
        pre = before[0]
        state["pre"] = pre.line
        changed = {}
        fields = [(record[1], "record")] if record else []
        flags = [k for k in post.fields if k.endswith("_valid")]
        if len(flags) == 1:
            fields.append((flags[0], "valid_field"))
        fields.extend((k, k) for k in _STATE)
        for key, label in fields:
            a, b = pre.get(key), post.get(key)
            if a is not None and b is not None and a != b:
                changed[label] = [hex(a), hex(b)]
                if len(changed) == 3:
                    break
        if changed:
            state["changed"] = changed
    if record and "record" not in state.get("changed", {}):
        return state, "record_delta_unobserved"
    if not basis or post.scope not in (read.scope, read.scope.rpartition(".")[0]):
        return state, "verify_state_link"
    return state, "" if state.get("changed") else "state_delta_unobserved"


def _epochs(samples, window_index=None):
    previous = None
    groups = rev._window(samples) if window_index is None else window_index
    for _, window in groups.values():
        if previous is window:
            continue
        previous = window
        barriers = {p.tick for p in window if p.phase == "@barrier" or p.row.get("barrier")}
        for blocked, group in groupby(window, lambda p: p.tick in barriers):
            if not blocked:
                yield list(group)


def _repeated(group, write):
    """Count equal sampled payloads in the same FIFO epoch, irrespective of pointer."""
    target = _fields(write)
    signature = {k: target[k] for k in _PAYLOAD if k in target}
    count = 0
    for p in group:
        if p.scope == write.scope and p.port == "w" and p.gate == _SUPPORTED:
            other = _fields(p)
            if all(other.get(k) == v for k, v in signature.items()):
                count += 1
    return count


def _select(paths, cited, ports):
    if not cited:
        return paths
    # A later read without a fresh write must never fall back to an older pair.
    hits = [item for item in paths if item[3].line in cited]
    if hits or any(p.line in cited and p.port == "r" and p.gate == _SUPPORTED for p in ports):
        return hits
    hits = [item for item in paths if cited.intersection(
        p.line for p in (item[1], *item[2], *item[4]))]
    if hits or any(p.line in cited for p in ports):
        return hits
    states = []
    for item in paths:
        state, _ = _state(item[0], item[3])
        if cited.intersection((state.get("pre"), state.get("post"))):
            states.append(item)
    return states


def _routes(selected):
    """Keep the sampled leads separate, without assigning ownership or post state."""
    routes = []
    for _, write, waits, read, alternatives, _, gaps in selected[:4]:
        route = dict(read=read.line)
        if alternatives or gaps:
            route["unresolved"] = True
        else:
            route["write"] = write.line
            if waits:
                # Only endpoints and the count. Physical lines in between can
                # be from unrelated streams, and ticks may have been omitted.
                route["blocked"] = dict(first=waits[0].line, last=waits[-1].line, samples=len(waits))
        routes.append(route)
    result = dict(status="ambiguous", partial=True, gaps=["multiple_paths"],
                  reads=[r["read"] for r in routes], total=len(selected), routes=routes,
                  scope="Separate sampled leads only. Check instance, reuse and destination enable.")
    if len(selected) > len(routes):
        result["omitted_routes"] = len(selected) - len(routes)
    return result


def review(samples, draft="", *, window_index=None):
    """Inspect one unambiguous sampled path. Citations never resolve conflicting writes."""
    if not samples:
        return {}
    rows = list(islice(samples, 513))
    if len(rows) > 512 or any(not isinstance(r, dict) for r in rows):
        return {}
    if not isinstance(draft, str) or len(draft) > 32768:
        return {}
    groups = list(_epochs(rows, window_index))
    paths = [(group, *path) for group in groups for path in _paths(group)]
    if not paths:
        return {}
    cited = set()
    if draft:
        import chain_coverage

        cited.update(chain_coverage._mentions(draft))
    ports = [p for group in groups for p in group if p.port in ("r", "w")]
    selected = _select(paths, cited, ports)
    if not selected:
        return {}
    if len(selected) != 1:
        return _routes(selected)
    group, w, waits, r, opts, basis, gaps = selected[0]
    if gaps:
        return dict(status="ambiguous" if opts else "inconclusive", partial=True,
                    write_candidates=[p.line for p in (w, *opts[:3])],
                    consume=r.line, gaps=gaps, basis=basis)
    result = dict(status="candidate", partial=True, write=w.line, consume=r.line,
                  basis=basis, gaps=[], blocked=[])
    repeated = _repeated(group, w)
    if repeated > 1:
        result["equal_payload_writes"] = repeated
    for gates, run in groupby(waits, _blocked):
        items = list(run)
        result["blocked"].append(dict(line=items[0].line, through=items[-1].line,
                                      count=len(items), by=list(gates), matching_bits=True))
    if len(result["blocked"]) > 4:
        result["omitted_runs"] = len(result["blocked"]) - 4
        result["blocked"] = result["blocked"][:2] + result["blocked"][-2:]
    state, gap = _state(group, r)
    if state:
        result["state"] = state
    if gap:
        result["gaps"].append(gap)
    result["scope"] = ("Sampled candidates only. Check missing edges, FIFO reuse and RTL enables. "
                       "Matching bits do not establish ownership. Later post cannot date an update.")
    return result


def hint(report):
    """Only emit fixed terms and validated physical line numbers."""
    if not isinstance(report, dict) or not report:
        return ""
    if report.get("status") == "ambiguous":
        routes = report.get("routes")
        for route in routes[:4] if isinstance(routes, list) else ():
            if not isinstance(route, dict) or route.get("unresolved"):
                continue
            wait = route.get("blocked")
            if not isinstance(wait, dict):
                continue
            w, r = route.get("write"), route.get("read")
            a, b = wait.get("first"), wait.get("last")
            if all(rev._line(v) for v in (w, r, a, b)) and w < a <= b < r:
                stops = f"L{a}" if a == b else f"L{a}、L{b}"
                return (f"CDC 有多条候选。分开核对 L{w} 写、{stops} 位值可见但阻塞、"
                        f"L{r} 读握手与其他路径，勿凭载荷认定归属。")
        return "CDC 有多条候选，请分实例核对指针、载荷和实际握手，勿凭相同数据认定归属。"
    if report.get("status") == "inconclusive":
        return "CDC 身份证据不足，请逐沿核对指针、header 和 detail，勿凭单一载荷认定归属。"
    w, r = report.get("write"), report.get("consume")
    if report.get("status") != "candidate" or not rev._line(w) or not rev._line(r):
        return ""
    parts = [f"CDC 候选 L{w} 写握手"]
    blocked = report.get("blocked")
    if isinstance(blocked, list) and blocked and isinstance(blocked[0], dict):
        start = blocked[0].get("line")
        if rev._line(start):
            parts.append(f"L{start} 读口位值可见但受阻")
    parts.append(f"L{r} 读握手")
    if report.get("equal_payload_writes"):
        parts.append("同载荷多次写入，须核对槽位复用")
    state = report.get("state", {})
    if isinstance(state, dict) and rev._line(state.get("post")):
        when = "同刻" if state.get("timing") == "same_tick" else "稍后"
        point = "post 详情匹配，核实是否新写入" if type(state.get("record_index")) is int else "post 待核实"
        parts.append(f"L{state['post']} {when} {point}")
    return "，".join(parts) + "。请核对指针、载荷及落账使能。"
