"""Check the first observed mismatch separately from a value's first use."""

import re
from collections import Counter, defaultdict
from itertools import islice

import channel_review
import reverse_transaction as rev
from numeric_evidence import FIELD_NAME, UNSIGNED_WORD, unsigned_text
from reset_barrier import affects
from sample_check import _number
from transaction_selfcheck import _POLARITY
from transaction_trace import _MAX_INTEGER

SCHEMA = {
    "type": "object", "required": ["field", "expected"], "additionalProperties": False,
    "description": (
        "Check anchor as the first sampled mismatch against one constant expected value. "
        "Omit start to look back in the same task or set it to the first line where the "
        "expectation applies. Requires scope, clock/domain and pre/post sample. "
        "Earlier candidates outside start cannot prove a mismatch."
    ),
    "properties": {
        "field": {"type": "string", "pattern": "^" + FIELD_NAME + "$"},
        "expected": {"type": ["integer", "string"], "minimum": 0, "maximum": _MAX_INTEGER,
                     "minLength": 1, "maxLength": 258, "description": "Unsigned decimal, 0x or 0b."},
        "start": {"type": "integer", "minimum": 1, "maximum": _MAX_INTEGER},
        "expand": {"type": "boolean", "default": True,
                   "description": "If the range opens with a mismatch, inspect older samples "
                                  "as leads. False keeps start as a hard lower bound."},
    },
}
_FIRST = re.compile(
    r"(?:首[次个处拍笔]|第一[次个处拍笔]|最早)\s{0,8}(?:(?:已(?:经)?|可)?"
    r"(?:(?:采样|观测|观察|捕获|记录|检测)到?|看到|出现|发生|见))?的?\s{0,8}"
    r"(?:异常|错误|出错|不符|不一致|偏离|错值|偏差)|"
    r"\b(?:first|earliest)\s+(?:(?:visible|observed|sampled|recorded)\s+)?"
    r"(?:bad|incorrect|wrong|error|anomal(?:y|ous)|mismatch|divergence|fault)\b", re.I | re.ASCII,
)
_DOUBT = re.compile(
    r"不是|并非|不算|并不|未必|不能|无法|不确定|假设|如果|可能|示例|反例|例如|是否|[?？]|"
    r"疑似|假定|假如|非\s*(?:首|第一|最早)|(?:无|没有|未曾|未)"
    r"(?:出现|发生|发现|见到|(?:采样|观测|观察|捕获|记录|检测)到?)?\s*(?:首|第一|最早)|"
    r"\b(?:not|never|if|example|assume|maybe|might|could)\b", re.I | re.ASCII,
)
_ASSIGN = re.compile(
    rf"(?<![\w.$])({FIELD_NAME})\s*[=:：为]\s*({UNSIGNED_WORD})"
    r"(?![\w'…]|\.\d|\.\.|\s*[+*/^]|\s*-\s*\d)", re.I | re.ASCII,
)
_PHASE = re.compile(r"沿前|沿后|\b(?:pre|post)\b", re.I | re.ASCII)
_NORMAL = re.compile(r"正常|未变|不变|符合预期|\b(?:unchanged|normal|stable|as expected)\b",
                     re.I | re.ASCII)
_TIME = {"fs", "ps", "ns", "us", "ms", "s", "time", "timestamp", "cycle"}
_IDENTITY = re.compile(
    r"(?:id|ch|channel|slot|tag|token|epoch|generation|seq|transaction|txn|task|job|case|stage|"
    r"test|desc|descriptor|run)(?:_id)?|(?:cmd|request|req)_id|(?:ar|aw|r|b|w)_?id|cfg_?\d+",
    re.I | re.ASCII,
)
_START = {"start", "task_start", "txn_start", "job_start", "cmd_start", "new_task",
          "transaction_start", "start_i", "start_o"}
_END = {"task_end", "txn_end", "job_end", "transaction_end", "task_done",
        "job_done", "txn_done", "abort", "aborted", "cancel", "cancelled", "done",
        "abort_i", "cancel_i", "done_o"}
_TASK = _START | _END
_CONTROL = re.compile(
    r"(?:(?:ar|aw|r|b|w)id|(?:\w+_)?(?:load|init|idle|busy|active|full|push|en|enable))",
    re.I | re.ASCII,
)
_SCOPE = ("Observed samples only. Verify transaction boundaries, skipped edges and RTL. "
          "Distinguish an earlier value from its first use. No global first or cause inferred.")


def validate(spec, anchor=None):
    if not rev._line(anchor):
        raise ValueError("Supply a physical anchor line with first.")
    if (not isinstance(spec, dict) or spec.keys() - SCHEMA["properties"].keys()
            or not isinstance(spec.get("field"), str)
            or not re.fullmatch(FIELD_NAME, spec["field"])):
        raise ValueError("Supply first.field, first.expected and optional first.start.")
    value = spec.get("expected")
    if not ((type(value) is int and 0 <= value <= _MAX_INTEGER)
            or (type(value) is str and len(value) <= 258 and unsigned_text(value) is not None)):
        raise ValueError("Use a known unsigned expected value. Quote wide values.")
    if "start" in spec and (not rev._line(spec["start"]) or spec["start"] > anchor):
        raise ValueError("Use an inclusive first.start line at or before anchor.")
    if "expand" in spec and type(spec["expand"]) is not bool:
        raise ValueError("Use a boolean first.expand to enable or disable lookback before start.")


def _claims(draft):
    """Bind one affirmative observation to one log citation, never a source range."""
    if not draft or len(draft) > 32768 or not _FIRST.search(draft):
        return
    import chain_coverage
    import table_review as table

    lines = [line if len(line) <= 4096 else "" for line in draft.splitlines()]
    text = "\n".join(lines)
    refs = defaultdict(set)
    for n, mentions in chain_coverage._mentions(text, annotate=False).items():
        for line in set(mentions):
            refs[line].add(n)
    columns = {}
    for i, header, cells in table._tables(text):
        if cells and len(header) == len(cells):
            columns[i] = list(zip(header, (cell for _, cell in cells)))
    for i, line in enumerate(lines, 1):
        if (len(refs.get(line, ())) != 1 or line.lstrip().startswith((">", "//"))
                or line.startswith(("    ", "\t")) or line.count("`") % 2):
            continue
        plain = line.replace("**", " ").replace("`", " ")
        if not _FIRST.search(plain) or _DOUBT.search(plain):
            continue
        pairs = []
        cells = columns.get(i, [("", plain)])
        names = [cell for label, cell in cells if label.lower() in table._FIELD_NAME]
        for label, cell in cells:
            if table._IGNORE.search(label):
                continue
            if label and unsigned_text(cell) is not None:
                pairs.extend(table._values(label, cell, names[0] if len(names) == 1 else None, None))
            else:
                for clause in re.split(r"[,，。;；]", cell):
                    if not _NORMAL.search(clause):
                        pairs.extend(m.groups() for m in _ASSIGN.finditer(clause))
        counts = Counter(k for k, _ in pairs)
        fields = {}
        for k, token in pairs:
            value = unsigned_text(token)
            # A repeated idle level, gate or ID is common even in unrelated transfers.
            if (value in (None, 0, 1) or counts[k] != 1 or k.lower() in _TIME | _TASK
                    or _IDENTITY.fullmatch(k) or _CONTROL.fullmatch(k)
                    or channel_review.groups({k: token})):
                continue
            fields[k] = value
        phases = {table._PHASE[s.lower()] for s in _PHASE.findall(plain)}
        if fields and len(phases) <= 1:
            yield next(iter(refs[line])), fields, next(iter(phases), None)


def _number_of(value):
    return unsigned_text(value) if isinstance(value, str) else _number(value)


def _identity(probe, field):
    result = {}
    for key, raw in probe.fields.items():
        if key == field or not _IDENTITY.fullmatch(key):
            continue
        value = _number_of(raw)
        if value is None:
            if not rev._known(raw) or raw[:1].isdigit():
                return None
            value = raw
        result[key] = value
    return result


def _polarity(probe):
    edge = str(probe.fields.get("edge", "")).lower()
    return edge if edge in _POLARITY else ""


def _task_marker(probe):
    return (probe.label.lower() in _TASK
            or any(k.lower() in _TASK and probe.get(k) != 0 for k in probe.fields))


def _context(probe, field, cache):
    """Owner and task controls are shared by all automatic claims in one review."""
    if probe.line in cache:
        return cache[probe.line]
    starts, active = set(), []
    label = probe.label.lower()
    ended = label in _END
    known = True
    if label in _START:
        starts.add(1)
    for key in probe.fields:
        tag = key.lower()
        if tag in _START:
            starts.add(probe.get(key))
        elif tag in _END:
            level = probe.get(key)
            known &= level in (0, 1)
            ended |= level == 1
        elif tag == "active":
            active.append(probe.get(key))
    if (not known or len(starts) > 1 or not starts <= {0, 1} or len(active) > 1
            or (active and active[0] not in (0, 1)) or (0 in active and 1 not in starts)):
        owner = None
    else:
        # Automatic claims exclude identity fields. Explicit reviews have a single field.
        owner = _identity(probe, field)
    cache[probe.line] = (owner, 1 in starts, ended)
    return cache[probe.line]


def _history(base, group, field, start, cache):
    """Keep a contiguous suffix. Stop before an uncertain or different owner."""
    barrier = next((p for p in reversed(group) if p.tick <= base.tick
                    and ((p.phase == "@barrier" and affects(p.scope, base.scope))
                         or (not p.scope and _task_marker(p)))), None)
    polarity = _polarity(base)
    probes = [p for p in group if p.scope == base.scope and p.clock == base.clock
              and p.phase and p.tick <= base.tick]
    ticks = Counter(p.tick for p in probes if p.phase == base.phase and _polarity(p) == polarity
                    and field in p.fields)
    owner = _context(base, field, cache)[0]
    found, reached = [], False
    boundary = "window" if group[0].line == 1 else "gap_or_window"
    last_cycle = last_tick = None
    for p in reversed(probes):
        if barrier is not None and p.tick <= barrier.tick:
            boundary = "reset_or_flush" if barrier.phase == "@barrier" else "task_or_unknown"
            break
        if start and p.line < start:
            break
        other, started, ended = _context(p, field, cache)
        comparable = p.phase == base.phase and _polarity(p) == polarity
        if (owner is None or other is None or (comparable and field in p.fields and owner != other)
                or any(owner.get(key) != value for key, value in other.items())
                or (ended and p is not base)):
            boundary = "task_or_unknown"
            break
        if p.line > base.line:
            if started:
                boundary = "ambiguous_task_edge"
                break
            continue
        if comparable and "cycle" in p.fields:
            cycle = p.get("cycle")
            if cycle is None or (last_cycle is not None and cycle != last_cycle - (p.tick < last_tick)):
                boundary = "cycle_gap"
                break
            last_cycle, last_tick = cycle, p.tick
        if comparable and field in p.fields:
            value = _number_of(p.fields[field])
            if value is None or ticks[p.tick] != 1:
                boundary = "unknown_or_ambiguous_value"
                break
            found.append((p, value))
        if p.line == start and comparable:
            reached = True
            boundary = "requested_start"
            break
        if started:
            boundary = "sampled_start"
            break
    if start and not reached:
        return [], "start_unverified"
    return found, boundary


def _expand(out, base, group, spec, expected, cache):
    """Inspect older evidence without moving the boundary of a caller's expectation."""
    field, start = spec["field"], spec.get("start")
    if not start or not spec.get("expand", True):
        return
    # Only the explicit, single-field path needs a second walk. Reuse every trust
    # check, including same-tick ambiguity, across the join at the supplied start.
    history, boundary = _history(base, group, field, None, cache)
    older = [(p, v) for p, v in history if p.line < start]
    out["expansion"] = dict(requested_start=start, checked=len(older), boundary=boundary,
                            left=older[-1][0].line if older else out["left"])
    for p, value in reversed(older):
        if value != expected:
            out["earlier"].append(dict(p.at(), field=field, value=hex(value), outside_start=True))
            if out["status"] != "contradicted":
                out["reason"] = ("Candidate outside first.start. Verify ownership and whether "
                                 "the expectation applies there before moving start earlier.")
            break


def _inspect(selected, fields, spec, limited, cache):
    base, group = selected
    out = dict(status="unknown", anchor=base.line, partial=True, limited=bool(limited),
               scope=_SCOPE, earlier=[], checked=0)
    expected = _number_of(spec.get("expected"))
    if spec:
        out.update(field=spec["field"], expected=hex(expected))
    for field, value in islice(fields.items(), 8):
        observed = _number_of(base.fields.get(field))
        if observed is None or (not spec and observed != value):
            continue
        history, boundary = _history(base, group, field, spec.get("start"), cache)
        if spec:
            out["boundary"] = boundary
        if not history or history[0][0] is not base:
            continue
        out["checked"] += len(history)
        if spec:
            out.update(observed=hex(observed), left=history[-1][0].line)
        for p, raw in reversed(history):
            if (raw != expected if spec else raw == value):
                point = dict(p.at(), field=field, value=hex(raw))
                if spec:
                    out["earliest_observed_mismatch"] = point
                if p is not base:
                    out["earlier"].append(point)
                break
    if spec and out.get("observed") == out["expected"]:
        out.update(status="contradicted", reason="The anchor matches the supplied expectation.")
    elif spec and out["earlier"]:
        out.update(status="contradicted", reason="An earlier sample violates the supplied expectation.")
    elif out["earlier"]:
        out.update(status="inspect", reason="Same value seen earlier. Verify which field was abnormal "
                   "and whether the anchor first used it. Supply first.field, expected and start.")
    elif out["checked"]:
        out.update(status="inspect", reason="No earlier hit in the inspected samples.")
    else:
        out["reason"] = "Cannot verify the value, transaction or requested start."
    mismatch = out.get("earliest_observed_mismatch")
    if mismatch and mismatch["line"] == out["left"]:
        _expand(out, base, group, spec, expected, cache)
    return out


def review(rows, samples, args, *, draft=None, limited=False):
    """Use raw records for boundaries and trusted physical lines for all comparisons."""
    spec = args.get("first")
    if "first" in args:
        validate(spec, args.get("anchor"))
        claims = [(args["anchor"], {spec["field"]: None}, None)]
    else:
        text = args.get("draft", "") if draft is None else draft
        claims = list(islice(_claims(text), 8))
        if not claims:
            return {}
    live = {r["line"]: r for r in samples}
    groups = rev._window([r if live.get(r["line"]) == r else dict(r, clipped=True) for r in rows])
    cache = {}
    for line, fields, phase in claims:
        selected = groups.get(line)
        if (not selected or not selected[0].scope or not selected[0].phase
                or phase and selected[0].phase != phase):
            continue
        result = _inspect(selected, fields, spec or {}, limited, cache)
        if spec or result["earlier"]:
            return result
    if spec:
        return dict(status="unknown", anchor=args["anchor"], partial=True, earlier=[],
                    reason="Need a trusted, scoped anchor with clock and pre/post phase.")
    return {}
