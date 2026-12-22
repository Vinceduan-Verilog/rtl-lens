"""One unambiguous layer of continuous net assignments in a proposed SVA fence."""

import re
from typing import NamedTuple

import assertion_context
import assertion_scope
import assertion_syntax


_ID = r"[A-Za-z_][A-Za-z_0-9]{0,63}"
_DECL = re.compile(
    rf"(wire|logic)\b\s*(?:(signed|unsigned)\b\s*)?(?:\[\s*([0-9]{{1,3}})\s*:\s*0\s*\]\s*)?"
    rf"({_ID})\s*(?:=\s*(.+))?", re.S,
)
_ASSIGN = re.compile(rf"assign\s+({_ID})\s*=\s*(.+)", re.S)
_LABEL = re.compile(rf"^\s*{_ID}\s*:\s*")
_UNSUPPORTED = "Verify the local wire's width, unique driver, scope and sampled inputs."
_DERIVED = "Omit the derived wire from healthy. Supply its independent inputs instead."


class Binding(NamedTuple):
    original: str
    expression: str
    names: tuple
    reason: str


def _drivers(code, text):
    """Accept complete, unconditional statements only. No instances or local scopes."""
    shapes, drivers = {}, {}
    rest = code.strip()
    for _ in range(8):
        if not re.match(r"(?:wire|logic|assign)\b", rest):
            break
        statement, sep, rest = rest.partition(";")
        if not sep:
            raise ValueError
        rest = rest.lstrip()
        decl = _DECL.fullmatch(statement.strip())
        if decl:
            kind, sign, high, name, expr = decl.groups()
            # A variable declaration initializer runs once. Only a separate
            # continuous assignment can stand in for its value on each edge.
            if kind == "logic" and expr is not None or kind == "wire" and high is None:
                raise ValueError
            width = int(high or "0") + 1
            if name in shapes or width > 256:
                raise ValueError
            shapes[name] = (width, sign == "signed")
            if expr is None:
                continue
        else:
            assign = _ASSIGN.fullmatch(statement.strip())
            if not assign:
                raise ValueError
            name, expr = assign.groups()
        if name not in shapes or name in drivers:
            raise ValueError
        # Even an unrelated initializer might hide a second driver after a comma.
        parser = assertion_syntax._Parser(expr)
        node = parser.expression()
        if parser.peek() or {"$past", "$stable"}.intersection(parser.tokens):
            raise ValueError
        drivers[name] = expr.replace("\n", " "), set(assertion_scope._names(node))
    if not shapes:
        raise ValueError
    before, found, after = rest.partition(text)
    if not found:
        raise ValueError
    if (not before.strip() or _LABEL.fullmatch(before)) and after.strip() in ("", ";"):
        return shapes, drivers
    named = re.match(rf"property\s+({_ID})\s*;", text)
    if named and not before.strip():
        ref = assertion_syntax.NAMED_ASSERTION.fullmatch(_LABEL.sub("", after.strip(), count=1))
        if ref and ref[1] == named[1]:
            return shapes, drivers
    # Sibling candidates may share these drivers only if the remainder
    # contains bare, independently parseable assertions and no other code.
    siblings = rest.rstrip(";").split(";")
    if len(siblings) > 8:
        raise ValueError
    for sibling in siblings:
        assertion_syntax.parse(sibling.strip() + ";")
    return shapes, drivers


def resolve(code, text):
    """Keep the original property for location, clock and explicit binding checks."""
    try:
        if len(code) > 4096 or not text:
            raise ValueError
        shapes, drivers = _drivers(code, text)
        disable, trigger, op, check = assertion_syntax.parse(text)
        if any(shapes.keys() & set(assertion_scope._names(x)) for x in (disable, trigger)):
            raise ValueError
        names = tuple(sorted(shapes.keys() & set(assertion_scope._names(check))))
        if not names:
            return Binding(text, text, (), "")
        left, _, right = assertion_syntax.expression(text).partition(op)
        replacements = {}
        for name in names:
            if name not in drivers or re.search(rf"\b{name}\b", left):
                raise ValueError
            expr, inputs = drivers[name]
            if shapes.keys() & inputs:
                raise ValueError
            width, signed = shapes[name]
            # Size in the RHS's own signedness first. The destination's sign
            # only applies to the resulting vector when the property reads it.
            func = "$signed" if signed else "$unsigned"
            replacements[name] = f"{func}({width}'({expr}))"
        if sum(t in replacements for t in assertion_syntax._TOKEN.findall(right)) > 8:
            raise ValueError
        bound = left + op + assertion_syntax._TOKEN.sub(
            lambda m: replacements.get(m[0], m[0]), right
        )
        assertion_syntax.parse(bound)  # Reapply token, length and nesting limits.
        return Binding(text, bound, names, "")
    except ValueError:
        return Binding(text, "", (), _UNSUPPORTED)


def inspect(binding, args, samples, prepared):
    """A caller-supplied derived observation cannot certify its own definition."""
    source, (facts, arrays) = prepared
    identifiers = getattr(facts, "identifiers", None)
    conflict = (binding.names and args.get("module") and (not source.get("text") or identifiers is None)
                or any(name in (identifiers or facts) or name in arrays for name in binding.names))
    healthy = args.get("healthy") or {}
    frames = healthy.values() if isinstance(healthy.get("pre"), dict) else [healthy]
    supplied = any(key.split("[")[0] in binding.names for row in frames for key in row)
    reason = binding.reason or (_UNSUPPORTED if conflict else _DERIVED if supplied else "")
    if reason:
        args = {k: v for k, v in args.items() if k not in ("healthy", "assume_enabled")}
    report = assertion_context.inspect(None, args, "" if conflict else binding.expression,
                                       samples=samples, prepared=prepared)
    if reason:
        report["semantics"].update(status="unknown", healthy="unknown", reason=reason)
        report["inputs"]["warnings"].append(reason)
    return report
