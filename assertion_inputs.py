"""Complete only caller-supplied healthy attempts. No observation or log access."""

import re

import assertion_declarations
import assertion_semantics as sem
import assertion_syntax


def declarations(source, module=""):
    """Map a name to (element width, signed, optional literal constant)."""
    return assertion_declarations.scan(source, module)[0]


def _literal(bits, width, signed):
    return f"{width}'{'s' if signed else ''}h{bits:x}"


def _size(key, raw, fact):
    width, signed, const = fact
    word = sem._observation(raw)
    if ((word.width and word[:2] != (width, signed)) or word.bits.bit_length() > width
            or (const is not None and word.bits != const)):
        raise ValueError(f"{key} conflicts with its RTL width, sign or constant.")
    return raw if word.width else _literal(word.bits, width, signed)


def _dimensions(arrays, name):
    if name not in arrays:
        return ()
    inner = getattr(arrays, "inner", {}).get(name)
    return (arrays[name], inner) if inner else (arrays[name],)


def _fact(key, root, fact, dims):
    """Validate the complete address, including cells not used in this attempt."""
    indices = [int(v) for v in re.findall(r"\[(\d+)\]", key)]
    if not dims:
        if not indices:
            return fact
        if len(indices) != 1 or indices[0] >= fact[0] or fact[2] is not None:
            raise ValueError(f"Use the complete vector {root}.")
        return 1, False, None
    if not indices and len(dims) == 1 and dims[0][2]:
        width = fact[0] * (dims[0][1] + 1)
        if width > 256:
            raise ValueError(f"Use {root}[index] for a packed vector above 256 bits.")
        return width, False, None
    if len(indices) != len(dims):
        raise ValueError(f"Use an explicit healthy element {root}" + "[index]" * len(dims) + ".")
    if any(not lo <= value <= hi for value, (lo, hi, _) in zip(indices, dims)):
        raise ValueError(f"{key} is outside the declared bounds.")
    return fact


def _enable(disable, facts):
    if not disable:
        return None, None
    invert = disable[0] == "not"
    ref = disable[1] if invert else disable
    if ref[0] == "name":
        key = ref[1]
        width, _, const = facts.get(key, (1, False, None))
        if width == 1 and const is None:
            return key, int(invert)
    return None, None


def _fill(parsed, healthy, facts, arrays, assume_enabled, info):
    frames = [{}, {}, {}]
    if healthy is not None:
        sem.validate(healthy)
        by_phase = healthy if isinstance(healthy.get("pre"), dict) else {"pre": healthy}
        frames = [dict(by_phase.get(p, {})) for p in sem._PHASES]
    requests = list(assertion_syntax.accesses(*parsed))
    if isinstance(facts, assertion_declarations.ModuleFacts):
        # A sized observation gives a width but cannot establish dimension
        # order, index direction or the mapping from subscripts to bits.
        selects = {(at, name) for at, name, idx, part in requests if idx or part}
        elements = {name for _, name, idx, part in requests if len(idx) + bool(part) > 1}
        unresolved = sorted((at, name) for at, name in selects if name not in facts)
        if unresolved:
            info["unresolved_layout"] = sorted({name for _, name in unresolved})[:12]
        for at, name in unresolved:
            frame = frames[at]
            if name in frame or (
                name in elements and any(key.startswith(name + "[") for key in frame)
            ):
                raise ValueError(f"Cannot select bits from {name} without a known RTL layout.")
    used = {name for _, name, _, _ in requests}
    reset, enabled = _enable(parsed[0], facts) if assume_enabled else (None, None)
    if reset in arrays:
        reset = None
    filled, missing = info["filled"], info["missing"]

    def put(at, key, value):
        if frames[at].get(key) == value:
            return
        if key not in frames[at] and len(frames[at]) >= 32:
            raise ValueError("Completion exceeds 32 observations on an edge.")
        frames[at][key] = value
        filled.append(f"{sem._PHASES[at]}.{key}={value}")

    # Type the same observation consistently on every edge, even if only one
    # edge is used by the property. Never change a caller-supplied sized value.
    ranks = {}
    for at, frame in enumerate(frames):
        for key, raw in frame.items():
            root = key.split("[")[0]
            ranks[root] = key.count("[")
            if root not in used or root not in facts:
                continue
            fact = _fact(key, root, facts[root], _dimensions(arrays, root))
            put(at, key, _size(key, raw, fact))

    for at, name, _, _ in requests:
        if name in frames[at]:
            continue
        width, signed, const = facts.get(name, (None, False, None))
        if const is not None:
            put(at, name, _literal(const, width, signed))
        elif name == reset and at > 0 and healthy is not None:
            if width is None:
                # Match an explicitly sized reset on another edge, without
                # borrowing its sampled value or overriding an active reset.
                for frame in frames:
                    if name in frame:
                        width, signed = sem._observation(frame[name])[:2]
                        break
                if width not in (None, 1):
                    continue
            put(at, name, _literal(enabled, width, signed) if width else enabled)
            info["assumptions"].append(f"{sem._PHASES[at]}.{name}={enabled} (disable iff inactive)")

    words = [{k: sem._observation(v) for k, v in frame.items()} for frame in frames]
    replay = sem._Replay(words)
    split = set()
    for at, name, indices, part in requests:
        key = name
        dims = _dimensions(arrays, name)
        depth = len(dims)
        if name in facts:
            if len(indices) < depth or len(indices) + bool(part) > depth + 1:
                raise ValueError(f"Selection conflicts with the declared dimensions of {name}.")
            if part and not 0 <= part[1] <= part[0] < facts[name][0]:
                raise ValueError(f"{name} slice is outside the declared width.")
        else:
            # Without RTL only explicit elements can establish nested reads.
            depth = max(len(indices) + bool(part) - 1, ranks.get(name, min(2, len(indices))))
        for pos, expr in enumerate(indices):
            idx = replay.word(expr, at)
            value = idx.number(idx.signed)
            if value is None:
                if pos < depth:
                    key += "[?]"
                continue
            if not 0 <= value <= 999999999:
                raise ValueError(f"{name} index outside supported bounds.")
            if pos < len(dims):
                low, high, _ = dims[pos]
                if not low <= value <= high:
                    raise ValueError(f"{name} index outside declared bounds.")
            elif name in facts and value >= facts[name][0]:
                raise ValueError(f"{name} bit outside declared width.")
            if pos < depth or (not pos and not dims and f"{name}[{value}]" in frames[at]):
                key += f"[{value}]"
            if not pos and len(dims) == 1 and dims[0][2] and name in words[at]:
                # Only packed vectors with literal descending ranges have a
                # known lane order. Never pack an unpacked array by convention.
                width = facts[name][0]
                elem = (words[at][name].bits >> (width * value)) % (1 << width)
                frames[at].pop(name, None)
                put(at, key, _literal(elem, width, False))
                words[at][key] = sem._observation(frames[at][key])
                replay = sem._Replay(words)
                split.add(name)
        if key not in frames[at]:
            missing.append(f"{sem._PHASES[at]}.{key}")

    # A packed word on an unused edge was already checked above. Do not mix
    # that word with sparse elements or copy a selector from the other edge.
    for at, frame in enumerate(frames):
        for name in sorted(split.intersection(frame)):
            del frame[name]
            info.setdefault("unused_packed", []).append(f"{sem._PHASES[at]}.{name}")
            if at == 1 and not frame:
                # A pre frame is mandatory even for a literal trigger. Keep
                # its observed low lane as data only, never as an index.
                width = facts[name][0]
                put(at, name + "[0]", _literal(words[at][name].bits % (1 << width), width, False))
    if healthy is None:
        return None
    result = {p: frame for p, frame in zip(sem._PHASES, frames) if frame}
    sem.validate(result)
    return result


def complete(property_text, healthy=None, source="", module="", *, assume_enabled=False, scanned=None):
    """Return (attempt or None, bounded provenance). Completeness is not a pass."""
    info = dict(status="unknown", filled=[], missing=[], assumptions=[], warnings=[])
    try:
        parsed = assertion_syntax.parse(property_text)
        facts, arrays = assertion_declarations.scan(source, module) if scanned is None else scanned
        if (source or module) and not facts:
            info["warnings"].append("No unique supported module declarations within source limits.")
            if not isinstance(facts, assertion_declarations.ModuleFacts) and any(
                len(idx) + bool(part) > 1 for _, _, idx, part in assertion_syntax.accesses(*parsed)
            ):
                raise ValueError("Cannot verify nested selection without a unique requested module.")
        result = _fill(parsed, healthy, facts, arrays, assume_enabled, info)
        info["status"] = "partial" if info["missing"] or result is None else "complete"
    except ValueError as error:
        result = None
        info["warnings"].append(str(error) or "Unsupported property, sample or history depth.")
    for key in ("filled", "missing", "assumptions", "unused_packed"):
        if key not in info:
            continue
        items = list(dict.fromkeys(info[key]))
        if len(items) > 12:
            info[key + "_omitted"] = len(items) - 12
        info[key] = items[:12]
    return result, info
