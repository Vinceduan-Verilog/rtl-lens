"""Complete only caller-supplied healthy attempts. No observation or log access."""

import assertion_declarations
import assertion_semantics as sem
import assertion_syntax


def declarations(source, module=""):
    """Map a name to (element width, signed, optional literal constant)."""
    return assertion_declarations.scan(source, module)[0]


def _requests(parsed, elements, selects):
    """Yield sample dependencies in the phase where each operand is evaluated."""
    disable, gate, op, result = parsed
    target = 1 if op == "|->" else 2
    seen = set()

    def walk(node, at):
        if not node or (node, at) in seen:
            return
        if at < 0:
            raise ValueError
        seen.add((node, at))
        if node[0] in ("bit", "slice"):
            base = node[1]
            if base[0] == "name":
                selects.add((at, base[1]))
            elif base[0] == "bit":
                # The replay grammar requires an element key for a double select.
                elements.add(base[1][1])
        if node[0] == "name":
            yield at, node[1], None
        elif node[0] == "bit" and node[1][0] == "name":
            yield from walk(node[2], at)
            yield at, node[1][1], node[2]
        elif node[0] in ("$past", "$stable"):
            yield from walk(node[1], at - 1)
            if node[0] == "$stable":
                yield from walk(node[1], at)
        else:
            for child in node[1:]:
                if isinstance(child, tuple):
                    yield from walk(child, at)

    yield from walk(disable, 1)
    yield from walk(disable, target)
    yield from walk(gate, 1)
    yield from walk(result, target)


def _literal(bits, width, signed):
    return f"{width}'{'s' if signed else ''}h{bits:x}"


def _size(key, raw, fact):
    width, signed, const = fact
    word = sem._observation(raw)
    if ((word.width and word[:2] != (width, signed)) or word.bits.bit_length() > width
            or (const is not None and word.bits != const)):
        raise ValueError(f"{key} conflicts with its RTL width, sign or constant.")
    return raw if word.width else _literal(word.bits, width, signed)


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
    elements, selects = set(), set()
    requests = list(_requests(parsed, elements, selects))
    if isinstance(facts, assertion_declarations.ModuleFacts):
        # A sized observation gives a width but cannot establish dimension
        # order, index direction or the mapping from subscripts to bits.
        unresolved = sorted((at, name) for at, name in selects if name not in facts)
        if unresolved:
            info["unresolved_layout"] = sorted({name for _, name in unresolved})[:12]
        for at, name in unresolved:
            frame = frames[at]
            if name in frame or (
                name in elements and any(key.startswith(name + "[") for key in frame)
            ):
                raise ValueError(f"Cannot select bits from {name} without a known RTL layout.")
    used = {name for _, name, _ in requests}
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
    for at, frame in enumerate(frames):
        for key, raw in frame.items():
            root = key.split("[")[0]
            if root not in used or root not in facts:
                continue
            fact = facts[root]
            if root in arrays:
                low, high, packed = arrays[root]
                if root == key:
                    if not packed:
                        raise ValueError(f"Use an explicit healthy element {root}[index].")
                    fact = (fact[0] * (high + 1), False, None)
                    if fact[0] > 256:
                        raise ValueError(f"Use {root}[index] for a packed vector above 256 bits.")
                elif not low <= int(key[len(root) + 1:-1]) <= high:
                    raise ValueError(f"{key} is outside the declared bounds.")
            elif root != key:
                if int(key[len(root) + 1:-1]) >= fact[0] or fact[2] is not None:
                    raise ValueError(f"Use the complete vector {root}.")
                fact = (1, False, None)
            put(at, key, _size(key, raw, fact))

    for at, name, _ in requests:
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
    for at, name, expr in requests:
        key = name
        array = arrays.get(name)
        if name in elements and name in facts and not array:
            raise ValueError(f"Double select conflicts with the scalar/vector declaration of {name}.")
        element = array or name in elements
        if expr is None and array:
            raise ValueError(f"Use {name}[index] for each array access.")
        if expr is not None:
            idx = replay.word(expr, at)
            value = idx.number(idx.signed)
            if value is None:
                if element or name not in frames[at]:
                    missing.append(f"{sem._PHASES[at]}.{name}[?]")
                continue
            if not 0 <= value <= 999999999 or (array and not array[0] <= value <= array[1]):
                raise ValueError(f"{name} index outside supported bounds.")
            if element or (name not in frames[at] and name not in facts):
                key = f"{name}[{value}]"
            if array and array[2] and name in frames[at]:
                # Only packed vectors with literal descending ranges have a
                # known lane order. Never pack an unpacked array by convention.
                width = facts[name][0]
                elem = (words[at][name].bits >> (width * value)) % (1 << width)
                put(at, key, _literal(elem, width, False))
                words[at][key] = sem._observation(frames[at][key])
                replay = sem._Replay(words)
                split.add((at, name))
            elif name not in arrays and f"{name}[{value}]" in frames[at]:
                key = f"{name}[{value}]"
        if key not in frames[at]:
            missing.append(f"{sem._PHASES[at]}.{key}")

    for at, name in split:
        del frames[at][name]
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
        result = _fill(parsed, healthy, facts, arrays, assume_enabled, info)
        info["status"] = "partial" if info["missing"] or result is None else "complete"
    except ValueError as error:
        result = None
        info["warnings"].append(str(error) or "Unsupported property, sample or history depth.")
    for key in ("filled", "missing", "assumptions"):
        items = list(dict.fromkeys(info[key]))
        if len(items) > 12:
            info[key + "_omitted"] = len(items) - 12
        info[key] = items[:12]
    return result, info
