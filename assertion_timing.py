"""Derive the evaluation edge of a fixed-delay, single-clock implication.

The input describes the user's property, not an executable SVA fragment. A
period supplied by the caller is an assumption, never inferred from sparse logs.
"""
import re
from decimal import Decimal, Inexact, localcontext

import assertion_semantics as sem
import assertion_syntax
import reset_barrier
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
        "delay is an extra fixed ##N. Optional field and expected test equality at evaluation. "
        "Check period_check. A sparse gap cannot prove a period. Supply property_text "
        "or put one complete primary SVA in a separate sv fence in the draft."
    ),
    "properties": {
        "line": {"type": "integer", "minimum": 1, "maximum": _LIMIT},
        "operator": {"type": "string", "enum": ["|->", "|=>"]},
        "property_text": {"type": "string", "maxLength": 1024, "minLength": 1},
        "period": _TIME, "claimed_time": _TIME,
        "enable_after": {"type": "integer", "minimum": 0, "maximum": 1},
        "delay": {"type": "integer", "minimum": 0, "maximum": 1024},
        "field": {"type": "string", "pattern": "^" + _FIELD + "$"},
        "expected": {"type": ["integer", "string"], "maxLength": 258,
                     "minimum": 0, "maximum": _LIMIT},
    },
}


def validate(spec):
    if isinstance(spec, dict) and "module" in spec:
        raise ValueError("Place module at answer_review.module, alongside assertion.")
    if isinstance(spec, dict) and spec.keys() - SCHEMA["properties"].keys():
        raise ValueError("Unsupported assertion field. Check the assertion schema before retrying.")
    if not isinstance(spec, dict) or spec.get("operator") not in ("|->", "|=>"):
        raise ValueError("Provide assertion with line and operator |-> or |=>.")
    if "property_text" in spec:
        text = spec["property_text"]
        if not isinstance(text, str) or not text.strip() or len(text) > 1024:
            raise ValueError("Provide 1..1024 characters of the draft property.")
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


def _axis(rows, unit):
    """An explicit unit cannot override a reset or sample on another time axis."""
    from evidence import _AmbiguousTime, _timestamp

    for row in rows:
        text = row.get("text", "")
        if not isinstance(text, str):
            continue
        try:
            _, label, weak = _timestamp(text, text.lstrip().startswith("{"))
        except _AmbiguousTime:
            return "mixed"
        except (ValueError, RecursionError):
            # Unparseable records are handled as gaps and potential barriers.
            continue
        if label and not weak:
            if unit is not None and label != unit:
                return "mixed"
            unit = label
    return unit


def _cycles(samples, ref, offset, end):
    """Only use explicit cycle counts. Reject reused counters or contradictory edges."""
    start, identity = ref[:2]
    pairs = [(tick, _number(fields["cycle"]))
             for _, (tick, key, fields, _) in samples
             if key == identity and _pre(fields) and tick >= start and "cycle" in fields]
    anchors = {n for tick, n in pairs if tick == start}
    if not anchors:
        return {}
    if len(anchors) != 1:
        return None
    initial = anchors.pop()
    if initial is None or initial > _LIMIT:
        return None
    target_ticks = {tick for tick, n in pairs if n == initial + offset}
    if end is None:
        if not target_ticks:
            return {}
        if len(target_ticks) != 1:
            return None
        end = target_ticks.pop()
    indices, times = {}, {}
    for tick, n in pairs:
        if tick > end:
            if n is not None and initial <= n <= initial + offset:
                return None
            continue
        if n is None or not initial <= n <= min(initial + offset, _LIMIT):
            return None
        index = n - initial
        if indices.setdefault(index, tick) != tick or times.setdefault(tick, index) != index:
            return None
    if sorted(indices) != [times[t] for t in sorted(times)]:
        return None
    return indices


def _barriers(rows, scope, start, first_line):
    """An asynchronous reset can occur without an edge of the sampled clock."""
    from consumption_review import _columns

    for row in rows:
        stamp = row.get("time")
        if isinstance(stamp, str) and _DECIMAL.fullmatch(stamp) and not row.get("weak_time_field"):
            if Decimal(stamp) < start:
                continue
        elif row["line"] < first_line:
            continue
        text = row.get("text", "")
        try:
            event, fields = _columns(text)
        except (ValueError, RecursionError):
            event, fields = None, {}
        malformed_reset = not event and (
            reset_barrier.text_barrier(text)
            or text.lstrip().startswith("{") and reset_barrier.plausible(text))
        if (malformed_reset
                or (event and reset_barrier.affects(fields.get("scope"), scope)
                    and reset_barrier.inhibited(event, fields))):
            if row.get("weak_time_field") or not stamp or not _DECIMAL.fullmatch(stamp):
                yield start
            else:
                yield Decimal(stamp)


def _frame(fields, names):
    values = {}
    for name in names.intersection(fields):
        try:
            values[name] = sem._observation(fields[name])
        except ValueError:
            # X/Z on an irrelevant input cannot supply a value or rewrite an edge.
            continue
    return values


def _disable_times(context, disable, scope):
    """An asynchronous disable can cancel an attempt even between clock samples."""
    from assertion_scope import _names
    from consumption_review import _columns

    if not disable:
        return
    names = set(_names(disable))
    for row in context:
        text = row.get("text", "")
        if not any(name in text for name in names):
            continue
        try:
            event, fields = _columns(text)
        except (ValueError, RecursionError):
            event, fields = None, {}
        if not event:
            yield Decimal(-1)
            continue
        if not names.intersection(fields) or not reset_barrier.affects(fields.get("scope"), scope):
            continue
        try:
            sampled = sem._Replay([{}, _frame(fields, names), {}])
            if sampled.word(disable, 1).bits == 0:
                continue
        except ValueError:
            pass
        tick = row.get("time")
        if row.get("weak_time_field") or not isinstance(tick, str) or not _DECIMAL.fullmatch(tick):
            yield Decimal(-1)
        else:
            yield Decimal(tick)


def _cancellations(context, local, disable, scope, bound):
    """Include explicitly named resets even if the property omitted disable iff."""
    if disable:
        yield from _disable_times(context, disable, scope)
    if "reset" in bound:
        if bound.get("reset_active") not in (0, 1):
            raise ValueError
        name = bound["reset"]
        inactive = str(1 - bound["reset_active"])
        cancel = ("!=", ("name", name), ("literal", inactive))
        yield from _disable_times(context, cancel, scope)
        yield from (rec[0] for _, rec in local if name not in rec[2])


def _period_check(samples, ref, target, period, cycles):
    """Use pre-edge samples to falsify a period, never infer one from sparse prints."""
    start, identity = ref[:2]
    count = 0
    counter = {}
    for row, (tick, key, fields, _) in samples:
        if key != identity or not _pre(fields) or not start < tick <= target:
            continue
        delta = tick - start
        if delta % period:
            return dict(status="conflict", line=row["line"], elapsed=format(delta, "f"),
                        reason="Same edge sampled off grid. Verify the period, units and clock.")
        if "cycle" in fields:
            n = _number(fields["cycle"])
            if (n is None or n > _LIMIT or counter.setdefault(tick, n) != n):
                return dict(status="conflict", line=row["line"],
                            reason="Unknown or inconsistent counter on a sampled edge.")
        count += 1
    spans = [n for n in cycles if n]
    if spans:
        n = max(spans)
        return dict(status="counter_supported", cycles=n, elapsed=format(cycles[n] - start, "f"),
                    period=format(period, "f"))
    if len(counter) >= 2:
        first, last = min(counter), max(counter)
        if any((n - counter[first]) * period != t - first for t, n in counter.items()):
            return dict(status="conflict", reason="Counter span conflicts with supplied period.")
        return dict(status="counter_supported", cycles=counter[last] - counter[first],
                    elapsed=format(last - first, "f"), period=format(period, "f"))
    return dict(status="compatible" if count else "unverified", observations=count,
                reason="Sparse prints only constrain a period. Verify clock settings or cycle counts.")


def derive(rows, spec, unit, *, context=None, scope=None):
    """Check timing separately from any claim of a property failure."""
    validate(spec)
    offset = spec.get("enable_after", 0) + int(spec["operator"] == "|=>") + spec.get("delay", 0)
    out = {"status": "unknown", "line": spec["line"], "offset_cycles": offset,
           "unit": unit, "comparison": "unknown",
           "scope": ("Conditional on antecedent, continuous clock, stated enable timing and no "
                     "disable. A pre-edge value mismatch is not an observed assertion report.")}
    declared_clock = disable = None
    if "property_text" in spec:
        text = assertion_syntax.expression(spec["property_text"])
        if any(token in text for token in ('"', "//", "/*", "*/", '`')):
            out["reason"] = "Use a single plain implication without comments, strings or macros."
            return out
        ops = re.findall(r"\|[-=]>", text)
        if len(ops) != 1:
            out["reason"] = "Supply a single implication. No SVA parsing or simulation performed."
            return out
        if ops[0] != spec["operator"]:
            out.update(status="contradicted", reason="Draft implication differs from operator.")
            return out
        out["operator_matches"] = True
        if "##" in text:
            lhs, rhs = text.split(ops[0])
            delay = re.match(r"\s*##\s*([0-9]{1,4})\s+(?=\S)", rhs)
            if "##" in lhs or not delay or text.count("##") != 1:
                out["reason"] = "Cannot bind a unique constant consequent delay."
                return out
            if int(delay[1]) != spec.get("delay", 0):
                out.update(status="contradicted", reason="Draft ## delay differs from delay.")
                return out
            text = lhs + ops[0] + " " + rhs[delay.end():]
        elif spec.get("delay"):
            out.update(status="contradicted", reason="Extra delay is absent from property_text.")
            return out
        try:
            disable = assertion_syntax.parse(text)[0]
        except ValueError:
            out["reason"] = "Unsupported SVA. Check temporal constructs and clocking in a simulator."
            return out
        declared_clock = re.search(r"@\s*\(\s*(posedge|negedge)\s+(\w+)\s*\)", text)
    context = rows if context is None else context
    if _axis(context, unit) == "mixed":
        out["reason"] = "Verify time units before comparing clock and reset samples."
        return out
    anchors = [row for row in rows if row.get("line") == spec["line"]]
    ref = _sample(anchors[0]) if len(anchors) == 1 else None
    if not ref or not _pre(ref[2]) or ref[3]:
        out["reason"] = "Need one reliable pre-edge sample with scope, clock and no inhibition."
        return out
    start, identity, _, _ = ref
    if declared_clock:
        edge = "rise" if declared_clock[1] == "posedge" else "fall"
        if declared_clock[2] != identity[1] or edge != identity[2]:
            out["reason"] = "Confirm the declared clock name and polarity on the sampled row."
            return out
    out.update(clock=identity[1], start_time=format(start, "f"))
    samples = [(r, item) for r in rows if (item := _sample(r)) and item[1][:2] == identity[:2]]
    period = Decimal(spec.get("period", 0))
    with localcontext() as ctx:
        ctx.prec = 64
        end = start + period * offset if period else None
    local = ((r, item) for r, item in samples if item[1] == identity and _pre(item[2]))
    barriers = list(_barriers(context, identity[0], start, spec["line"]))
    barriers.extend(start if t < 0 else t for t in
                    _cancellations(context, local, disable, identity[0], scope or {})
                    if t < 0 or t >= start)
    barrier = min(barriers, default=None)
    if barrier is not None:
        if barrier == start or (end is not None and barrier <= end):
            out["reason"] = "Reset, flush or disable may cancel the property attempt."
            return out
        samples = [(r, item) for r, item in samples if item[0] < barrier]
    cycles = _cycles(samples, ref, offset, end) if offset else {}
    if cycles is None:
        out.update(period_check={"status": "conflict"},
                   reason="Inconsistent, reused or unknown cycle count. Verify clock and reset.")
        return out
    lag = spec.get("enable_after", 0)
    if offset and "period" not in spec:
        if offset not in cycles:
            out["reason"] = ("Reset, flush or disable may cancel the property attempt." if barrier is not None
                             else "Provide a verified clock period. Sparse event rows are not consecutive ticks.")
            return out
        trigger, target = cycles.get(lag), cycles[offset]
        out["basis"] = "Assumes cycle is a free-running counter of this sampling edge."
        with localcontext() as ctx:
            ctx.prec = 64
            ctx.clear_flags()
            elapsed = target - start
            period = elapsed / offset
            if (any((t - start) * offset != elapsed * n for n, t in cycles.items())
                    or any(key == identity and _pre(fields) and start < tick <= target
                           and ((tick - start) * offset) % elapsed
                           for _, (tick, key, fields, _) in samples)):
                out.update(period_check={"status": "conflict"},
                           reason="Observed edges disagree with the free-running cycle counter.")
                return out
            check = dict(status="counter_supported", cycles=offset, elapsed=format(elapsed, "f"))
            if not ctx.flags[Inexact]:
                check["period"] = format(period, "f")
            out["period_check"] = check
    else:
        with localcontext() as ctx:
            ctx.prec = 64
            trigger = start + period * lag
            target = start + period * offset
            if any(start + period * count != t for count, t in cycles.items()):
                out["period_check"] = {"status": "conflict"}
                out["reason"] = "Stated period disagrees with logged cycle counts."
                return out
            if offset:
                check = _period_check(samples, ref, target, period, cycles)
                out["period_check"] = check
                if check["status"] == "conflict":
                    out["reason"] = check["reason"]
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
