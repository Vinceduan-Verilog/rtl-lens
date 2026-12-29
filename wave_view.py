"""Compact FSDB observations. Only publish complete ticks across all selected nets."""

import json
import re
from heapq import merge
from itertools import groupby
from operator import itemgetter


def _size(obj):
    return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _value(bits):
    if bits is None or len(bits) == 1:
        return bits
    if len(bits) >= 8 and "x" not in bits and "z" not in bits:
        digits = (len(bits) + 3) // 4
        return "0x" + format(int(bits, 2), f"0{digits}x")
    return "0b" + bits


def _events(name, wave):
    for tick, bits in wave["changes"]:
        yield tick, name, bits


def _cycles(waves, stop):
    # Merge at most 16 sorted streams. Format only the ticks the response can use.
    signals = [_events(name, wave) for name, wave in waves.items()]
    time = itemgetter(0)
    for tick, group in groupby(merge(*signals, key=time), key=time):
        if tick > stop:
            break
        changes = {}
        for _, name, bits in group:
            changes.setdefault(name, []).append(_value(bits))
        yield tick, changes


def packed_bit(name, selected):
    """Map an explicit lane only through a selected declaration with known bounds."""
    match = re.fullmatch(r"(.+)\[([0-9]{1,10})\]", name, re.ASCII)
    if not match:
        return None
    candidates = []
    for net in selected:
        bounds = re.fullmatch(r"(.+)\[([0-9]{1,10}):([0-9]{1,10})\]", net, re.ASCII)
        if bounds and match[1] == bounds[1]:
            left, right = int(bounds[2]), int(bounds[3])
            lane = int(match[2])
            if min(left, right) <= lane <= max(left, right):
                candidates.append((net, abs(lane - right), abs(left - right) + 1))
    if len(candidates) > 1 or (candidates and name in selected):
        raise ValueError(f"Ambiguous accept bit {name}. Select a single declared range.")
    return candidates[0] if candidates else None


def _condition(state, name, bits):
    if name not in bits:
        return state[name]
    source, shift, _ = bits[name]
    value = state[source]
    if value is None or len(value) == 1:
        return value
    if value.startswith("0b"):
        return value[-1 - shift]
    return str((int(value, 16) >> shift) & 1)


def _acceptance(accept, waves, clock, edge, bits):
    if not clock or edge not in ("posedge", "negedge"):
        raise ValueError("Use accept with a selected clock and posedge or negedge.")
    if (
        not isinstance(accept, list)
        or not accept
        or not all(isinstance(name, str) for name in accept)
        or len(set(accept)) != len(accept)
        or clock in accept
    ):
        raise ValueError("Use distinct selected signals other than the clock for accept.")
    for name in accept:
        projection = packed_bit(name, waves)
        if projection:
            source, _, width = projection
            if source == clock or waves[source]["width"] != width:
                raise ValueError(f"Check the packed declaration for {name}.")
            bits[name] = projection
            continue
        if name not in waves:
            raise ValueError("Use distinct selected signals other than the clock for accept.")
        if waves[name]["width"] != 1:
            raise ValueError(f"Use a one-bit accept condition. Check {name}.")
    return dict(
        signals=accept,
        basis="inferred",
        accepted=0,
        not_accepted=0,
        unknown=0,
        asserted_at=0,
        first_accepted_tick=None,
        first_asserted_at_tick=None,
    )


def _classify(row, accept, bits):
    # Only pre-tick levels determine the handshake, even if a condition drops at this tick.
    if "ambiguous_clock" in row:
        row["acceptance"] = "unknown"
        return
    before, at = row["before"], row["at"]
    levels = [_condition(before, name, bits) for name in accept]
    if any(bit not in ("0", "1") for bit in levels):
        row["acceptance"] = "unknown"
    else:
        row["acceptance"] = "not_accepted" if "0" in levels else "accepted"
    asserted = [name for name in accept
                if _condition(before, name, bits) == "0" and _condition(at, name, bits) == "1"]
    if asserted:
        row["asserted_at"] = asserted


def _period(timeline):
    """Adjacent strict edges on the returned prefix only, never across X or glitches."""
    if any("ambiguous_clock" in row for row in timeline):
        return {"status": "ambiguous"}
    if len(timeline) < 2:
        return {"status": "insufficient_edges"}
    ticks = [int(row["tick"]) for row in timeline]
    spans = [b - a for a, b in zip(ticks, ticks[1:])]
    out = dict(intervals=len(spans), first_tick=str(ticks[0]), last_tick=str(ticks[-1]))
    if min(spans) != max(spans):
        return dict(out, status="variable", min_ticks=str(min(spans)), max_ticks=str(max(spans)))
    return dict(out, status="uniform" if len(spans) > 1 else "single_interval",
                period_ticks=str(spans[0]))


def render(scope, left, right, unit, waves, clock=None, edge="posedge", budget=11800, accept=None):
    if clock and (clock not in waves or waves[clock]["width"] != 1):
        raise ValueError("Select one scalar clock in the source plan.")
    stops = []
    through = right
    for wave in waves.values():
        if wave["truncated"]:
            # A per-net cut may be in the middle of a tick. Never extend an old value.
            bound = wave["changes"][-1][0] - 1 if wave["changes"] else left
            through = min(through, bound)
            if "change_limit" not in stops:
                stops.append("change_limit")
    state = {name: _value(w["initial"]) for name, w in waves.items()}
    if None in state.values():
        stops.append("unknown_initial")
    result = dict(
        observed=True,
        scope=scope,
        time_unit=unit,
        start_tick=str(left),
        end_tick=str(right),
        widths={name: w["width"] for name, w in waves.items()},
        initial=state.copy(),
        timeline=[],
        stops=stops,
        semantics="Initial values at start. Changes in (start,end]. Null means unavailable. "
        "Same-tick ordering across signals and simulator regions are unknown.",
    )
    if clock:
        result.update(clock=clock, edge=edge)
        result["semantics"] += (
            " Strict binary edges only. Before and at are the prior tick state and last "
            "recorded values at this tick. A transition at start needs an earlier window."
        )
    if accept is not None:
        bits = {}
        summary = result["acceptance"] = _acceptance(accept, waves, clock, edge, bits)
        if bits:
            summary["packed_bits"] = {n: b[0] for n, b in bits.items()}
        result["semantics"] += (
            " Acceptance is inferred for returned rows only. All conditions must be 1 before "
            "the edge. Missing or X/Z conditions and ambiguous clocks give unknown. "
            "asserted_at lists 0 before and 1 at a strict edge. It cannot establish NBA order. "
            "Check reset, branch priority and transaction identity separately."
        )
    # Reserve space for status, through_tick, summary growth, stops and a retry hint.
    remaining = budget - _size(result) - 512
    if remaining < 0:
        return dict(
            status="partial",
            observed=False,
            stops=["initial_limit"],
            next="Initial values exceed the response budget. Select fewer signals.",
        )
    wanted = ("0", "1") if edge == "posedge" else ("1", "0")
    for tick, updates in _cycles(waves, through):
        if clock:
            after = {**state, **{name: values[-1] for name, values in updates.items()}}
            samples = [state[clock], *updates.get(clock, ())]
            state, before = after, state
            if len(samples) == 1:
                continue
            ambiguous = len(samples) > 2 or any(value not in ("0", "1") for value in samples)
            if not ambiguous and tuple(samples) != wanted:
                continue
            row = dict(tick=str(tick), before=before, at=after)
            if ambiguous:
                row.update(ambiguous_clock=samples)
                if "ambiguous_clock" not in stops:
                    stops.append("ambiguous_clock")
            repeated = {k: v for k, v in updates.items() if len(v) > 1 and k != clock}
            if repeated:
                row["same_tick"] = repeated
            if accept is not None:
                _classify(row, accept, bits)
        else:
            row = dict(tick=str(tick), changes=updates)
        remaining -= _size(row) + 1
        if remaining < 0:
            stops.append("byte_limit")
            through = tick - 1
            break
        result["timeline"].append(row)
        if accept is not None:
            summary[row["acceptance"]] += 1
            if row["acceptance"] == "accepted" and summary["first_accepted_tick"] is None:
                summary["first_accepted_tick"] = row["tick"]
            if "asserted_at" in row:
                summary["asserted_at"] += 1
                if summary["first_asserted_at_tick"] is None:
                    summary["first_asserted_at_tick"] = row["tick"]
    result.update(status="partial" if stops else "observed", through_tick=str(through))
    if through < right:
        result["next"] = (
            "Last complete tick is through_tick. Restart there with fewer signals or a "
            "higher changes limit. A single over-budget tick may need a smaller selection."
        )
    if clock:
        result["clock_period"] = _period(result["timeline"])
        if _size(result) > budget:
            del result["clock_period"]
    return result
