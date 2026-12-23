"""Optional pointers into a complete small text timeline. Never infer an edge from a gap."""

import re
from collections import Counter, defaultdict
from decimal import Decimal

import cdc_identity
import early_state
import edge_handoffs
import event_beats
import reverse_transaction as rev


# These controls are observations, not evidence that an update was enabled.
_CONTROL = re.compile(
    r"(?:[a-z0-9]+_){0,3}(?:start|launch|init|load|commit|fence|issue|retire|accept|take|"
    r"received|done|pop|push|fault)|(?:end|accept|append|seal|report)_[a-z0-9]+"
)
_SCOPE = ("Selected L numbers only. Lists are samples, never ranges. Check each pre gate, "
          "clock, owner, reset and post. No inferred causality or consecutive cycles.")


def _changes(samples, window):
    for item in early_state.review(samples, window_index=window).get("items", ()):
        if item["kind"] == "blocked_change":
            lead = dict(wait=item["before_line"], changed=item["line"], field=item["field"])
            turns = item.get("turns", {})
            for key in ("wait_samples", "omitted_waits", "next_accept", "decrease"):
                if key in turns:
                    lead[key] = turns[key]
            yield lead
        elif item["kind"] == "sampled_difference":
            yield dict(compare=item["line"], field=item["field"], reference=item["reference"])


def _crossings(samples, window):
    """Reuse the reset, pointer, payload and outstanding-write tests of answer_review."""
    for group in cdc_identity._epochs(samples, window):
        for write, waits, read, alternatives, _, gaps in cdc_identity._paths(group):
            if gaps or alternatives:
                continue
            path = dict(write=write.line, read=read.line)
            if waits:
                path.update(blocked_first=waits[0].line, blocked_last=waits[-1].line,
                            blocked_samples=len(waits))
            yield path


def _ends(items):
    """Include distinct first and last observations. Never synthesize missing rows."""
    return items if len(items) <= 2 else [items[0], items[-1]]


def locate(samples, *, capacity=0, invalid=None):
    """Called only after fitting every measured row, with no filters or byte tails."""
    if not 1 <= len(samples) <= 512:
        return {}
    if capacity:
        # A display filter must never turn a time reversal, a crowded tick
        # or an unplaced boundary into a positive transfer observation.
        ticks = [Decimal(r["time"]) for r in samples if r.get("time")]
        if (len(ticks) != len(samples) or ticks != sorted(ticks)
                or max(Counter(ticks).values()) > event_beats.MAX_PEERS):
            return {}
    window = {} if invalid else rev._window(samples)
    # A boundary or an unrecognized row may change which occurrence is
    # relevant. Independent row projections can still show inhibited gates.
    hints = _hints(samples, window) if 1 < len(window) == len(samples) else {}
    if capacity:
        event_beats.attach(hints, samples, window, capacity, invalid)
    return hints


def _hints(samples, window):
    controls = defaultdict(list)
    gates = defaultdict(list)
    repeats = Counter((p.tick, p.clock, p.scope, p.label) for p, _ in window.values()
                      if p.phase == "pre")
    guards = {p.tick for p, _ in window.values() if event_beats._sample(p) == "guard"}
    for p, _ in window.values():
        if p.phase != "pre" or not p.scope or not p.clock:
            continue
        for key in p.fields:
            if len(key) <= 32 and _CONTROL.fullmatch(key) and p.get(key) == 1:
                controls[key].append(p.line)
        if p.tick in guards or repeats[p.tick, p.clock, p.scope, p.label] > 1:
            continue
        inner, bus = edge_handoffs._transfers(p)
        for name in inner:
            gates["local_" + name].append(p.line)
        for name in bus:
            gates[name].append(p.line)

    # These are independent leads across streams, not pairings of AW/W, or of
    # a local buffer with the next external transfer.
    leads = {}
    paths = sorted(_crossings(samples, window), key=lambda pair: pair["read"])
    if paths:
        leads["cdc_candidates"] = _ends(paths)
    changes = list(_changes(samples, window))
    if changes:
        leads["inspect"] = changes
    for name, found in (("pre_gate_samples", gates), ("pre_high", controls)):
        if found:
            leads[name] = {key: _ends(found[key]) for key in sorted(found)[:12]}
    return dict(leads, scope=_SCOPE) if leads else {}
