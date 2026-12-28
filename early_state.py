"""Inspect earlier state observations without inferring an RTL contract or causality."""

import re
from collections import Counter, deque
from functools import lru_cache
from itertools import islice

import channel_review
import first_anomaly as onset
import reverse_transaction as rev
import stalled_state
from reset_barrier import affects, marker


_EXPECTED = re.compile(r"(?:expected|exp|golden)(?:_(.+))?|(.+)_(?:expected|exp|golden)")
_INSTANCE = re.compile(r"inst(?:ance)?(?:_id)?", re.I | re.ASCII)
_SKIP = onset._TIME | onset._TASK | {
    "t", "ts", "scope", "sample", "phase", "clock", "clk", "domain", "edge", "event",
    "time_ps", "time_ns", "time_fs", "time_us", "time_ms", "time_s", "launch", "go", "advance",
}
_BAD = re.compile(
    r"异常|偏离|偏差|不符|不一致|错值|出错|失败|错位|提前|错误|"
    r"\b(?:unexpected|divergence|mismatch|wrong|incorrect|failed|failure|error|anomaly)\b(?!\s*=)",
    re.I | re.ASCII,
)
_CHANGE = re.compile(r"改变|变化|递增|递减|推进|跳变|更新|变为|changed|advanced|updated", re.I)
_WAIT = re.compile(r"阻塞|反压|背压|未握手|未消费|未接纳|stall|blocked|backpressure", re.I)
_NEGATED = re.compile(
    r"未见|未发现|未出现|未观察|(?:无|未)(?:异常|偏差|错误|出错|失败|偏离)|正常|没有|并非|未变|不变|不应|未发生|"
    r"\b(?:no|unchanged|normal)\b", re.I | re.ASCII,
)
_LAUNCH = {"go", "launch"}
_NOTE = ("Independent sampled leads only. Check expected-field semantics, ownership, skipped "
         "edges and RTL enables. A later post may be delayed. Neither a global first error, "
         "same-edge update nor a link to an external failure is established.")


def _context(p):
    owner, start, end = onset._context(p, "", {})
    # Shared monitors may name the producer separately from the probe scope.
    flags = set()
    for key, raw in p.fields.items():
        if key.lower() in _LAUNCH:
            flags.add(p.get(key))
        elif owner is not None and _INSTANCE.fullmatch(key):
            value = onset._number_of(raw)
            if value is None and (not rev._known(raw) or raw[:1].isdigit()):
                owner = None
            else:
                owner[key] = raw if value is None else value
    if p.label.lower() in _LAUNCH:
        flags.add(1)
    if len(flags) > 1 or not flags <= {0, 1}:
        owner = None
    return owner, start or 1 in flags, end


def _batches(group):
    """Keep each consecutive local history. Never resume an old ID after reuse."""
    counts = Counter((p.scope, p.tick, p.phase) for p in group if p.phase in ("pre", "post"))
    barriers = [p for p in group if p.phase == "@barrier" or p.row.get("barrier") or (
        onset._task_marker(p) or p.label.lower() in _LAUNCH
        or any(k.lower() in _LAUNCH and p.get(k) != 0 for k in p.fields))]
    active = {}
    for p in group:
        if not p.scope or p.phase == "@barrier":
            continue
        batch, previous, cycle = active.pop(p.scope, ([], None, None))
        owner, start, end = _context(p)
        key = p.clock, onset._polarity(p), owner
        n = p.get("cycle")
        left = batch[-1].tick if batch else p.tick
        # A scoped task marker starts its own history but fences related probes.
        def blocked(b):
            return (b.phase == "@barrier" or b.row.get("barrier") or b.scope != p.scope) and affects(b.scope, p.scope)

        boundary = any(left <= b.tick <= p.tick and blocked(b) for b in barriers)
        safe = (owner is not None and counts[p.scope, p.tick, p.phase] == 1
                and ("cycle" not in p.fields or n is not None)
                and not (boundary and any(b.tick == p.tick and blocked(b)
                                          for b in barriers)))
        if batch:
            prior = batch[-1]
            gap = (n is not None and cycle is not None and n != cycle + (p.phase == "pre"))
            if (boundary or start or key != previous or not safe or gap
                    or p.phase == "pre" and prior.tick == p.tick):
                yield batch
                batch, cycle = [], None
        if not safe:
            continue
        batch.append(p)
        if end:
            yield batch
        else:
            active[p.scope] = batch, key, n if p.phase == "pre" or n is not None else cycle
    for batch, _, _ in active.values():
        yield batch


def _observed(p, field):
    return onset._number_of(p.fields.get(field))


def _mismatch(p):
    """Pair literal expected and observed columns on the same row only."""
    pairs, matched = [], set()
    for name in p.fields:
        expected = _EXPECTED.fullmatch(name)
        if not expected or len(name) > 64:
            continue
        stem = expected[1] or expected[2]
        aliases = ("actual", "got", "observed") if not stem else (
            stem, "actual_" + stem, "got_" + stem, "observed_" + stem, stem + "_actual")
        found = [k for k in aliases if k in p.fields]
        if len(found) > 1:
            return
        if found and len(found[0]) <= 64:
            field = found[0]
            if field in matched:
                return
            matched.add(field)
            left, right = _observed(p, field), _observed(p, name)
            if left is not None and right is not None and left != right:
                pairs.append(dict(field=field, value=hex(left), reference=name, expected=hex(right)))
    if len(pairs) == 1:
        return pairs[0]


@lru_cache(maxsize=512)
def _state_field(field):
    return not (field.lower() in _SKIP or onset._IDENTITY.fullmatch(field)
                or _INSTANCE.fullmatch(field) or onset._CONTROL.fullmatch(field)
                or _EXPECTED.fullmatch(field) or marker(field)
                or stalled_state.ACCEPT.fullmatch(field.lower()) or channel_review.groups({field: 0}))


def _blocked_change(p, q):
    gate = stalled_state.offer(p)
    if not gate or gate[1] or q.phase not in ("pre", "post") or onset._task_marker(q):
        return
    if q.phase == "pre" and ("cycle" in p.fields) != ("cycle" in q.fields):
        return
    changes = {}
    for field in p.fields.keys() & q.fields.keys():
        if len(field) > 64 or not _state_field(field):
            continue
        old, new = _observed(p, field), _observed(q, field)
        if old is not None and new is not None and old != new:
            changes[field] = old, new
            if len(changes) > 3:
                return
    field = stalled_state.primary(changes, p, q, gate[0])
    if field:
        old, new = changes[field]
        return dict(field=field, before=hex(old), value=hex(new), before_line=p.line,
                    timing="same_tick" if p.tick == q.tick else "later_sample")


def _earlier(batch, claims):
    """Search only for an observed value specifically called abnormal later."""
    for i, p in enumerate(batch):
        if p.line not in claims:
            continue
        fields, phase = claims[p.line]
        if len(fields) > 8 or phase and phase != p.phase:
            continue
        hits = []
        for field, value in fields.items():
            if _observed(p, field) != value:
                continue
            first = None
            for j in range(i - 1, -1, -1):
                q = batch[j]
                if field not in q.fields:
                    continue
                old = _observed(q, field)
                if old is None or old != value:
                    break
                first = j
            if first is not None:
                hits.append((first, dict(field=field, value=hex(value), later_line=p.line)))
        if len(hits) == 1:
            yield hits[0]


def _following_post(batch, i, item):
    if i + 1 >= len(batch) or batch[i + 1].phase != "post" or (
            i + 2 < len(batch) and batch[i + 2].phase == "post"):
        return
    post = batch[i + 1]
    if item["kind"] == "blocked_change" and not stalled_state.related_post(
            batch[i - 1], post, item["field"]):
        return
    return post


def _rank(change):
    turns = change.get("turns", {})
    return "decrease" in turns, "changed_choice" in turns, "single_to_many" in turns


def _leads(batch, claims, cited, failures):
    if cited and not any(p.line in cited for p in batch):
        return
    launch = _context(batch[0])[1]
    last_failure = max((p.line for p in batch if p.line in failures), default=batch[-1].line)
    found = {}

    def add(i, kind, detail, key=None):
        p = batch[i]
        item = dict(kind=kind, sample=p.phase, **p.at(), **detail)
        if launch:
            item["start_line"] = batch[0].line
        if p.phase == "post":
            item["post_line"] = p.line
        elif post := _following_post(batch, i, item):
            item["post_line"] = post.line
            if _observed(post, item["field"]) is not None:
                item["post_value"] = hex(_observed(post, item["field"]))
        if "later_line" not in item:
            for later in batch[i + 1:]:
                if later.line in failures and later.tick > p.tick:
                    item["later_line"] = later.line
                    break
        found[key or kind] = item

    resume, secondary = 1, None
    for i, p in enumerate(batch):
        if p.line > last_failure:
            break
        if "sampled_difference" not in found:
            diff = _mismatch(p)
            if diff:
                add(i, "sampled_difference", diff)
        if i >= resume and not (
                p.phase == "post" and i + 1 < len(batch) and batch[i + 1].phase == "post"):
            change = _blocked_change(batch[i - 1], p)
            if change:
                turns, resume = stalled_state.turns(batch, i - 1, change["field"], last_failure, cited)
                if turns:
                    change["turns"] = turns
                if "blocked_change" not in found:
                    add(i, "blocked_change", change)
                elif secondary is None or _rank(change) >= _rank(secondary[1]):
                    # Keep a separate witness. Prefer a later decrease with competition.
                    secondary = i, change
    if secondary:
        add(secondary[0], "blocked_change", secondary[1], key="later_stall")
    for i, detail in _earlier(batch, claims):
        if not any(x["line"] == batch[i].line and x["field"] == detail["field"]
                   for x in found.values()):
            add(i, "earlier_value", detail)
        break
    yield from found.values()


def _descriptions(text):
    # Timeline queries have no draft. Keep the report parser out of those reads.
    if not text:
        return {}, set(), set()
    import chain_coverage

    mentions = chain_coverage._mentions(text, annotate=False)
    failures, changed = set(), set()
    for n, contexts in chain_coverage._clauses(mentions).items():
        for text, targets in contexts:
            if (len(targets) != 1 or onset._DOUBT.search(text) or _NEGATED.search(text)
                    or text.lstrip().startswith((">", "//"))):
                continue
            if _BAD.search(text):
                failures.add(n)
            if _WAIT.search(text) and _CHANGE.search(text):
                changed.add(n)
    return mentions, failures, changed


def review(samples, draft="", *, window_index=None):
    """Use trusted, unmapped samples only. Never stitch across missing physical rows."""
    if not samples:
        return {}
    text = draft if isinstance(draft, str) and len(draft) <= 32768 else ""
    mentions, failures, changed = _descriptions(text)
    claims = {}
    for line, fields, phase in islice(onset._claims(text), 8):
        # Competing claims for one physical row need an explicit first.field.
        claims[line] = (fields, phase) if line not in claims else ({}, None)
    groups = rev._window(deque(samples, maxlen=512)) if window_index is None else window_index
    previous = None
    leads = []
    for _, group in groups.values():
        if previous is group:
            continue
        previous = group
        for batch in _batches(group):
            leads.extend(_leads(batch, claims, mentions, failures))
    if not leads:
        return {}
    leads.sort(key=lambda x: x["line"])
    items = leads[:3]
    if not text and len(leads) > 3:
        # Give the initial timeline a later witness even across separate tasks.
        stalls = [x for x in leads if x["kind"] == "blocked_change"]
        if len(stalls) >= 2:
            latest = max(stalls[1:], key=lambda x: (_rank(x), x["line"]))
            others = [x for x in leads if x is not stalls[0] and x is not latest]
            extra = next((x for x in others if x["kind"] == "sampled_difference"), others[0])
            items = sorted((stalls[0], latest, extra), key=lambda x: x["line"])
    missing = sorted({item["line"] for item in items if item["line"] not in failures
                      and not (item["kind"] == "blocked_change" and item["line"] in changed)})
    return dict(status="inspect", partial=True, items=items, missing_lines=missing,
                omitted=len(leads) - len(items), scope=_NOTE)


def hint(report):
    """Only positive physical line numbers enter Stop feedback."""
    notes = []
    for item in report.get("items", ()):
        n = item.get("line")
        turns = item.get("turns", {})
        if not rev._line(n) or (n not in report.get("missing_lines", ()) and not turns.get("missing")):
            continue
        lead = f"日志 L{n}"
        before = item.get("before_line")
        later = item.get("later_line")
        if notes:
            if item.get("kind") == "blocked_change" and rev._line(before):
                notes.append(f"另查日志 L{before} 阻塞后 L{n} 的变化" + stalled_state.hint(turns))
                break
            continue
        if item.get("kind") == "blocked_change" and rev._line(before):
            lead = f"日志 L{before} 阻塞，L{n} 采到变化，核实保持条件和采样间隔"
        elif item.get("kind") == "earlier_value" and rev._line(later):
            lead += f" 已见 L{later} 所述值，核实何时应生效"
        else:
            lead += " 实测与预期字段不同，核实适用条件"
        start, post = item.get("start_line"), item.get("post_line")
        if rev._line(start):
            lead += f"，回查启动 L{start}"
        if rev._line(post):
            lead += f"，核对沿后 L{post}"
        if rev._line(later) and item.get("kind") != "earlier_value":
            lead += f"，对照答卷所述 L{later}"
        notes.append(lead + stalled_state.hint(turns))
    return "。".join(notes) + "。区分潜在偏离与后续外部失败，勿据此断定根因。" if notes else ""
