"""Strict expression grammar for one simple |-> or |=> property, never executed."""

import re

_NAME = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]{0,63}")
_TOKEN = re.compile(
    r"\s+|[0-9]*'[sS]?[bBoOdDhH][0-9a-fA-F][0-9a-fA-F_]*|'0|[0-9][0-9_]*"
    r"|\$?[a-zA-Z_][a-zA-Z0-9_]*|\|->|\|=>|&&|\|\||===|!==|==|!=|<=|>=|\+\+|--|."
)
_LEVEL = {
    "||": 1, "&&": 2, "^": 3,
    "==": 4, "!=": 4, "===": 4, "!==": 4,
    "<": 5, ">": 5, "<=": 5, ">=": 5, "+": 6, "-": 6,
}
_FUNCTIONS = {"$signed", "$unsigned", "$stable", "$past"}
# A single diagnostic after an assertion cannot change its sampled expression.
# Refuse action blocks, user calls, side effects and trailing statements.
_DIAGNOSTIC = re.compile(
    r'\)\s*else\s+(?:\$(?:error|warning|info|display)\s*\(\s*|\$fatal\s*\(\s*[012]\s*,\s*)'
    r'"(?:[^"@\\\r\n]|\\[^@\r\n])*"([^;@"\\]*)\)\s*;\s*\Z'
)
# In a masked fence, a named reference can report sampled names. Arbitrary
# calls or statements after the property cannot be ignored as diagnostics.
_ID = _NAME.pattern
_PRINT_NAME = rf"{_ID}(?:\s*\[\s*(?:{_ID}|[0-9]{{1,9}})\s*\]){{0,2}}"
_PRINT_ARGS = rf'(?:\s*,\s*(?:{_PRINT_NAME}|\$past\s*\(\s*{_PRINT_NAME}\s*\))){{0,16}}'
NAMED_ASSERTION = re.compile(
    rf'assert\s+property\s*\(\s*({_ID})\s*\)\s*'
    rf'(?:;?|else\s+\$error\s*\(\s*""{_PRINT_ARGS}\s*\)\s*;)'
)


def expression(text):
    """Remove an optional literal report, never another clock or implication."""
    # parse() still requires the named binding to match the local property.
    if re.match(r"\s*(?:(?:[a-zA-Z_]\w*\s*:\s*)?assert\s+property\b"
                r"|property\s+[a-zA-Z_]\w*\s*;)", text):
        match = _DIAGNOSTIC.search(text)
        if match and len(text) <= 1024:
            # Validate a bounded list of side-effect-free arguments syntactically.
            # Never replay these operands or request them as sampled inputs.
            args = match[1].strip()
            if args:
                if not args.startswith(","):
                    return text
                try:
                    p = _Parser(args)
                    if {"$past", "$stable"}.intersection(p.tokens) and not (
                        re.match(r"\s*property\s+", text)
                        and re.match(r"\)\s*else\s+\$error\s*\(", match[0])
                        and re.fullmatch(_PRINT_ARGS, args)
                    ):
                        return text
                    for _ in range(16):
                        p.need(",")
                        p.expression()
                        if not p.peek():
                            break
                    else:
                        return text
                except ValueError:
                    return text
            return text[:match.start()] + ");" + "\n" * match[0].count("\n")
    return text


class _Parser:
    def __init__(self, text):
        if not isinstance(text, str) or not 1 <= len(text) <= 1024:
            raise ValueError
        text = expression(text)
        if not text.isascii():
            raise ValueError
        # An adjacent '?' can be a four-state digit in a based literal.
        if "?" in text and re.search(r"'[sS]?[bBoOdDhH][0-9a-fA-F_]+\?", text):
            raise ValueError
        self.tokens = [t for t in _TOKEN.findall(text) if not t.isspace()]
        if len(self.tokens) > 192:
            raise ValueError
        self.pos = 0
        self.choices = False

    def peek(self):
        return self.tokens[self.pos] if self.pos < len(self.tokens) else ""

    def pop(self):
        token = self.peek()
        if not token:
            raise ValueError
        self.pos += 1
        return token

    def accept(self, token):
        if self.peek() != token:
            return False
        self.pos += 1
        return True

    def need(self, token):
        if not self.accept(token):
            raise ValueError

    def assertion(self):
        if self.tokens[self.pos + 1:self.pos + 2] == [":"]:
            if not _NAME.fullmatch(self.pop()):
                raise ValueError
            self.need(":")
            self.need("assert")
        elif not self.accept("assert"):
            return False
        self.need("property")
        self.need("(")
        return True

    def group(self, depth):
        self.need("(")
        expr = self.expression(depth + 1)
        # Only a parenthesized, two-arm value in the consequent. Keep
        # diagnostics, trigger, reset and independent wire parsing strict.
        if self.choices and self.accept("?"):
            yes = self.expression(depth + 1)
            self.need(":")
            expr = ("?:", expr, yes, self.expression(depth + 1))
        self.need(")")
        return expr

    def atom(self, depth):
        if depth > 18:
            raise ValueError
        if self.peek() == "(":
            return self.group(depth)
        t = self.pop()
        if t in {"!", "-"}:
            return ("not" if t == "!" else "neg", self.atom(depth + 1))
        if t in _FUNCTIONS:
            return (t, self.group(depth))
        if t == "{":
            parts = [self.expression(depth + 1)]
            if self.peek() == "{" and parts[0][0] == "literal" and parts[0][1].isdigit():
                parts = [("repeat", int(parts[0][1]), self.expression(depth + 1))]
            else:
                while self.accept(","):
                    parts.append(self.expression(depth + 1))
            self.need("}")
            return ("concat", *parts)
        if t[0].isdigit() or t.startswith("'"):
            if t.isdigit() and self.accept("'"):
                return ("cast", int(t), self.group(depth))
            return ("literal", t)
        if not _NAME.fullmatch(t):
            raise ValueError
        node = ("name", t)
        # Two array indices and an optional final bit or packed slice.
        for _ in range(3):
            if not self.accept("["):
                break
            if node[0] == "slice":
                raise ValueError
            index = self.expression(depth + 1)
            if self.accept(":"):
                low = self.pop()
                if index[0] != "literal" or not index[1].isdigit() or not low.isdigit():
                    raise ValueError
                node = ("slice", node, int(index[1]), int(low))
            else:
                node = ("bit", node, index)
            self.need("]")
        return node

    def expression(self, depth=0, level=1):
        if depth > 18:
            raise ValueError
        left = self.atom(depth)
        while _LEVEL.get(self.peek(), 0) >= level:
            op = self.pop()
            left = (op, left, self.expression(depth + 1, _LEVEL[op] + 1))
        return left


def selection(node):
    """Return the root, ordered subscript trees and optional packed range."""
    part = None
    if node[0] == "slice":
        part = node[2:]
        node = node[1]
    indices = []
    while node[0] == "bit":
        indices.append(node[2])
        node = node[1]
    if node[0] != "name":
        raise ValueError
    return node[1], tuple(reversed(indices)), part


def accesses(disable, gate, op, result, *, select=None):
    """Dependencies on past, pre and next edges (0, 1, 2), subscripts first."""
    target = 1 if op == "|->" else 2
    seen = set()

    def walk(node, at):
        if not node or (node, at) in seen:
            return
        if at < 0:
            raise ValueError
        seen.add((node, at))
        if node[0] == "name":
            yield at, node[1], (), None
        elif node[0] in ("bit", "slice"):
            name, indices, part = selection(node)
            for expr in indices:
                yield from walk(expr, at)
            yield at, name, indices, part
        elif node[0] in ("$past", "$stable"):
            yield from walk(node[1], at - 1)
            if node[0] == "$stable":
                yield from walk(node[1], at)
        elif node[0] == "?:" and select is not None:
            # Size both arms during input completion. Only the active arm
            # can establish a change of array element on a concrete trace.
            yield from walk(node[1], at)
            arm = select(node, at)
            if arm is not None:
                yield from walk(arm, at)
        else:
            for child in node[1:]:
                if isinstance(child, tuple):
                    yield from walk(child, at)

    yield from walk(disable, 1)
    yield from walk(disable, target)
    yield from walk(gate, 1)
    yield from walk(result, target)


def parse(text):
    """Return (disable, trigger, implication, check) as immutable syntax trees."""
    p = _Parser(text)
    wrapped = p.assertion()
    declaration = not wrapped and p.accept("property")
    if declaration:
        name = p.pop()
        if not _NAME.fullmatch(name):
            raise ValueError
        p.need(";")
    if p.accept("@"):
        p.need("(")
        if p.pop() not in ("posedge", "negedge") or not _NAME.fullmatch(p.pop()):
            raise ValueError
        p.need(")")
    disable = None
    if p.accept("disable"):
        p.need("iff")
        disable = p.group(0)
    # Parentheses enclosing both sides belong to the property, not the gate.
    depth = 0
    for token in p.tokens[p.pos:]:
        if token in ("|->", "|=>"):
            break
        depth += (token == "(") - (token == ")")
    if not 0 <= depth <= 18:
        raise ValueError
    for _ in range(depth):
        p.need("(")
    trigger = p.expression()
    op = p.pop()
    if op not in ("|->", "|=>"):
        raise ValueError
    p.choices = True
    check = p.expression()
    for _ in range(depth):
        p.need(")")
    if wrapped:
        p.need(")")
    p.accept(";")
    if declaration:
        p.need("endproperty")
        if p.assertion():
            p.need(name)
            p.need(")")
            p.accept(";")
    if p.peek():
        raise ValueError
    return disable, trigger, op, check
