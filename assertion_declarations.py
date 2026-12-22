"""Conservative module-scope types for sampled assertion inputs. No elaboration."""

import re

from assertion_semantics import _literal
from lex_sv import tokenize

MAX_SOURCE = 256 * 1024
_NAME = re.compile("[A-Za-z_][A-Za-z0-9_]{0,63}")
_PORT = {"input", "output", "inout"}
_NET = {"reg", "wire", "logic", "bit", "var"}
_SCOPE = {
    "function": "endfunction", "task": "endtask", "class": "endclass",
    "begin": "end", "generate": "endgenerate", "property": "endproperty",
    "sequence": "endsequence", "clocking": "endclocking", "covergroup": "endgroup",
    "case": "endcase", "casez": "endcase", "casex": "endcase",
}


class ModuleFacts(dict):
    """Marks a unique module even if all of its declarations are unsupported."""

    def __init__(self, valid=(), tokens=()):
        super().__init__(valid)
        # A local proposal must not shadow even an unsupported RTL object.
        self.identifiers = {t for t in tokens if _NAME.fullmatch(t)}


class ArrayBounds(dict):
    """Outer bounds by name and optional second dimensions. No enumeration."""

    def __init__(self):
        super().__init__()
        self.inner = {}


def _module(source, name):
    if not isinstance(source, str) or len(source) > MAX_SOURCE:
        return []
    tokens = tokenize(source)[0]
    starts = [i for i, t in enumerate(tokens) if t == "module"]
    ends = [i for i, t in enumerate(tokens) if t == "endmodule"]
    if len(starts) != len(ends) or any(
        not a + 1 < b < c for a, b, c in zip(starts, ends, starts[1:] + [len(tokens)])
    ):
        return []
    hits = [(a, b) for a, b in zip(starts, ends) if not name or tokens[a + 1] == name]
    if len(hits) != 1:
        return []
    a, b = hits[0]
    return tokens[a + 2:b]


def _statements(tokens):
    """Stop at preprocessing. Skip procedural, function and generated scopes."""
    stack, row = [], []
    for token in tokens:
        if token.startswith("`"):
            break
        if token in _SCOPE:
            stack.append(_SCOPE[token])
            row.clear()
        elif stack:
            if token == stack[-1]:
                stack.pop()
        elif token == ";":
            yield row
            row = []
        else:
            row.append(token)


def _split(tokens):
    start = depth = 0
    for i, t in enumerate(tokens):
        depth += (t in ("(", "[", "{")) - (t in (")", "]", "}"))
        if t == "," and not depth:
            yield tokens[start:i]
            start = i + 1
    yield tokens[start:]


def _range(ts):
    if (len(ts) >= 5 and ts[0] == "[" and ts[2] == ":" and ts[4] == "]"
            and all(t.isdigit() and len(t) <= 9 for t in (ts[1], ts[3]))):
        return int(ts[1]), int(ts[3])


def _unpacked(ts):
    """Literal [left:right] or fixed-size [size] after the declarator."""
    pair = _range(ts)
    if pair:
        return (min(pair), max(pair), False), ts[5:]
    if (len(ts) >= 3 and ts[0] == "[" and ts[2] == "]" and ts[1].isdigit()
            and len(ts[1]) <= 9 and int(ts[1]) > 0):
        return (0, int(ts[1]) - 1, False), ts[3:]
    return None, []


def _unsupported_name(tokens):
    """Keep a conflicting declarator even if its width could not be parsed."""
    depth, name = 0, None
    for t in tokens:
        if not depth:
            if t == "=":
                break
            if _NAME.fullmatch(t):
                name = t
        depth += (t in ("(", "[", "{")) - (t in (")", "]", "}"))
    return name


def _type(ts, types):
    """Return (element width, signed, packed outer bound), declaration tail."""
    if ts and ts[0] in types:
        shape = types[ts[0]]
        return shape, ts[1:] if shape else []
    idx = 0
    while idx < len(ts) and ts[idx] in _NET:
        idx += 1
    integer = idx < len(ts) and ts[idx] in ("int", "integer")
    idx += int(integer)
    signed = integer
    if idx < len(ts) and ts[idx] in ("signed", "unsigned"):
        signed = ts[idx] == "signed"
        idx += 1
    width, outer = 32 if integer else 1, None
    if idx < len(ts) and ts[idx] == "[":
        pair = _range(ts[idx:idx + 5])
        if not pair or pair[1]:
            return None, []
        idx += 5
        width = pair[0] + 1
        if idx < len(ts) and ts[idx] == "[":
            outer = pair[0]
            pair = _range(ts[idx:idx + 5])
            if not pair or pair[1]:
                return None, []
            width, idx = pair[0] + 1, idx + 5
            signed = False  # A packed part select is unsigned.
    if width > 256:
        return None, []
    return (width, signed, outer) if idx else None, ts[idx:]


def _constant(ts, shape):
    if len(ts) != 1 or len(ts[0]) > 258:
        raise ValueError
    w = _literal(ts[0], None)
    if not shape:
        return w.width, w.signed, w.bits
    width, signed, outer = shape
    if outer is not None or w.bits.bit_length() > width or (
        w.signed and w.width < width and w.number(True) < 0
    ):
        raise ValueError
    return width, signed, w.bits


def _enum(ts, types):
    shape, rest = _type(ts, types)
    if len(rest) < 4 or rest[0] != "{" or rest[-2] != "}" or not _NAME.fullmatch(rest[-1]):
        raise ValueError
    shape = shape or (32, True, None)
    members, seen, value = {}, set(), 0
    for part in _split(rest[1:-2]):
        if not part or not _NAME.fullmatch(part[0]) or part[0] in members:
            raise ValueError
        if part[1:2] == ["="]:
            value = _constant(part[2:], shape)[2]
        elif len(part) != 1:
            raise ValueError
        if value in seen or value.bit_length() > shape[0]:
            raise ValueError
        members[part[0]] = (*shape[:2], value)
        seen.add(value)
        value += 1
    return rest[-1], shape, members


def scan(source, module=""):
    """Literal zero-based packed widths and up to two static array dimensions."""
    tokens = _module(source, module)
    if not tokens:
        return {}, {}
    rows = _statements(tokens)
    ports = next(rows, [])
    if ports[:2] == ["#", "("]:
        depth = 0
        for i, t in enumerate(ports[1:], 1):
            depth += (t == "(") - (t == ")")
            if not depth:
                ports = ports[i + 1:]
                break
    found, arrays, types = {}, ArrayBounds(), {}

    def put(name, fact, bounds=None, inner=None):
        if name in found:
            found[name] = None
            arrays.pop(name, None)
            arrays.inner.pop(name, None)
        else:
            found[name] = fact
            if bounds:
                arrays[name] = bounds
            if inner:
                arrays.inner[name] = inner

    def declare(row):
        if not row:
            return
        constant = row[0] == "localparam"
        if constant:
            row = row[1:]
            if row and row[0] in ("signed", "unsigned") and row[1:2] != ["["]:
                # A signing qualifier alone retains the RHS width. It does
                # not declare a scalar, unlike "logic signed" or "[0:0]".
                return
        shape, unsupported = None, False
        for part in _split(row):
            if not part:
                continue
            original = part
            if part[0] in _PORT:
                shape, part = _type(part[1:], types)
                # Bare ANSI names are scalar. An unresolved custom type or
                # dimension poisons inherited names up to the next direction.
                unsupported = not part or (len(part) > 1 and part[1] not in ("[", "="))
                if not shape and not unsupported:
                    shape = (1, False, None)
            elif not unsupported and not shape:
                shape, part = _type(part, types)
            if unsupported or not part or not _NAME.fullmatch(part[0]):
                name = _unsupported_name(original)
                if name:
                    put(name, None)
                unsupported = True
                continue
            name, tail = part[0], part[1:]
            if constant and tail[:1] == ["="]:
                try:
                    put(name, _constant(tail[1:], shape))
                except ValueError:
                    put(name, None)
            elif shape and not constant:
                width, sign, outer = shape
                bounds = None if outer is None else (0, outer, True)
                inner = None
                if tail[:1] == ["["]:
                    # Unpacked indices precede any packed element index.
                    inner = bounds
                    bounds, tail = _unpacked(tail)
                    if not bounds:
                        put(name, None)
                        unsupported = True
                        continue
                    if tail[:1] == ["["]:
                        if inner:
                            put(name, None)
                            unsupported = True
                            continue
                        inner, tail = _unpacked(tail)
                        if not inner:
                            put(name, None)
                            unsupported = True
                            continue
                if not tail or tail[0] == "=":
                    put(name, (width, sign, None), bounds, inner)
                else:
                    put(name, None)
                    unsupported = True

    if ports[:1] == ["("] and ports[-1:] == [")"]:
        declare(ports[1:-1])
    for row in rows:
        if not row:
            continue
        if row[:2] == ["typedef", "enum"] or row[0] == "enum":
            typedef = row[0] == "typedef"
            try:
                name, shape, members = _enum(row[2:] if typedef else row[1:], types)
            except ValueError:
                continue
            for label, value in members.items():
                put(label, value)
            if typedef:
                types[name] = shape if name not in types else None
            else:
                put(name, (*shape[:2], None))
        elif (row[0] in _PORT or row[0] in _NET or row[0] in types
              or row[0] in {"localparam", "int", "integer"}):
            declare(row)
    return ModuleFacts(((k, v) for k, v in found.items() if v), tokens), arrays
