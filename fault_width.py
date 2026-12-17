"""Conservative source checks for unsigned status literals in schema 7."""

import re

from lex_sv import IDENT, tokenize

_VAR = {"logic", "reg", "bit"}
_BOUND = re.compile(r"[0-9]{1,9}")
_OPS = {"=", "<=", "+=", "-=", "*=", "/=", "|=", "&=", "^=", "%="}


def _tokens(source, multiline=False):
    if not source or len(source) > (8192 if multiline else 4096):
        return []
    source = source.rstrip("\r\n")
    if not multiline and ("\n" in source or "\r" in source):
        return []
    tokens = tokenize(source)[0]
    # Reject a possible block comment tail or a preprocessor boundary.
    for i, token in enumerate(tokens):
        if token.startswith("`") or token == '"' or (token == "/" and i and tokens[i - 1] == "*"):
            return []
    return tokens


def _header(tokens, start, port):
    """Accept one explicit unsigned scalar type and at most one packed range."""
    i = start + 1
    if port and tokens[i : i + 1] == ["wire"]:
        i += 1
        if tokens[i : i + 1] in (["logic"], ["bit"]):
            i += 1
    elif i < len(tokens) and tokens[i] in _VAR:
        i += 1
    else:
        return None
    if tokens[i : i + 1] == ["unsigned"]:
        i += 1
    width = 1
    if tokens[i : i + 1] == ["["]:
        if i + 4 >= len(tokens) or tokens[i + 2] != ":" or tokens[i + 4] != "]":
            return None
        left, right = tokens[i + 1], tokens[i + 3]
        if not (_BOUND.fullmatch(left) and _BOUND.fullmatch(right)):
            return None
        width = abs(int(left) - int(right)) + 1
        i += 5
    return i, width


def _width(signal, tokens, keyword):
    """Inherit a type only across plain comma-separated declarators."""
    if not IDENT.fullmatch(signal):
        return None
    port = keyword == "output"
    widths = []
    for start, word in enumerate(tokens):
        if port and word in (";", "task", "function", "modport", "clocking", "typedef"):
            break
        if word != keyword:
            continue
        if port and start and tokens[start - 1] not in (",", "("):
            continue
        header = _header(tokens, start, port)
        if not header:
            continue
        i, width = header
        while i < len(tokens) and IDENT.fullmatch(tokens[i]):
            name = tokens[i]
            i += 1
            if not port:
                # Do not follow a comma inside a call, concatenation or cast.
                if i + 1 >= len(tokens) or tokens[i] != "=":
                    break
                i += 2
            sep = tokens[i] if i < len(tokens) else ""
            if sep not in ("", ",", ")" if port else ";"):
                break
            if name == signal:
                widths.append(width)
            if sep != ",":
                break
            i += 1
    return widths[0] if len(widths) == 1 else None


def port_width(signal, source, line):
    """Use the complete physical line of an indexed ANSI output declaration."""
    if not isinstance(line, int) or line < 1:
        return None
    return _width(signal, _tokens(source), "output")


def local_width(signal, source):
    """Read a typed localparam list up to and including the indexed line."""
    return _width(signal, _tokens(source, multiline=True), "localparam")


def whole_write(signal, row, source):
    """Require a unique, terminated, plain-name write with this exact RHS."""
    rhs = row.get("detail")
    if (
        not IDENT.fullmatch(signal)
        or row.get("name", signal) != signal
        or not row.get("line")
        or row.get("end") != row["line"]
        or not rhs
        or len(rhs) > 280
        or rhs.endswith("...")
    ):
        return False
    tokens = _tokens(source)
    expected = _tokens(rhs)
    if not expected or expected[0] in ("@", "#"):
        return False

    start = 0
    found = False
    for i, token in enumerate(tokens):
        if token == ";":
            start = i + 1
        if token not in _OPS or i == start:
            continue
        stop = i + 1 + len(expected)
        if tokens[i + 1 : stop] != expected:
            continue
        if stop < len(tokens) and tokens[stop] not in (";", ","):
            continue
        # Another same-line write (even an indexed or concatenated one)
        # with this RHS may have produced the indexed fact.
        if signal not in tokens[start:i]:
            continue
        if found or stop == len(tokens) or tokens[stop] != ";":
            return False
        if token not in ("=", "<=") or tokens[i - 1] != signal:
            return False
        if i - 1 != start and tokens[i - 2] not in (
            "assign",
            "begin",
            "else",
            "always_comb",
            "initial",
            ")",
            ":",
        ):
            return False
        if i - 1 != start and tokens[i - 2] == ":" and "?" in tokens[start:i]:
            return False
        found = True
    return found
