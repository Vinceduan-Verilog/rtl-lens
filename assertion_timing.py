"""Derive the evaluation edge of a fixed-delay, single-clock implication.

The input describes the user's property, not an executable SVA fragment. A
period supplied by the caller is an assumption, never inferred from sparse logs.
"""
import re
from decimal import Decimal, localcontext

from sample_check import _number
from sampled_cdc import _DECIMAL, _NAME, _UNKNOWN_TAG
from transaction_selfcheck import _POLARITY, _clock

_LIMIT = 9007199254740991
_TIME = {"type": ["string", "integer"], "pattern": _DECIMAL.pattern,
         "minimum": 0, "maximum": _LIMIT}
_FIELD = r"[a-zA-Z_][a-zA-Z0-9_]{0,63}"
SCHEMA = {
    "type": "object", "required": ["line", "operator"], "additionalProperties": False,
    "description": (
        "Check one single-clock property. line is the last pre-edge antecedent sample "
        "or the edge scheduling an enable via NBA. period and claimed_time use raw log "
        "units. Use enable_after=1 if the new enable is first sampled on the next edge. "
        "Without period, a unique same-clock cycle counter can identify the evaluation sample. "
        "delay is an extra fixed ##N. Optional field and expected test equality at evaluation."
    ),
    "properties": {
        "line": {"type": "integer", "minimum": 1, "maximum": _LIMIT},
        "operator": {"type": "string", "enum": ["|->", "|=>"]},
        "period": _TIME, "claimed_time": _TIME,
        "enable_after": {"type": "integer", "minimum": 0, "maximum": 1},
        "delay": {"type": "integer", "minimum": 0, "maximum": 1024},
        "field": {"type": "string", "pattern": "^" + _FIELD + "$"},
        "expected": {"type": ["integer", "string"], "maxLength": 258,
                     "minimum": 0, "maximum": _LIMIT},
    },
}


def validate(spec):
    if (not isinstance(spec, dict) or spec.keys() - SCHEMA["properties"].keys()
            or spec.get("operator") not in ("|->", "|=>")):
        raise ValueError("Provide assertion with line and operator |-> or |=>.")
    for key, low, high in (("line", 1, _LIMIT), ("delay", 0, 1024), ("enable_after", 0, 1)):
        n = spec.get(key, 0)
        if type(n) is not int or not low <= n <= high:
            raise ValueError(f"Invalid assertion {key}.")
    for key in ("period", "claimed_time"):
        value = spec.get(key, 1)
        if not ((type(value) is int and 0 <= value <= _LIMIT) or
                (isinstance(value, str) and _DECIMAL.fullmatch(value))):
            raise ValueError("Specify time as a nonnegative decimal in capture units.")
    if not Decimal(spec.get("period", 1)):
        raise ValueError("Period must be positive.")
    if "field" in spec or "expected" in spec:
        field, value = spec.get("field"), spec.get("expected")
        if (not isinstance(field, str) or not re.fullmatch(_FIELD, field)
                or not (type(value) is int and 0 <= value <= _LIMIT
                        or isinstance(value, str) and len(value) <= 258)
                or _number(value) is None):
            raise ValueError("Supply a field and a known unsigned expected value.")


def _sample(row):
    from consumption_review import _columns, _inhibited, _REPORT

    time = row.get("time")
    if (not isinstance(time, str) or not _DECIMAL.fullmatch(time)
            or row.get("weak_time_field") or row.get("unterminated")):
        return None
    try:
        event, fields = _columns(row.get("text"))
    except (ValueError, RecursionError):
        return None
    if not event or _REPORT.search(event) or any(
        k.lower() in ("event", "severity", "level", "kind", "type")
        and isinstance(v, str) and _REPORT.search(v)
        for k, v in fields.items()
    ):
        return None
    scope = fields.get("scope")
    clock = _clock(fields)
    if (not clock or clock.lower() in _POLARITY or not _NAME.fullmatch(clock) or _UNKNOWN_TAG.fullmatch(clock)
            or not isinstance(scope, str) or not _NAME.fullmatch(scope)
            or _UNKNOWN_TAG.fullmatch(scope)):
        return None
    edge = str(fields.get("edge", "")).lower()
    polarity = ("rise" if edge in ("posedge", "rise", "rising", "pos")
                else "fall" if edge in ("negedge", "fall", "falling", "neg") else "")
    return Decimal(time), (scope, clock, polarity), fields, _inhibited(event, fields)


def _pre(fields):
    from consumption_review import _phases

    phases = _phases(fields)
    return bool(phases) and all(p == "pre" for p in phases)


def _cycles(samples, ref, offset):
    """Only use explicit cycle counts. Reject reused counters or contradictory edges."""
    start, identity, fields, _ = ref
    initial = _number(fields.get("cycle"))
    if initial is None:
        return {}
    indices = {}
    times = {}
    for _, (tick, key, fields, _) in samples:
        if key != identity or not _pre(fields) or tick < start or "cycle" not in fields:
            continue
        n = _number(fields["cycle"])
        if n is None or n < initial or n > _LIMIT:
            return {}
        index = n - initial
        if index > offset:
            continue
        if indices.setdefault(index, tick) != tick or times.setdefault(tick, index) != index:
            return {}
    if sorted(indices) != [times[t] for t in sorted(times)]:
        return {}
    return indices


def derive(rows, spec, unit):
    """Check timing separately from any claim of a property failure."""
    validate(spec)
    offset = spec.get("enable_after", 0) + int(spec["operator"] == "|=>") + spec.get("delay", 0)
    out = {"status": "unknown", "line": spec["line"], "offset_cycles": offset,
           "unit": unit, "comparison": "unknown",
           "scope": ("Conditional on antecedent, continuous clock, stated enable timing and no "
                     "disable. A pre-edge value mismatch is not an observed assertion report.")}
    anchors = [row for row in rows if row.get("line") == spec["line"]]
    ref = _sample(anchors[0]) if len(anchors) == 1 else None
    if not ref or not _pre(ref[2]) or ref[3]:
        out["reason"] = "Need one reliable pre-edge sample with scope, clock and no inhibition."
        return out
    start, identity, _, _ = ref
    out.update(clock=identity[1], start_time=format(start, "f"))
    samples = [(r, item) for r in rows if (item := _sample(r)) and item[1][:2] == identity[:2]]
    cycles = _cycles(samples, ref, offset) if offset else {}
    lag = spec.get("enable_after", 0)
    if offset and "period" not in spec:
        if offset not in cycles:
            out["reason"] = "Provide a verified clock period. Sparse event rows are not consecutive ticks."
            return out
        trigger, target = cycles.get(lag), cycles[offset]
        out["basis"] = "Assumes cycle is a free-running counter of this sampling edge."
    else:
        with localcontext() as ctx:
            ctx.prec = 64
            period = Decimal(spec.get("period", 0))
            trigger = start + period * lag
            target = start + period * offset
            if any(start + period * count != t for count, t in cycles.items()):
                out["reason"] = "Stated period disagrees with logged cycle counts."
                return out
        if offset:
            out["assumed_period"] = format(period, "f")
    checks = []
    for row, item in samples:
        if not start <= item[0] <= target:
            continue
        time, key, fields, inhibited = item
        if inhibited:
            out.update(status="unknown", reason="Reset or flush may cancel the property attempt.")
            return out
        if (time == target and key == identity and _pre(fields)
                and spec.get("field") in fields):
            checks.append((row["line"], _number(fields[spec["field"]])))
    if trigger is not None:
        out["trigger_time"] = format(trigger, "f")
    out.update(evaluation_time=format(target, "f"), status="conditional")
    if "claimed_time" in spec:
        agrees = Decimal(spec["claimed_time"]) == target
        out["claimed_time_matches"] = agrees
        if not agrees:
            out["status"] = "contradicted"
    if "field" in spec:
        seen = {v for _, v in checks}
        if len(seen) == 1 and None not in seen:
            value = seen.pop()
            out.update(sample_lines=[n for n, _ in checks[:8]], observed=hex(value),
                       comparison="equal" if value == _number(spec["expected"]) else "mismatch")
            if out["comparison"] == "mismatch":
                out["conditional_failure_time"] = out["evaluation_time"]
        else:
            out["reason"] = "No unambiguous same-clock pre-edge value at the evaluation time."
    return out
