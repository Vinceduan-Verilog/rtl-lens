"""Bounded source candidates for a status signal, using schema 7 driver facts."""

import json
import re

from lex_sv import IDENT, identifiers

_MAX_WRITES = 24
_MAX_LOOKUPS = 32
_MAX_EVIDENCE = 16
_MAX_BYTES = 8000
_BASED = re.compile(r"([1-9][0-9]{0,4})?\s*'\s*([bodh])\s*([0-9a-f][0-9a-f_]*)", re.IGNORECASE)
_NOTE = (
    "Static candidates in source order. Else guards already contain the negation. "
    "Match compares encodings for simple whole-output writes. An unresolved width or "
    "select leaves match unknown. Equal codes cannot confirm which guard fired. "
    "Evidence follows up to two levels of unique "
    "unconditional continuous assignments."
)


def _number(text, observation=False):
    """Decode a complete unsigned value without casts, evaluation or truncation."""
    if not isinstance(text, str) or len(text) > 280:
        return None
    text = text.strip()
    if text == "'0":
        return 0
    if observation and re.fullmatch(r"0[xX][a-fA-F0-9][a-fA-F0-9_]*", text):
        return int(text.replace("_", ""), 16)
    if re.fullmatch(r"[0-9][0-9_]*", text):
        value = int(text.replace("_", ""))
        # Unsized decimal SV constants can have a signed interpretation.
        return value if observation or value.bit_length() < 32 else None
    match = _BASED.fullmatch(text)
    if match:
        width, radix, digits = match.groups()
        if radix.lower() == "b" and not re.fullmatch("[01_]+", digits):
            return None
        try:
            value = int(digits.replace("_", ""), {"b": 2, "o": 8, "d": 10, "h": 16}[radix.lower()])
        except ValueError:
            return None
        if not width or value.bit_length() <= int(width):
            return value
    return None


def _expression(text, stops):
    if len(text) > 280:
        text = text[:277] + "..."
    if not text or text.endswith("..."):
        stops.add("clipped_expression")
    return text


def _routes(rows, constant, observed, limit, stops):
    expected = _number(observed, observation=True)
    if observed is not None and expected is None:
        stops.add("invalid_observed")
    if len(rows) > limit:
        stops.add("route_limit")

    routes, constants = [], {}
    for row in rows[:_MAX_WRITES]:
        rhs = _expression(row["detail"], stops)
        controls = row.get("controls", [])
        # At scanner capacity, earlier tests may have been dropped.
        events = [v for k, v in controls[:9] if k == "event"]
        if len(controls) >= 8 + bool(events):
            stops.add("guard_limit")
        guards = [[k, _expression(v, stops)] for k, v in controls[:9] if k != "event"]
        route = {"line": row["line"], "value": rhs, "guards": guards}
        if events:
            route["event"] = _expression(events[0], stops)
        number = _number(rhs)
        definition = None
        if len(rhs) < 256 and IDENT.fullmatch(rhs):
            if rhs not in constants:
                constants[rhs] = constant(rhs)
            definition = constants[rhs]
            if definition:
                literal = _expression(definition["value"], stops)
                number = _number(literal)
                if number is not None:
                    route.update(literal=literal, constant_line=definition["line"])
        if observed is not None:
            if "output_bits" in row and number is not None:
                width = row["output_bits"]
                if definition:
                    param_bits = definition.get("bits")
                    if param_bits:
                        route["constant_bits"] = param_bits
                        if number.bit_length() > param_bits:
                            route["constant_narrowed"] = True
                        number &= (1 << param_bits) - 1
                    elif not definition.get("untyped"):
                        stops.add("constant_width_unknown")
                        number = None
                if not width or not row.get("whole"):
                    stops.add("destination_unknown")
                    number = None
                elif expected is not None and expected.bit_length() > width:
                    stops.add("observed_out_of_range")
                    number = None
                elif number is not None:
                    written = number & ((1 << width) - 1)
                    route["encoded"] = hex(written)
                    if written != number:
                        route["narrowed"] = True
                    number = written
            if number is None or expected is None:
                route["match"] = "unknown"
            else:
                route["match"] = "same" if number == expected else "different"
        routes.append(route)

    # Prefer matching candidates for the budget only. Preserve distinct
    # writes, including those with identical codes on the same source line.
    routes.sort(key=lambda r: r["line"])
    preferred = sorted(range(len(routes)), key=lambda i: routes[i].get("match") != "same")
    selected, size = [], 0
    for index in preferred[:limit]:
        length = len(json.dumps(routes[index])) + 2
        if size + length > _MAX_BYTES - 600:
            stops.add("output_limit")
            continue
        selected.append(index)
        size += length
    return [routes[i] for i in sorted(selected)]


def _names(expressions):
    for expr in expressions:
        if not expr.endswith("..."):
            # Keep the arguments of calls, skipping the function itself.
            yield from identifiers(re.sub(r"\b[A-Za-z_][\w$]*\s*(?=\()", " ", expr))


def _evidence(signal, routes, lookup, stops):
    # Look up inner branch conditions before data terms. Never invert an
    # else condition or flatten alternatives into a list of requirements.
    routes = sorted(routes, key=lambda r: r.get("match") != "same")
    expressions = [
        expr
        for route in routes
        for kind, expr in reversed(route["guards"])
        if kind in ("if", "else", "case", "casez", "casex")
    ]
    expressions.extend(r["value"] for r in routes if "literal" not in r)
    seen = {signal}
    for _ in range(2):
        children = []
        for name in _names(expressions):
            if name in seen:
                continue
            if len(name) >= 256:
                stops.add("unsupported_name")
                continue
            if len(seen) > _MAX_LOOKUPS:
                stops.add("lookup_limit")
                return
            seen.add(name)
            drivers = lookup(name)
            if not drivers or len(drivers) != 1:
                continue
            row = drivers[0]
            if row["target"] != "assign" or row.get("controls"):
                continue
            rhs = _expression(row["detail"], stops)
            if rhs and not rhs.endswith("..."):
                yield {"name": name, "line": row["line"], "rhs": rhs}
                children.append(rhs)
        expressions = children


def describe(signal, rows, lookup, constant, observed=None, limit=8):
    """List writes and bounded supporting definitions without evaluating the RTL."""
    stops = set()
    routes = _routes(rows, constant, observed, max(1, min(limit, _MAX_WRITES)), stops)
    result = {"routes": routes, "evidence": [], "partial": False, "note": _NOTE}
    for item in _evidence(signal, routes, lookup, stops):
        if len(result["evidence"]) >= _MAX_EVIDENCE:
            stops.add("evidence_limit")
            break
        result["evidence"].append(item)
        if len(json.dumps(result)) > _MAX_BYTES - 256:
            result["evidence"].pop()
            stops.add("output_limit")
            break
    if stops:
        result.update(partial=True, stops=sorted(stops))
    return result
