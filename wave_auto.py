"""Source-first bounded FSDB requests. No path or command comes from the model."""

import re

from fsdb_reader import TIME, ReadFailure, blocked_names, parse_time, remaining, valid_scope
import wave_pick
import wave_window


FIELDS = frozenset(("auto", "at", "span", "period", "symptom", "prefix"))
_LOG_BYTES = 65536


def validate(args):
    """Keep manual selections and time hints distinct. Do not infer units."""
    auto = args.get("auto", False) or "at" in args or "symptom" in args
    if not auto:
        if (FIELDS - {"auto"}) & args.keys():
            raise ValueError("Supply auto=true or at with window hints.")
        if not all(k in args for k in ("scope", "start", "end")):
            raise ValueError("Supply scope, start and end, or use auto=true with a failure time.")
        return False
    if args.get("auto") is False:
        raise ValueError("Do not combine auto=false with an automatic time hint.")
    if "prefix" in args and ("scope" in args or not valid_scope(args["prefix"])):
        raise ValueError("Use either an exact scope or a valid instance prefix.")
    if ("start" in args or "end" in args) and any(k in args for k in ("at", "span", "period")):
        raise ValueError("Use a start/end pair or a time anchor, not both.")
    for k in ("at", "period", "span"):
        if k in args and not TIME.fullmatch(args[k]):
            raise ValueError("Supply a decimal tick or physical time such as 12.5ns for " + k)
    return True


def _excerpt(capture):
    """Use only an already bound, stable text log. Never open paths mentioned by a log."""
    if capture is None or capture.summary().get("format") != "log":
        return "", None
    note = None
    try:
        with capture._open() as stream:
            size = capture.summary()["bytes"]
            if size > _LOG_BYTES:
                stream.seek(size - _LOG_BYTES)
                stream.readline(_LOG_BYTES)
                note = "Only complete lines in the last 64 KiB were considered."
            remaining()
            block = stream.read(_LOG_BYTES).decode("utf-8-sig")
    except (OSError, RuntimeError, UnicodeError):
        raise ValueError("The bound failure log changed or is unreadable. Rebind it.") from None
    # Inspect full failure lines and an adjacent Icarus Time field. Do not
    # collapse different reports or silently truncate a long failure.
    lines = block.splitlines()
    relevant = []
    for line_no, line in enumerate(lines):
        if wave_window.failure_line(line) and not re.fullmatch(r"(?i)\s*UVM_(?:ERROR|FATAL)\s*:\s*\d+\s*", line):
            relevant.append(line)
            if line_no + 1 < len(lines) and re.match(r"(?i)^\s*#?\s*time\s*[:=]", lines[line_no + 1]):
                relevant.append(lines[line_no + 1])
    return "\n".join(relevant), note


def _time(wave, args, capture, info):
    if "start" in args:
        # The ordinary manual range validation still rejects reversed or
        # oversized requests. Never clamp an explicitly requested interval.
        start, end = (parse_time(args[k], info["time_unit"]) for k in ("start", "end"))
        return dict(status="ready", start=str(start), end=str(end), basis="range", notes=[])
    options = dict(at=args.get("at"), span=args.get("span"), period=args.get("period"))
    text = args.get("symptom", "")
    chosen = wave_window.choose(info, text=text, **options)
    if capture is not None and options["at"] is None and chosen.get("reason") == "no_anchor":
        excerpt, warning = _excerpt(capture)
        if excerpt:
            chosen = wave_window.choose(info, text=excerpt, **options)
            if chosen["status"] == "ready":
                chosen["basis"] = "bound_log"
            if warning:
                chosen["notes"].append(warning)
    return chosen


def _period(wave, scope, clock, edge, window, info):
    """One clock-only probe. Derive a sizing hint, never a transfer or a global frequency."""
    remaining()
    start, end = window["start"], window["end"]
    try:
        _, _, _, values = wave.read(scope, [clock], start, end, 48)
    except ReadFailure as exc:
        if exc.kind == "mapping_limit":
            blocked_names([clock], exc.index)
            window["notes"].append("The clock needs deferred mapping. No period estimate.")
            return None
        if exc.kind != "dependency_limit":
            raise
        window["notes"].append("Clock probe exceeded the dependency limit. No period estimate.")
        return None
    item = values[clock]
    last = item["initial"]
    if item["width"] != 1 or last not in ("0", "1"):
        return None
    previous = int(start)
    ticks = []
    for t, level in item["changes"]:
        if t <= previous or level not in ("0", "1") or level == last:
            return None
        if level == ("0" if edge == "negedge" else "1"):
            ticks.append(t)
        previous, last = t, level
    if len(ticks) < 3:
        return None
    widths = {b - a for a, b in zip(ticks, ticks[1:])}
    if len(widths) != 1:
        return None
    cycle = widths.pop()
    revised = wave_window.choose(info, at=window["at"], period=str(cycle))
    if revised["status"] != "ready":
        return None
    revised.update(basis=window["basis"], period_ticks=str(cycle), probe_edges=len(ticks))
    revised["notes"].append("Local clock spacing sizes this window only. Check the observed edge rows.")
    if item["truncated"]:
        revised["notes"].append("Spacing estimated from a bounded clock prefix.")
    return revised


def _scope(wave, plan, target, prefix):
    """Match an actual declared module, including an unpacked word's parent."""
    matches, cut, basis = wave.owners(plan["module"], target, prefix)
    if not cut and len(matches) == 1:
        meta = dict(scope_basis=basis)
        if basis != "module_and_leaf":
            meta["scope_note"] = "No module type in the dump. Verify this unique leaf against hierarchy."
        return matches[0], meta
    return None, dict(
        status="ambiguous_scope" if matches or cut else "needs_scope",
        observed=False, signal=target, scopes=matches, truncated=cut, scope_basis=basis,
        next="Supply scope or a narrower prefix. For arrays inspect an exact dumped element.",
    )


def prepare(wave, plan, args, capture):
    """Return a resolved request or a non-observation with the next decision."""
    remaining()
    target = args["signal"]
    picked = None
    if "select" not in args:
        picked = wave_pick.choose(plan, wave.max_signals, clock=args.get("clock"),
                                  edge=args.get("edge"), accept=args.get("accept"),
                                  terms=args.get("symptom", ""))
    clean = {k: v for k, v in args.items() if k not in FIELDS}
    if picked and picked["clock"]:
        clean.update(clock=picked["clock"], edge=picked["edge"])
    selection = dict(scope_basis="specified")
    if "scope" not in args:
        clean["scope"], selection = _scope(wave, plan, target, args.get("prefix"))
        if clean["scope"] is None:
            return None, None, selection
    info = dict(wave.info(), max_ticks=str(wave.max_ticks))
    window = _time(wave, args, capture, info)
    if window["status"] != "ready":
        return None, None, dict(window, observed=False, scope=clean["scope"],
                               time_unit=info["time_unit"], signal=target)
    clock = clean.get("clock")
    if (clock and picked and "start" not in args and "period" not in args
            and "span" not in args and window.get("at")):
        calibrated = _period(wave, clean["scope"], clock, clean["edge"], window, info)
        if calibrated is not None:
            if any("64 KiB" in n for n in window["notes"]):
                calibrated["notes"].append("Only complete lines in the last 64 KiB were considered.")
            window = calibrated
    clean.update(start=window["start"], end=window["end"])
    auto = dict(selection, window=window,
                selection="explicit" if picked is None else "source")
    if picked:
        auto["requested"] = picked["select"]
        auto["notes"] = picked["notes"]
        if picked["accept_hint"]:
            auto["accept_hint"] = picked["accept_hint"]
        if picked["alternates"]:
            auto["alternates"] = picked["alternates"][:2]
    return clean, picked, auto
