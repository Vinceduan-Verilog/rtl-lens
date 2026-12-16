"""One local width check from visible SV rows. No type or control-flow inference."""

import json
import re
from collections import Counter, namedtuple
from heapq import nsmallest

from lex_sv import IDENT, identifiers, tokenize

_Assignment = namedtuple("_Assignment", "line name op rhs lines region form")
_TYPES = ("wire", "logic", "reg", "bit", "signed", "unsigned", "input", "output", "inout", "ref")
_PAIRS = {"(": ")", "{": "}", "[": "]"}
_UNITS = {"module", "interface", "package", "program", "primitive", "checker"}
_LOCAL = {"function", "task", "class"}
_ENDS = {"end" + name for name in _UNITS | _LOCAL}
_BLOCKS = {"begin", "generate", "case", "casex", "casez", "fork", "\x60ifdef", "\x60ifndef"}
_CLOSE = {"end", "endgenerate", "endcase", "join", "join_none", "join_any", "\x60endif"}
_CONTROL = {"if", "else", "always", "always_comb", "always_ff", "always_latch", "initial"}
_WRITES = {"=", "<=", "+=", "-=", "*=", "/=", "%=", "|=", "^=", "&=", "++", "--"}


def _statements(rows):
    # Only visible delimiters establish scope. A gap can preserve scope but
    # never continues a lexical token or an unfinished statement.
    scope, parents, blocked = 0, [], 0
    for first in sorted(n for n in rows if n - 1 not in rows):
        run = []
        while first + len(run) in rows:
            run.append(rows[first + len(run)])
        tokens, lines = tokenize("\n".join(run))
        region = (first, 0)
        # A window may start inside a block comment or end inside a string.
        start = 0
        for i, token in enumerate(tokens):
            if token == '"':
                break
            if token == "/" and i and tokens[i - 1] == "*":
                start = i + 1
        for i in range(start, len(tokens)):
            t = tokens[i]
            if t == '"':
                break
            if t in _LOCAL or t in _UNITS or t == "macromodule" or t in _ENDS:
                region = (first, i + 1)
                if t in _LOCAL:
                    parents.append(("end" + t, scope))
                    scope = (first, i)
                elif parents and t == parents[-1][0]:
                    _, scope = parents.pop()
                else:
                    # A unit boundary or unmatched end invalidates prior names.
                    parents.clear()
                    scope = (first, i)
                    blocked = 0
                start = i + 1
            elif t in _BLOCKS or t in _CLOSE or t in _CONTROL or t.startswith("\x60"):
                # Never join separate statements across visible control flow.
                region = (first, i + 1)
                if t in _BLOCKS:
                    blocked += 1
                elif t in _CLOSE:
                    blocked = max(0, blocked - 1)
            elif t == ";":
                if start < i:
                    visible = None if blocked or parents else region
                    yield scope, visible, tokens[start:i], [first + n - 1 for n in lines[start:i]]
                start = i + 1
        if start < len(tokens):
            # An incomplete last statement can still expose a second writer.
            yield scope, None, tokens[start:], []


def _range(tokens):
    """Keep symbolic bounds verbatim. Only count bits for small decimal literals."""
    separators = [i for i, t in enumerate(tokens) if t in (":", "+:", "-:")]
    if len(separators) != 1 or not 0 < separators[0] < len(tokens) - 1:
        return None
    i = separators[0]
    left, right = _expression(tokens[:i]), _expression(tokens[i + 1 :])
    if not left or not right:
        return None
    text = "[" + left + tokens[i] + right + "]"
    if len(text) > 80 or not re.fullmatch(r"\[[\w$'()+*/: -]+\]", text, re.ASCII):
        return None
    bits = None
    if re.fullmatch(r"-?[0-9]{1,9}", right):
        if tokens[i] != ":":
            bits = int(right)
            if bits <= 0:
                return None
        elif re.fullmatch(r"-?[0-9]{1,9}", left):
            bits = abs(int(left) - int(right)) + 1
    return text, bits


def _declare(declarations, tokens, lines, i):
    end = next((j for j in range(i + 1, len(tokens)) if tokens[j] == "]"), None)
    if end is None:
        return
    bounds = _range(tokens[i + 1 : end])
    if not bounds:
        return
    # Only adjacent plain names inherit this range. A port direction, new
    # type, initializer or unpacked dimension ends the simple list.
    pos = end + 1
    while pos < len(tokens):
        name = tokens[pos]
        after = tokens[pos + 1] if pos + 1 < len(tokens) else None
        if not IDENT.fullmatch(name) or name in _TYPES or after not in (None, "=", ",", ")"):
            break
        if len(name) <= 64:
            decl = {"line": lines[pos], "name": name, "range": bounds[0]}
            if bounds[1]:
                decl["bits"] = bounds[1]
            declarations[name] = None if name in declarations else decl
        if after != ",":
            break
        pos += 2


def _writes(tokens, writes):
    """Overcount ambiguous LHSes rather than join a potentially multi-driven name."""
    for i, t in enumerate(tokens):
        if t == "reg":
            writes.update(x for x in tokens if IDENT.fullmatch(x))
        if t in ("++", "--") and i + 1 < len(tokens):
            writes[tokens[i + 1]] += 1
        if t not in _WRITES or not i:
            continue
        if IDENT.fullmatch(tokens[i - 1]):
            writes[tokens[i - 1]] += 1
        elif tokens[i - 1] in ("]", "}", "<<", ">>", "<<<", ">>>"):
            writes.update(x for x in tokens[:i] if IDENT.fullmatch(x))


def _form(tokens, i):
    if tokens[i] == "=":
        if i == 2 and tokens[0] in ("assign", "wire"):
            return tokens[0]
        if tokens[:2] == ["wire", "["] and tokens[i - 2] == "]" and _range(tokens[2 : i - 2]):
            return "wire"


def _facts(rows):
    scopes = {}
    for scope, region, tokens, lines in _statements(rows):
        declarations, assignments, writes = scopes.setdefault(scope, ({}, [], Counter()))
        if len(tokens) > 128:
            writes.update(t for t in tokens if IDENT.fullmatch(t))
            continue
        _writes(tokens, writes)
        if not lines:
            continue
        depth = 0
        for i, token in enumerate(tokens):
            if token == "[" and i and tokens[i - 1] in _TYPES:
                _declare(declarations, tokens, lines, i)
            # Skip comparisons inside guards and defaults inside parameter
            # lists without losing subsequent ANSI port declarations.
            if token in _PAIRS:
                depth += 1
            elif token in (")", "]", "}"):
                depth = max(0, depth - 1)
            if depth or token not in ("=", "<=") or not i or not IDENT.fullmatch(tokens[i - 1]):
                continue
            if i > 1 and tokens[i - 2] in (".", "::", "(", "&&", "||", "!"):
                continue
            rhs = tokens[i + 1 :]
            if rhs and len(tokens[i - 1]) <= 64 and sum(map(len, rhs)) <= 400:
                assignments.append(
                    _Assignment(
                        lines[i - 1],
                        tokens[i - 1],
                        token,
                        rhs,
                        lines[i + 1 :],
                        region,
                        _form(tokens, i),
                    )
                )
            break
    return scopes.values()


def _expression(tokens):
    # Top-level shifts associate left to right. Do not turn a subsequent
    # shift or comparison into part of the amount.
    if not tokens or tokens[-1] in ("+", "-", "*", "/", "<<", ",", "'", ":"):
        return
    stack = []
    prev = ""
    for t in tokens:
        if t in _PAIRS:
            stack.append(_PAIRS[t])
        elif t in (")", "}", "]"):
            if not stack or stack.pop() != t or prev in _PAIRS:
                return
        elif t in ("<<", ",", ":", "+:", "-:"):
            if not stack or (t.endswith(":") and stack[-1] != "]"):
                return
        elif t not in ("+", "-", "*", "/", "'") and (
            not re.fullmatch(r"[\w$']+", t, re.ASCII)
            or (prev and prev[-1].isalnum() and t[0].isalnum())
        ):
            return
        prev = t
    text = "".join(tokens)
    if not stack and len(text) <= 80:
        return text


def _candidate(a, declarations):
    # Limit the check to a direct assignment, optionally parenthesized.
    rhs = a.rhs
    i = next((i for i, t in enumerate(rhs) if t in (">>", ">>>")), None)
    if i is None:
        return
    j = 0
    while rhs[j] == "(":
        j += 1
    if i < j + 6 or not IDENT.fullmatch(rhs[j]) or rhs[j + 1] != "[":
        return
    end = i
    while end > j and rhs[end - 1] == ")":
        end -= 1
    outer = j - (i - end)
    if rhs[end - 1] != "]" or outer < 0 or (outer and rhs[-outer:] != [")"] * outer):
        return
    bounds = _range(rhs[j + 2 : end - 1])
    source = rhs[j]
    if not bounds or len(source) > 64:
        return
    select, bits = bounds
    decl = declarations.get(source)
    if decl and (select == decl["range"] or (bits and bits == decl.get("bits"))):
        return
    shift = _expression(rhs[i + 1 : len(rhs) - outer])
    if not shift or re.fullmatch(r"\(*([0-9]*'[dDhHbBoO]?)?0+\)*", shift):
        return
    hint = {
        "kind": "slice_before_right_shift",
        "line": a.lines[j],
        "source": source,
        "slice": select,
        "operator": rhs[i],
        "shift": shift,
        "target": a.name,
    }
    if bits:
        hint["slice_bits"] = bits
        if bits % 8 == 0:
            hint["slice_bytes"] = bits // 8
    # Describe the scale, not the runtime value or width of the count.
    count = r"[\w$]+(?:\[[\w$:+-]+\])?"
    if re.fullmatch(
        rf"\(*(?:\{{{count},3'[bBdDhHoO]0+\}}|{count}\*8|8\*{count}|{count}<<3)\)*",
        shift,
        re.ASCII,
    ):
        hint["shift_bits_per_unit"] = 8
    return hint


def _candidates(declarations, assignments, writes):
    slices = {}
    for a in assignments:
        direct = _candidate(a, declarations)
        if direct:
            yield direct
        if not a.region or not a.form or writes[a.name] != 1:
            continue
        rhs = a.rhs
        if len(rhs) >= 6 and IDENT.fullmatch(rhs[0]) and rhs[1] == "[" and rhs[-1] == "]":
            if _range(rhs[2:-1]):
                slices[a.name] = a
            continue
        if a.form != "assign" or len(rhs) < 3 or rhs[1] not in (">>", ">>>"):
            continue
        via = slices.get(rhs[0])
        if not via or via.region != a.region or len({via.rhs[0], via.name, a.name}) != 3:
            continue
        joined = a._replace(rhs=via.rhs + rhs[1:], lines=via.lines + a.lines[1:])
        hint = _candidate(joined, declarations)
        if hint:
            hint.update(via=via.name, shift_line=a.lines[1])
            yield hint


def _related(hint, assignments, names):
    # A member or package-qualified name does not refer to a local signal.
    shared = {t for a in assignments if a.name in names for t in identifiers(" ".join(a.rhs))}
    bounds = {t for d in hint.get("declarations", []) for t in identifiers(d["range"])}
    for a in assignments:
        distance = abs(a.line - hint["line"])
        if a.name == hint["target"]:
            continue
        if a.name in names:
            rank, role = 0, "shift count expression"
        elif a.name == hint["source"] and any(t in a.rhs for t in ("{", "|", "<<")):
            rank, role = 1, "source assembly"
        elif "-" in a.rhs and shared and shared.intersection(identifiers(" ".join(a.rhs))):
            rank, role = 2, "subtraction sharing count operands"
        elif a.name in bounds:
            rank, role = 3, "range expression"
        elif hint["target"] in a.rhs and hint["target"] in identifiers(" ".join(a.rhs)):
            rank, role = 4, "uses shift result"
        elif "shift_bits_per_unit" in hint and distance <= 5 and "-" in a.rhs and ">>" not in a.rhs:
            rank, role = 5, "nearby subtraction"
        else:
            continue
        expr = a.name + " " + a.op + " " + "".join(a.rhs)
        if len(expr) <= 124 and expr.isascii() and '"' not in expr and "\\" not in expr:
            yield (rank, distance, a.line, expr), {"line": a.line, "role": role, "expr": expr}


def analyze(rows):
    """Return at most one possible check, based only on complete visible lines."""
    if len(rows) > 1025 or sum(map(len, rows.values())) > 16384:
        return {}
    rows = {n: s for n, s in rows.items() if 0 < n <= 200000000 and not s.endswith("…")}
    candidates = (
        (hint, declarations, assignments)
        for declarations, assignments, writes in _facts(rows)
        for hint in _candidates(declarations, assignments, writes)
    )
    best = min(
        candidates,
        default=None,
        key=lambda c: ("via" in c[0], "shift_bits_per_unit" not in c[0], c[0]["line"]),
    )
    if not best:
        return {}
    hint, declarations, assignments = best
    names = identifiers(hint["shift"])
    width = str(hint.get("slice_bits", "slice width"))
    hint["check"] = (
        "Confirm the active source range and count width. Widening cannot restore excluded "
        f"bits. If shift (bits) + required low result bits > {width}, compare with the full "
        "source aligned to the slice LSB. Check valid data across that boundary. "
        "Nearby names and arithmetic are textual clues only."
    )
    if "via" in hint:
        hint["check"] += " Verify the intermediate width and connectivity in the elaborated design."
    for name in dict.fromkeys([hint["source"], hint.get("via"), hint["target"], *names]):
        if declarations.get(name):
            hint.setdefault("declarations", []).append(declarations[name])
            if len(json.dumps(hint)) > 1700:
                hint["declarations"].pop()
                break
            if len(hint["declarations"]) == 3:
                break
    for _, item in nsmallest(4, _related(hint, assignments, names), key=lambda pair: pair[0]):
        hint.setdefault("related", []).append(item)
        if len(json.dumps(hint)) > 1700:
            hint["related"].pop()
            break
    return hint
