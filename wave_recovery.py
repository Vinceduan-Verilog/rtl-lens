"""Bounded selections and fail-closed recovery for a source-verified local plan."""

from fsdb_reader import ReadFailure, blocked_names, parse_time, read_budget, remaining, valid_leaf
from wave_view import packed_bit


DEFAULT_EDGE = "posedge"


def edge_warning(plan, args):
    """Keep the documented default separate from the RTL sampling candidate."""
    if "clock" not in args or "edge" in args:
        return None
    note = "Edge omitted. The default is posedge. "
    sample = plan.get("sampling", {})
    if (plan.get("status") != "found" or plan.get("freshness", {}).get("status") != "verified"
            or plan.get("coverage", {}).get("partial", True) or plan.get("stops")
            or sample.get("edge") not in ("posedge", "negedge")):
        reason = "No confirmed unique RTL edge."
    elif sample.get("clock") != args["clock"]:
        reason = "The RTL clock candidate differs from the requested clock."
    elif sample["edge"] == DEFAULT_EDGE:
        return None
    else:
        return dict(
            message=note + "The RTL plan suggests negedge on this clock. Verify the active "
            "branch before interpreting transfers. If applicable repeat with edge=negedge.",
            correction={"edge": "negedge"},
        )
    return dict(message=note + reason + " Check the clock and set edge explicitly.")


class ReadHint(ValueError):
    """An optional corrected call. The client chooses whether to retry it."""

    def __init__(self, message, retry):
        super().__init__(message)
        self.retry = retry


def _allowed(name, candidates):
    return valid_leaf(name) and (name in candidates or name.partition("[")[0] in candidates)


def _unique(items):
    return list(dict.fromkeys(name for name in items if name))


def planned_call(wave, plan, args, *, retry=False):
    """Build a fresh, source-bounded suggestion. Never consult the capture here."""
    candidates = plan["signals"]
    limit = wave.max_signals
    proposed = dict(args)
    sampling = plan.get("sampling", {})
    clock = proposed.get("clock") or sampling.get("clock")
    if retry and "clock" not in args and "accept" not in args:
        clock = None
    if not _allowed(clock, candidates) or limit < 2:
        if "clock" in args:
            return None
        clock = None
    accept = proposed.get("accept", [] if retry else sampling.get("accept", []))
    if not clock or not all(_allowed(n, candidates) and n != clock for n in accept):
        if "accept" in args:
            return None
        accept = []
    names = [n for n in proposed.get("select", []) if _allowed(n, candidates)]
    controls = [(packed_bit(n, names) or (n,))[0] for n in accept]
    # A retry must not reinterpret an out-of-range packed bit as an
    # unpacked element. Keep the originally selected declaration.
    for n, control in zip(accept, controls):
        if n == control and "[" in n and any(
            x.startswith(n.rpartition("[")[0] + "[") and ":" in x for x in names
        ):
            return None
    target = args["signal"]
    if not _allowed(target, candidates):
        return None
    # An explicitly indexed request takes precedence over the matching base.
    words = {n.partition("[")[0] for n in names if "[" in n}
    first = [target] if target not in words else [n for n in names if n.startswith(target + "[")][:1]
    if len(_unique(first + [clock] + controls)) > limit:
        if "accept" in args:
            return None
        accept = []
        controls = []
    selected = _unique(first + [clock] + controls + names + ([] if retry and names else candidates))
    selected = [n for n in selected if n not in words and _allowed(n, candidates)][:limit]
    if not selected or not set(controls).issubset(selected) or (clock and clock not in selected):
        return None
    for key in ("clock", "edge", "accept", "select"):
        proposed.pop(key, None)
    if clock and clock in selected:
        proposed["clock"] = clock
        default_edge = DEFAULT_EDGE if "clock" in args else sampling.get("edge", DEFAULT_EDGE)
        proposed["edge"] = args.get("edge", default_edge)
        if accept and set(controls).issubset(selected):
            proposed["accept"] = accept
    if "select" in args or len(candidates) > limit:
        proposed["select"] = selected
    return proposed


def _reject(wave, plan, args, message):
    suggestion = planned_call(wave, plan, args, retry=True)
    if suggestion and suggestion != args:
        raise ReadHint(message + " Review the proposed selection and sampling conditions.", suggestion)
    raise ValueError(message)


def _selection(wave, plan, args):
    candidates = plan["signals"]
    must = _unique([args.get("clock"), *args.get("accept", [])])
    selected = args.get("select")
    explicit = selected is not None
    if explicit and args.get("accept"):
        # A packed bit has no separate FSDB ID. Only explicit full declaration
        # ranges can establish direction; bare vector names are ambiguous.
        must = _unique([args.get("clock"), *[
            (packed_bit(n, selected) or (n,))[0] for n in args["accept"]
        ]])
    if not explicit:
        selected = _unique([args["signal"], *must, *candidates])[: wave.max_signals]
    unknown = [n for n in _unique(selected + must) if not _allowed(n, candidates)]
    if unknown or len(selected) > wave.max_signals:
        detail = " Outside plan: " + ", ".join(unknown[:3]) + "." if unknown else ""
        if unknown:
            detail += " Use wave_plan.signals for this exact target. Plan unrelated nets separately."
        _reject(wave, plan, args, f"Select up to {wave.max_signals} planned signals." + detail)
    if args.get("accept") and not args.get("clock"):
        _reject(wave, plan, args, "Supply the sampling clock for accept.")
    if args.get("clock") in args.get("accept", []):
        _reject(wave, plan, args, "The clock cannot be an acceptance condition.")
    missing = [n for n in must if n not in selected]
    if missing:
        _reject(wave, plan, args, "Missing clock or condition: " + ", ".join(missing))
    return selected, must


def _interval(wave, args):
    info = wave.info()
    left, right = [parse_time(args[key], info["time_unit"]) for key in ("start", "end")]
    if left > right:
        raise ValueError("Reversed time window. Check start and end.")
    begin = max(left, int(info.get("first_tick") or 0))
    stop = min(right, int(info.get("last_tick") or right), begin + wave.max_ticks)
    if begin > stop:
        raise ReadFailure("range")
    if begin != left or stop != right:
        raise ReadHint(
            "Window exceeds the recording or tick budget. Retry the proposed intersection "
            "in ticks, then continue from its end if needed.",
            dict(args, start=str(begin), end=str(stop)),
        )


def _index_words(wave, args, base, selected, refs, selectors):
    # An observed selector prioritizes probes. It cannot prove a transfer.
    indices = {row["index"] for row in refs if row["base"] == base}
    if len(indices) != 1 or not indices.issubset(selected):
        return []
    index = indices.pop()
    # Scope, window and change cap are fixed within one read_window. Retain
    # only known small index values, never a signal frame or a failed probe.
    if index not in selectors:
        _, _, _, data = wave.read(
            args["scope"], [index], args["start"], args["end"], min(16, args.get("changes", 32))
        )
        signal = data[index]
        values = [signal["initial"]] + [value for _, value in signal["changes"]]
        selectors[index] = [
            int(bits, 2) for bits in values
            if signal["width"] <= 32 and bits and set(bits) <= {"0", "1"}
        ]
    return _unique(f"{base}[{value}]" for value in selectors[index])


def _recover_array(wave, args, base, selected, protected, plan, selectors):
    """Try only concrete dumped words. Keep the original clock, predicates and target."""
    words, cut = wave.elements(args["scope"], base)
    if not words:
        return None
    observed = []
    if len(words) > 2 or cut:
        observed = _index_words(wave, args, base, selected, plan.get("indexed", []), selectors)
        ranked = [word for word in observed if valid_leaf(word) and (cut or word in words)]
        words = _unique(ranked + words)
    # Never evict an explicitly selected neighbour. A sampled subset has no
    # implied ownership. Keep the source order when choosing among words.
    free = wave.max_signals - len(selected) + 1
    evict = []
    if "select" not in args:
        for name in reversed(selected[1:]):
            if free >= min(len(words), 2):
                break
            if name != base and name not in protected and "[" not in name:
                evict.append(name)
                free += 1
    chosen = [w for w in words if w not in selected][:min(2, free)]
    if not chosen:
        return None
    updated = []
    for name in selected:
        if name not in evict:
            updated.extend(chosen if name == base else [name])
    return updated, dict(
        base=base, sample=chosen, omitted=evict, more=cut or len(words) > len(chosen),
        selector_matches=[word for word in chosen if word in observed],
        next="Verify the index. Use wave_scopes with scope and base signal for more words.",
    )


def read_window(wave, plan, args):
    # Standalone callers get the same bound. A running tool retains the
    # earlier deadline that includes the initial RTL plan.
    with read_budget(wave.total_seconds):
        try:
            return _read_window(wave, plan, args)
        except ReadHint as exc:
            if "clock" not in args or "edge" in args:
                raise
            # Selection, window and missing-net repairs must retain the same edge.
            # Warn before an implicit default becomes explicit in the retry.
            warning = edge_warning(plan, args)
            prefix = warning["message"] + " " if warning else ""
            raise ReadHint(prefix + str(exc), dict(exc.retry, edge=DEFAULT_EDGE)) from None


def _focused(selected, target, must, plan):
    # Preserve the target, including all concrete array samples, and every
    # sampling condition. This never changes an explicit list of signals.
    family = [n for n in selected if n == target or n.startswith(target + "[")]
    if not family:
        return selected
    needed = set(family + must)
    for n in selected:
        roles = plan.get("roles", {}).get(n, ())
        if "clock" in roles:
            needed.add(n)
    for ref in plan.get("indexed", []):
        if ref["base"] == target:
            needed.add(ref["index"])
    return [n for n in selected if n in needed]


class MappingBlocked(ReadFailure):
    """A protected name is not accessible. No transfer predicate has been relaxed."""

    def __init__(self, mask, names, target, must):
        super().__init__("mapping_limit", mask)
        self.blocked = names
        # The first error block is capped at 400 characters. Show the target
        # before any optional neighbours, with an explicit count.
        ordered = sorted(names, key=lambda n: (
            not (n == target or n.startswith(target + "[")), n not in must,
        ))
        display = []
        for name in ordered:
            if len(", ".join(display + [name])) > 156:
                break
            display.append(name)
        extra = f" (+{len(names) - len(display)} more)" if len(display) < len(names) else ""
        self.args = (f"{self} Blocked {len(names)}: {', '.join(display)}{extra}.",)


def _without_blocked(args, selected, must, exc, inferred_clock):
    """The SDK rejected these positions before any load. Never drop requested evidence."""
    names = blocked_names(selected, exc.index)
    target = args["signal"]
    required = set(must)
    if inferred_clock:
        required.discard(args["clock"])
    if (required.intersection(names)
            or any(n == target or n.startswith(target + "[") for n in names)):
        raise MappingBlocked(exc.index, names, target, must)
    kept = [s for s in selected if s not in names]
    if not kept:
        raise MappingBlocked(exc.index, names, target, must)
    if "select" in args:
        # If array recovery expanded a name, do not rewrite the user's word selection.
        retry = [n for n in args["select"] if n not in names]
        if not retry or retry == args["select"] or not required.issubset(retry):
            raise MappingBlocked(exc.index, names, target, must)
        raise ReadHint(str(MappingBlocked(exc.index, names, target, must)) + " Review this subset.",
                       dict(args, select=retry))
    return kept, names


def _read_window(wave, plan, args):
    selected, must = _selection(wave, plan, args)
    _interval(wave, args)
    explicit = "select" in args
    scope = args["scope"]
    indexed = {row["base"] for row in plan.get("indexed", [])}
    important = {"clock", "reset", "write_index", "index"}
    # A direct enable can stand in for its redundant upstream operands.
    # Explicitly selected predicates are never evicted.
    fire = set(plan.get("sampling", {}).get("accept", ()))
    if not fire or not fire.issubset(selected):
        important.add("handshake")
    protected = set(must) | indexed | fire | {
        name for name, roles in plan["roles"].items() if important.intersection(roles)
    }
    recovery = []
    selectors = {}
    if not explicit:
        omitted = [n for n in plan["signals"] if n not in selected]
        if omitted:
            recovery.append(dict(omitted=omitted, reason="signal budget"))
    # Two missing names and at most one strict subset for an SDK dependency
    # overflow. Generic load failures and resource errors stay terminal.
    narrowed = False
    missing = 0
    filtered = False
    for attempt in range(5):
        remaining()
        try:
            result = wave.read(scope, selected, args["start"], args["end"], args.get("changes", 32))
            return result, recovery
        except ReadFailure as exc:
            if exc.kind == "mapping_limit":
                if filtered or attempt == 4:
                    raise MappingBlocked(exc.index, blocked_names(selected, exc.index),
                                         args["signal"], must) from None
                inferred = bool(plan.get("_implicit_clock") and args.get("clock")
                                and not args.get("accept") and not explicit)
                selected, omitted = _without_blocked(args, selected, must, exc, inferred)
                if args.get("clock") in omitted:
                    must = [n for n in must if n not in omitted]
                recovery.append(dict(
                    reason="mapping_limit", omitted=omitted,
                    next="Pre-load mapping guard. Omitted nets are unknown. Do not shrink the interval.",
                ))
                filtered = True
                continue
            if exc.kind == "dependency_limit" and explicit:
                # Preserve the original requested array names, not any
                # provisional sample chosen by an earlier discovery attempt.
                keep = _focused(args["select"], args["signal"], must, plan)
                if len(keep) < len(args["select"]) and set(must) <= set(keep):
                    raise ReadHint(str(exc) + " Retry the proposed subset and verify omitted gates separately.",
                                   dict(args, select=keep)) from None
                raise
            if exc.kind == "dependency_limit" and not explicit and not narrowed:
                smaller = _focused(selected, args["signal"], must, plan)
                if len(smaller) == len(selected):
                    raise
                recovery.append(dict(omitted=[n for n in selected if n not in smaller],
                                     reason="physical dependency limit",
                                     next="Only retained nets are observed. Read omitted gates separately."))
                selected, narrowed = smaller, True
                continue
            if exc.kind != "missing" or exc.index is None or not 0 <= exc.index < len(selected):
                raise
            name = selected[exc.index]
            reason = f"{exc} Check {name}."
            if name in must or "[" in name or missing >= 2:
                raise ValueError(reason) from None
            missing += 1
            if (not explicit and missing == 2 and name != args["signal"] and name in indexed
                    and any(n in indexed and n != name for n in selected)):
                # Another unresolved base may exhaust the last read. Preserve
                # the target, its selector, the sampling clock and predicates.
                smaller = _focused(selected, args["signal"], must, plan)
                if smaller and name not in smaller and len(smaller) < len(selected):
                    recovery.append(dict(omitted=[n for n in selected if n not in smaller],
                                         reason="multiple unresolved array bases",
                                         next="Read required neighbouring words by exact element name."))
                    selected = smaller
                    continue
            if name in indexed or name == args["signal"]:
                remaining()
                fixed = _recover_array(wave, args, name, selected, protected, plan, selectors)
                if fixed:
                    selected, note = fixed
                    recovery.append(note)
                    continue
            if name == args["signal"] or "clock" in plan["roles"].get(name, []):
                raise ValueError(reason) from None
            rest = [n for n in selected if n != name]
            if not rest:
                raise ValueError(reason) from None
            if explicit:
                keep = [n for n in args["select"] if n != name]
                if not keep or keep == args["select"]:
                    raise ValueError(reason) from None
                raise ReadHint(reason + " Retry without this net.", dict(args, select=keep)) from None
            recovery.append(dict(omitted=[name], reason="not dumped"))
            selected = rest
            # A second missing optional reference is common in generated RTL.
            # Finish on the target instead of guessing another hierarchy.
            if missing == 2 and not narrowed:
                smaller = _focused(selected, args["signal"], must, plan)
                if len(smaller) < len(selected):
                    recovery.append(dict(omitted=[n for n in selected if n not in smaller],
                                         reason="repeated missing optional nets"))
                    selected = smaller
    raise AssertionError("unreachable recovery state")
