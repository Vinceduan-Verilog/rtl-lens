"""Textual header declarations with physical line ranges, without preprocessing."""

from rtl_scan import _ID, _OPEN, _Scan
from uvm_scan import _text

_PARAMS = {"parameter", "localparam"}
_METHODS = {"function", "task"}
_UNITS = {"module", "macromodule", "interface", "program", "primitive"}
_SKIP = {
    "covergroup": "endgroup",
    "checker": "endchecker",
    "sequence": "endsequence",
    "property": "endproperty",
    "specify": "endspecify",
    "generate": "endgenerate",
    "clocking": "endclocking",
}
_HINTS = _PARAMS | _METHODS | {"typedef", "enum", "class"}
_END_SCOPE = {"endpackage", "endclass"}


def _locations(scan, lines):
    """Undo directive cuts once, even for many adjacent conditional branches."""
    if not scan.cuts:
        return lines
    result = []
    start = shift = 0
    for cut, offset in zip(scan.cuts, scan.offsets[1:]):
        result.extend(lines[start + shift : cut + shift])
        start, shift = cut, offset
    result.extend(lines[start + shift :])
    return result


def _after_dimensions(scan, i, end):
    while i < end and scan.t[i] == "[" and i in scan.pair:
        i = scan.pair[i] + 1
    return i


def _parameters(scan, start, end):
    for fact in scan.parameters(start, end):
        name, last = fact[-2:]
        i = _after_dimensions(scan, name + 1, last + 1)
        # A macro can supply the name. Do not index a preceding type in its place.
        if i > last or scan.t[i] == "=":
            yield fact


def _members(scan, start, end, owner):
    t = scan.t
    for left, right in scan.pieces(start, end):
        if left == right or not _ID(t[left]):
            continue
        # Keep only the declared base name. Never expand ranges or implicit ordinals.
        i = _after_dimensions(scan, left + 1, right)
        if i < right and t[i] != "=":
            continue
        value = scan.expr(i + 1, right) if i < right else ""
        yield "enum_member", scan.scope, t[left], owner, value, left, right - 1


def _type(scan, start, end):
    """End is the semicolon. Skip packed fields and trailing unpacked dimensions."""
    t = scan.t
    is_alias = t[start] == "typedef"
    base = start + int(is_alias)
    if base >= end:
        return
    name = body = None
    for j in scan.top(base, end):
        if t[j] == "{":
            body = j
            if not is_alias:
                break
        elif _ID(t[j]):
            name = j
    owner = ""
    if is_alias:
        if name is None or (body is not None and name < body):
            return
        if _after_dimensions(scan, name + 1, end) != end:
            return
        owner = t[name]
        target = t[base] if base < name and _ID(t[base]) else ""
        if target and base + 1 < name and t[base + 1] in ("::", "#"):
            target = _text(t, base, name)
        yield "typedef", scan.scope, owner, target, scan.expr(base, end), start, end
    if t[base] == "enum" and body in scan.pair:
        yield from _members(scan, body + 1, scan.pair[body], owner)


def _method(scan, start, end):
    """Match the existing method target and preview. Qualified names belong to uvm_scan."""
    t = scan.t
    i = next((j for j in scan.top(start + 1, end) if t[j] == "(" and t[j - 1] != "#"), end)
    k = i - 1
    if k > start and _ID(t[k]) and t[k - 1] != "::":
        yield "method", scan.scope, t[k], t[start], _text(t, start + 1, k), start, k


def _facts(scan):
    t, pair = scan.t, scan.pair
    n = len(t)
    i = 0
    classes = []
    package = ""
    prototype = False
    block_depth = 0
    while i < n:
        w = t[i]
        prev = t[i - 1] if i else ""
        nxt = t[i + 1] if i + 1 < n else ""
        if i in pair:
            i = pair[i] + 1
            continue
        if w == "begin" or (w == "fork" and prev not in ("disable", "wait")):
            block_depth += 1
        elif w in ("end", "join", "join_any", "join_none") and block_depth:
            block_depth -= 1
        if block_depth:
            i += 1
            continue
        if w in _END_SCOPE:
            if w == "endpackage":
                classes.clear()
                package = ""
            elif classes:
                classes.pop()
            prototype = False
            i += 3 if nxt == ":" else 1
            continue
        if w in ("extern", "pure", "import", "export"):
            prototype = True
        if w == ";":
            prototype = False

        # Unit ports and parameters belong to rtl_scan. A virtual interface
        # variable or an interface class does not open an interface body.
        skip = ""
        if w in _UNITS and prev not in ("extern", "virtual") and nxt != "class":
            skip = "endmodule" if w == "macromodule" else "end" + w
        elif w in _SKIP and prev not in ("assert", "assume", "cover", "restrict", "expect"):
            skip = _SKIP[w]
        if skip:
            i = next((j + 1 for j in range(i + 1, n) if t[j] == skip), n)
            prototype = False
            continue

        if w not in _HINTS and w != "package":
            i += 1
            continue
        for end in scan.top(i + 1, n):
            if t[end] == ";":
                break
            if t[end] in _OPEN and end not in pair:
                # An unfinished group may contain semicolons of its own.
                return
        else:
            break
        scan.scope = classes[-1] if classes else package
        if w in ("package", "class"):
            k = i + 1 + int(nxt in ("automatic", "static"))
            if k < end and _ID(t[k]):
                if w == "package":
                    package = t[k]
                else:
                    classes.append(t[k])
                    scan.scope = t[k]
                    if k + 2 < end and t[k + 1] == "#" and t[k + 2] == "(" and k + 2 in pair:
                        yield from _parameters(scan, k + 3, pair[k + 2])
        elif w in _METHODS:
            if not classes:
                yield from _method(scan, i, end)
            if not prototype:
                # Do not expose local declarations, including class method locals.
                terminator = "end" + w
                end = next((j for j in range(end + 1, n) if t[j] == terminator), n)
        elif w in _PARAMS:
            yield from _parameters(scan, i, end)
        else:
            yield from _type(scan, i, end)
        prototype = False
        i = end + 1


def declarations(tokens, lines, types_only=False):
    """Yield kind, scope, name, target, detail and two inclusive physical line numbers."""
    if _HINTS.isdisjoint(tokens):
        return
    scan = _Scan(tokens, lines)
    physical = _locations(scan, lines)
    for kind, scope, name, target, detail, start, end in _facts(scan):
        if types_only and target == "virtual":
            # Virtual interface handles are not typedef-to-type links.
            continue
        if physical[start] > 0 and (not types_only or kind in ("typedef", "enum_member")):
            yield kind, scope, name, target, detail, physical[start], physical[end]


# Restrict unqualified references to declaration shapes, casts and explicit
# type positions. A textual match is never evidence of visibility at runtime.
_BUILTIN = set(
    "bit logic reg wire byte int integer shortint longint real shortreal string time realtime "
    "event chandle void struct union enum signed unsigned virtual class interface type "
    "automatic static const local protected rand randc parameter localparam function task "
    "module package import export return assign input output inout ref var typedef end "
    "begin endclass else always always_comb default genvar generate constraint endfunction "
    "endtask endpackage endmodule extends pure extern new initial disable wait endcase".split()
)
_BEFORE = set(
    "; { ( , input output inout ref const local protected rand randc var function automatic "
    "static parameter localparam typedef virtual".split()
)


def references(tokens, lines, header):
    """Keep the explicit qualifier separate from a lexical declaration scope."""
    if (
        not header
        and "::" not in tokens
        and "typedef" not in tokens
        and not any(word.endswith("_t") for word in tokens)
    ):
        return
    scan = _Scan(tokens, lines)
    t = scan.t
    physical = _locations(scan, lines)
    for i, word in enumerate(t):
        if not word or physical[i] < 1 or word in _BUILTIN or not _ID(word):
            continue
        prev = t[i - 1] if i else ""
        if prev in ("::", "."):
            continue
        j = i
        qualifier = ""
        if j + 2 < len(t) and t[j + 1] == "::" and _ID(t[j + 2]):
            qualifier = word
            j += 2
        elif not (header or prev in ("typedef", "extends") or word.endswith("_t")):
            continue
        k = j + 1
        if k + 1 < len(t) and t[k] == "#" and t[k + 1] == "(" and k + 1 in scan.pair:
            k = scan.pair[k + 1] + 1
        k = _after_dimensions(scan, k, len(t))
        if k >= len(t):
            continue
        if prev == "extends":
            role = "extends"
        elif t[k] == "'" and k + 1 < len(t) and t[k + 1] in ("(", "{"):
            role = "cast"
        elif (
            (prev in _BEFORE or not prev or qualifier or word.endswith("_t"))
            and _ID(t[k])
            and k + 1 < len(t)
            and t[k + 1] in (";", ",", "[", "=", ")", "(")
        ):
            if t[k + 1] == "(" and prev not in ("function", "automatic", "static"):
                continue
            role = t[k]
        else:
            continue
        if max(len(t[j]), len(qualifier)) <= 256:
            yield "type_ref", "", t[j], qualifier, role, physical[i], physical[j]
