"""Line-preserving lexical tokens. No preprocessing and no code execution."""

import re

# Expressions in facts can contain spaces inserted by token rendering.
# Consume entire literals before matching names, including unsized and signed
# constants. Simple net names dominate generated port connections.
IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")
# A spaced base such as 8'h 0a may be rendered as "8 ' h 0 a". Do not
# absorb a separated '?' after the digits: it can start a conditional.
_expr_word = re.compile(
    r'"(?:[^"\\]|\\.)*(?:"|\Z)'
    r"|\\[a-zA-Z0-9_$.[\]]+"
    r"|(?P<literal>'\s*[sS]?[bBoOhHdD]\s*[a-fA-F0-9xXzZ_?]+"
    r"(?:\s+[a-fA-F0-9xXzZ_]+(?![\w$]))*|'[01xXzZ])"
    r"|(?<![\w$])[0-9][0-9_]*(?:\s*\.\s*[0-9][0-9_]*)?\s*"
    r"(?:[eE]\s*[+-]?\s*[0-9][0-9_]*|[fpnum]?s)\b"
    # Members, scoped names and cast types are not local base signals.
    r"|(?:\.|::)\s*[a-zA-Z_][a-zA-Z0-9_$]*"
    r"|(?<![a-zA-Z0-9_$'\x60])(?P<name>[a-zA-Z_][a-zA-Z0-9_$]*)"
    r"(?![a-zA-Z0-9_$]|\s*::|\s*'\s*[(\{])",
    re.DOTALL,
)
_UNKNOWN = re.compile(r"[xXzZ?]")


def identifiers(expr):
    """Return only ordinary identifiers from a rendered SV expression."""
    if IDENT.fullmatch(expr):
        return [expr]
    if expr.endswith("..."):
        # The clipped suffix may bisect an identifier. Never turn that
        # prefix into evidence for another real net with the shorter name.
        expr = expr[:-3].rstrip("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_$")
    return [m["name"] for m in _expr_word.finditer(expr) if m["name"] is not None]


def has_xz_literal(expr):
    """Check numeric digits only. A question mark in a based value denotes Z."""
    return "'" in expr and any(
        m["literal"] and _UNKNOWN.search(m["literal"]) for m in _expr_word.finditer(expr)
    )


_token = re.compile(
    r'\s+|//[^\n]*|/\*.*?(?:\*/|\Z)|"(?:[^"\\]|\\.)*"'
    r"|\\[^\s]+|[\x60$A-Za-z_][A-Za-z0-9_$]*"
    r"|(?:[0-9][0-9_]*'[sS]?[bBoOhHdD][a-fA-F0-9xXzZ_?]+|'[01xXzZ]|'[sS]?[bBoOhHdD][a-fA-F0-9xXzZ_?]+|[0-9][0-9_]*)"
    r"|<<<|>>>|===|!==|::|<=|>=|==|!=|\+\+|--|&&|\|\||<<|>>|->|\+=|-=|\*=|/=|%=|\^=|&=|\|=|\+:|-:|.",
    re.DOTALL,
)


def tokenize(text):
    tokens, lines = [], []
    line = 1
    for m in _token.finditer(text):
        v = m.group()
        if not v[0].isspace() and not (v[0] == "/" and len(v) > 1 and v[1] in "*/"):
            tokens.append(v)
            lines.append(line)
        if "\n" in v:
            line += v.count("\n")
    return tokens, lines
