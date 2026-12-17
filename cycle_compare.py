"""Compare indexed overrides of a complemented mask with clocked writes."""

from dataclasses import dataclass
import json
import re

from cycle_walk import _clock
from lex_sv import IDENT, identifiers, tokenize


_BIT = re.compile(r"(?:1?'[bBoOdDhH]0*|')?([01])")
_INVERSE = re.compile(r"~([A-Za-z_][A-Za-z0-9_$]*)")


def _guard(tests):
    return " && ".join(f"({x})" for x in tests) if len(tests) > 1 else "".join(tests)


def _contradiction(tests):
    """Recognize opposite literals, including the scanner's !( !x ) else guard."""
    signs = {}
    for test in tests:
        terms = [test]
        # Keep an excluded compound guard intact. Only split flat conjunctions.
        if "&&" in test and not any(c in test for c in ("(", "||", "?")):
            terms.extend(test.split("&&"))
        for term in terms:
            negative = False
            term = _outer(tokenize(term)[0])
            while term.startswith("!"):
                inner = _outer(tokenize(term[1:])[0])
                if inner == term[1:] and not re.fullmatch(r"!*\w+(?:\[\w+\])*", inner):
                    break
                negative = not negative
                term = inner
            if term and signs.setdefault(term, negative) != negative:
                return True
    return False


def _outer(tokens):
    """Remove redundant parentheses, preserving grouping in (a)+(b)."""
    while tokens and tokens[0] == "(" and tokens[-1] == ")":
        depth = 0
        for i, token in enumerate(tokens):
            depth += (token == "(") - (token == ")")
            if depth == 0:
                break
        if i != len(tokens) - 1 or depth:
            break
        tokens = tokens[1:-1]
    return "".join(tokens)


def _assignment(row, rhs):
    """Recover a unique single-line assignment, including nested selects."""
    source = row.get("source", "")
    if not source or len(source) > 4096:
        return None
    tokens = tokenize(source)[0]
    stack, pairs = [], {}
    for i, token in enumerate(tokens):
        if token == "[":
            stack.append(i)
        elif token == "]" and stack:
            pairs[stack.pop()] = i
    found = None
    for i, word in enumerate(tokens):
        if word != row["name"] or (i and tokens[i - 1] in (".", "::")):
            continue
        j = i + 1
        indices = []
        while j in pairs:
            indices.append((j + 1, pairs[j]))
            j = pairs[j] + 1
        if j == len(tokens) or tokens[j] not in ("=", "<="):
            continue
        end = j + 1 + len(rhs)
        if end >= len(tokens) or tokens[end] != ";" or tokens[j + 1 : end] != rhs:
            continue
        if found is not None or any(start == stop for start, stop in indices):
            return None
        # The scanner also tags delayed assignments and net initializers as
        # "assign". Require the literal, undelayed statement for an alias.
        direct = i >= 1 and tokens[i - 1] == "assign" and (i == 1 or tokens[i - 2] == ";")
        found = tuple(_outer(tokens[start:stop]) for start, stop in indices), tokens[j], direct
    return found


@dataclass(frozen=True)
class _Write:
    line: int
    name: str
    indices: tuple
    op: str
    rhs: str
    condition: str
    edge: str
    leading: tuple
    direct: bool

    @property
    def guard(self):
        return _guard(self.leading + ((self.condition,) if self.condition else ()))

    @property
    def lhs(self):
        return self.name + "".join(f"[{index}]" for index in self.indices)

    def describe(self):
        return f"L{self.line} {self.lhs} {self.op} {self.rhs}"


def _write(row):
    rhs = tokenize(row["detail"])[0]
    site = _assignment(row, rhs)
    if not site or not rhs:
        return None
    indices, op, direct = site
    controls = row.get("controls") or ()
    events = [v for k, v in controls if k == "event"]
    target = row["target"]
    if target == "always_ff" or (target == "always" and events):
        edge = _clock(events) or "unknown"
    elif target in ("always", "always_comb", "assign") and op == "=" and not events:
        edge = ""
    else:
        return None
    # The common guard may be nested under extra reset exclusions.
    leading, tests = [], []
    for kind, value in controls:
        if value.endswith("..."):
            return None
        if kind == "else" and not tests:
            leading.append(_outer(tokenize(value)[0]))
        elif kind in ("if", "else"):
            tests.append(_outer(tokenize(value)[0]))
        elif kind.startswith("case"):
            return None
    if len(leading) + len(tests) > 1 and _contradiction(leading + tests):
        return None
    return _Write(
        row["line"],
        row["name"],
        indices,
        op,
        _outer(rhs),
        _guard(tests),
        edge,
        tuple(leading),
        direct and target == "assign" and not controls and not indices,
    )


def _unique(table, key, write):
    # Ambiguous sites cannot be paired by file order. Never form a cross product.
    if table.setdefault(key, write) != write:
        table[key] = None


def _trace(comb, state, definitions, captures, updates):
    """One lookup, one saved reference and at most one intermediate alias."""
    lookup = definitions.get(comb.indices[-1])
    capture = captures.get((state.indices[-1], state.edge))
    if lookup:
        yield lookup, "lookup"
        for name in identifiers(lookup.rhs)[1:]:
            update = updates.get((name, state.edge))
            if update and f"[{update.lhs}]" in lookup.rhs:
                yield update, "advance"
                break
    if capture:
        yield capture, "capture"
        alias = definitions.get(capture.rhs)
        if alias and alias != lookup:
            yield alias, "input"


def _alias(comb, state, drivers):
    """A direct copy, in either direction, with no local writer of its source."""
    if state.edge == "unknown":
        return None
    a, b = comb.indices[-1], state.indices[-1]
    for lhs, rhs in ((a, b), (b, a)):
        driver = drivers.get(lhs)
        if driver and driver.rhs == rhs and IDENT.fullmatch(rhs) and rhs not in drivers:
            return driver
    return None


def _finding(base, comb, state, trace, focus, alias):
    lines = {base.line, comb.line, state.line}
    sites = {(w.line, w.name) for w in (base, comb, state)}
    item = {
        "kind": "mask_index_mismatch",
        "line": comb.line,
        "lines": sorted(lines),
        "condition": comb.guard,
        "comb_index": comb.indices[-1],
        "state_index": state.indices[-1],
        "relation": base.describe(),
        "comb_write": comb.describe(),
        "state_write": state.describe(),
        "check": (
            "Does the pre-edge override predict the actual update? A live index can advance "
            "before release. Do not assert equality with a saved index."
        ),
    }
    if state.leading != comb.leading:
        item["state_requires"] = _guard(state.leading[: len(state.leading) - len(comb.leading)])
    if alias:
        # Driver facts do not prove equal widths, signedness or values.
        # Keep the assignment mandatory, including for a reversed connection.
        lines.add(alias.line)
        sites.add((alias.line, alias.name))
        item.update(
            kind="mask_index_alias_check",
            lines=sorted(lines),
            trace=["alias " + alias.describe()],
            check=(
                "Direct assignment. Check widths, signedness, truncation and settled "
                "pre-edge values before inferring a mismatch."
            ),
        )
        if len(json.dumps(item)) > 1100:
            # The index names are already present twice. Keep the direction
            # and source line even when repeating long names would overflow.
            side = "comb_index" if alias.name == item["comb_index"] else "state_index"
            item["trace"] = [f"alias L{alias.line} drives {side}"]
    if len(json.dumps(item)) > 1100:
        return None
    for write, role in trace:
        hint = f"{role} {write.describe()}"
        if write.guard:
            hint += f" if {write.guard}"
        enriched = dict(
            item, lines=sorted(lines | {write.line}), trace=item.get("trace", []) + [hint]
        )
        if len(json.dumps(enriched)) > 1100:
            break
        lines.add(write.line)
        sites.add((write.line, write.name))
        item = enriched
    if not focus or focus.intersection(lines) or focus.intersection(sites):
        return item
    return None


def analyze(rows, focus=(), *, allow_alias=True, enrich=None):
    """Compare one module/file. Focus on line numbers or exact (line, driver) pairs."""
    focus = set(focus)
    bases, states, definitions, captures, updates = {}, {}, {}, {}, {}
    overrides, drivers = [], {}
    for row in rows:
        w = _write(row)
        # Count every site, even clipped, unsupported or partial writes. A
        # sampled subset of a large module cannot establish a unique driver.
        name = row["name"]
        if allow_alias:
            drivers[name] = w if w and w.direct and name not in drivers else None
        if not w:
            continue
        bit = _BIT.fullmatch(w.rhs)
        if not w.edge:
            if not w.indices and not w.guard and _INVERSE.fullmatch(w.rhs):
                _unique(bases, w.name, w)
            elif bit and w.indices and w.condition:
                overrides.append((w, bit[1]))
            if not bit:
                _unique(definitions, w.lhs, w)
        elif bit and w.indices and w.condition:
            _unique(states, (w.name, w.indices[:-1], w.condition, bit[1]), w)
        elif not bit and w.edge != "unknown":
            if w.rhs.startswith(w.lhs + "+"):
                _unique(updates, (w.name, w.edge), w)
            elif IDENT.match(w.rhs):
                _unique(captures, (w.lhs, w.edge), w)

    result, aliases = [], []
    for comb, value in overrides:
        base = bases.get(comb.name)
        if not base or base.line > comb.line:
            continue
        opposite = "1" if value == "0" else "0"
        state = states.get((base.rhs[1:], comb.indices[:-1], comb.condition, opposite))
        if not state or state.indices == comb.indices or state.name == comb.name:
            continue
        # Only the clocked write may have additional enclosing exclusions.
        if comb.leading and state.leading[-len(comb.leading) :] != comb.leading:
            continue
        alias = _alias(comb, state, drivers)
        trace = () if alias else _trace(comb, state, definitions, captures, updates)
        item = _finding(base, comb, state, trace, focus, alias)
        if item:
            if enrich and not alias and len(result) < 2:
                enrich(item, base, comb, state)
            (aliases if alias else result).append(item)
    # Callers return only the first one or two checks.
    return result + aliases
