"""Find UVM source sites without expanding macros or predicting runtime bindings."""

import re


_WORD = re.compile(r"^[a-zA-Z_$\\`]")
_CLOSE = {")": "(", "]": "[", "}": "{"}
_OVERRIDES = {
    "set_" + typ + "_override" + suffix
    for typ in ("type", "inst")
    for suffix in ("", "_by_type", "_by_name")
}
_SEND = {"write", "put", "try_put", "item_done", "put_response"}
_RECV = {"get_next_item", "try_next_item", "get_response", "get", "peek", "try_get", "try_peek"}
_REPORTS = {
    prefix + severity + suffix
    for severity in ("warning", "error", "fatal")
    for prefix, suffix in (("`uvm_", ""), ("`uvm_", "_context"), ("uvm_report_", ""))
}
_CALL = (
    _OVERRIDES
    | _SEND
    | _RECV
    | _REPORTS
    | {
        "start",
        "start_item",
        "finish_item",
        "connect",
        "create",
        "run_test",
        "set",
        "`uvm_do",
        "`uvm_do_on",
        "`uvm_do_with",
        "`uvm_do_on_with",
        "`uvm_do_pri",
        "`uvm_do_on_pri",
        "`uvm_do_pri_with",
        "`uvm_do_on_pri_with",
        "`uvm_declare_p_sequencer",
        "`uvm_analysis_imp_decl",
    }
)
_HINTS = (
    {
        "class",
        "run_test",
        "uvm_config_db",
        "type_id",
        "`uvm_analysis_imp_decl",
        "`uvm_declare_p_sequencer",
        "uvm_factory",
        "assert",
    }
    | _OVERRIDES
    | _REPORTS
)
_METHODS = {"task", "function"}
_NAMED = re.compile(r"^\.(\w+)\((.*)\)$", re.S)


def _formals(args, names):
    """Resolve the positional prefix, then named arguments in any order."""
    values = {}
    for index, value in enumerate(args):
        m = _NAMED.fullmatch(value)
        if m:
            values[m[1]] = m[2]
        elif index < len(names):
            values[names[index]] = value
    return values


def _text(t, a, b):
    """Format a half-open span, preserving string tokens and adjacent words."""
    out, last = [], ""
    for k in range(a, min(a + 160, b)):
        s = t[k]
        if last and (last[-1].isalnum() or last[-1] in "_$") and _WORD.match(s):
            out.append(" ")
        out.append(s)
        last = s
    if b > a + 160:
        out.append("...")
    return "".join(out)[:1024]


def _literal(s):
    return s[1:-1] if re.fullmatch(r'"(?:[^"\\]|\\.)*"', s) else s


def _pairs(t):
    stack, pairs = [], {}
    for i, s in enumerate(t):
        if s in ("(", "[", "{", "'{"):
            stack.append(i)
        elif s in _CLOSE and stack and t[stack[-1]][-1] == _CLOSE[s]:
            a = stack.pop()
            pairs[a] = i
            pairs[i] = a
    return pairs


def _path(t, end, pairs):
    """Return first token of a dotted/indexed lvalue or qualified type ending at end."""
    k, a = end, end + 1
    while k >= 0 and end - k < 128:
        while k in pairs and t[k] in ("]", ")"):
            k = pairs[k] - 1
            if k >= 0 and t[k] == "#":
                k -= 1
        if k < 0 or not _WORD.match(t[k]):
            break
        a = k
        if k < 2 or t[k - 1] not in (".", "::"):
            break
        k -= 2
    return a


def _args(t, i, end, pairs):
    # Commas inside casts, concatenations, array indices, etc. stay in one argument.
    args, a = [], i
    while i < end:
        if t[i] == ",":
            args.append(_text(t, a, i))
            a = i + 1
        i = pairs[i] + 1 if i in pairs and pairs[i] > i else i + 1
    if a < end or args:
        args.append(_text(t, a, end))
    return args


def _header(t, i, pairs):
    k = i + 1
    while k < min(len(t), i + 192):
        if t[k] == ";" or (t[k] == "(" and t[k - 1] != "#"):
            return k
        k = pairs[k] + 1 if k in pairs and pairs[k] > k else k + 1
    return i + 1


def _type_name(expr):
    return re.sub(r"::(?:get_type\(\)|type_id::get\(\)|type_id)$", "", _literal(expr))


def _override(s, owner, args):
    if owner.endswith("::type_id"):
        # The registry already fixes the original type.
        values = _formals(args, ("override_type",))
        return owner[:-9], values.get("override_type", "")
    # Component methods take relative path first. Factory methods take it last.
    names = ("original_type", "override_type")
    if s.endswith("_by_name") or s in ("set_inst_override", "set_type_override"):
        names = ("original_type_name", "override_type_name")
    component_form = s == "set_inst_override" or (
        s == "set_inst_override_by_type"
        and (
            owner in ("", "this", "super")
            or args[0].startswith('"')
            or any(x.startswith(".relative_inst_path(") for x in args)
            or (len(args) == 3 and args[2].endswith(("::get_type()", "::type_id::get()")))
        )
    )
    order = ("relative_inst_path",) + names if component_form else names
    values = _formals(args, order)
    return values.get(names[0], ""), values.get(names[1], "")


def _call(t, i, end, pairs, scope, method):
    s = t[i]
    dot = i > 1 and t[i - 1] == "."
    static = i > 1 and t[i - 1] == "::"
    a = _path(t, i - 2, pairs) if dot or static else i
    owner = _text(t, a, i - 1) if a < i else ""
    if i and t[i - 1] in (".", "::") and not owner:
        # A named RTL port such as .write(w) is not a method invocation.
        return
    args = _args(t, i + 2, end, pairs)
    first = args[0] if args else ""
    argstr = ",".join(args)[:1024]
    if s in _REPORTS and first:
        raw_id = _formals(args, ("id",)).get("id", first)
        if raw_id.startswith('"') and raw_id.endswith('"'):
            yield ("report", scope, _literal(raw_id), s, argstr[:240], i, end)
    elif static and s in ("set", "get") and len(args) >= 4:
        if not re.match(r"^(?:\w+::)*uvm_config_db(?:#\(|$)", owner):
            return
        names = ("cntxt", "inst_name", "field_name", "value")
        cfg = _formals(args, names)
        if not all(k in cfg for k in names):
            return
        yield (
            "config_" + s,
            scope,
            _literal(cfg["field_name"]),
            cfg["inst_name"],
            owner + " context=" + cfg["cntxt"] + " value=" + cfg["value"],
            a,
            end,
        )
    elif s == "create" and static and owner.endswith("::type_id"):
        lhs, begin = "", a
        if a > 1 and t[a - 1] == "=":
            begin = _path(t, a - 2, pairs)
            lhs = _text(t, begin, a - 1)
        elif a and t[a - 1] == "return":
            lhs, begin = "return", a - 1
        yield ("create", scope, lhs, owner[:-9], argstr, begin, end)
    elif s == "connect" and dot and first:
        peer = _formals(args, ("provider",)).get("provider", first)
        yield ("connect", scope, owner, peer, method, a, end)
    elif s == "start" and dot:
        seqr = _formals(args, ("sequencer",)).get("sequencer", "")
        yield ("start", scope, owner, seqr, argstr, a, end)
    elif s.startswith("`uvm_do") and first:
        on_sequencer = "_on" in s or s == "`uvm_do"
        yield (
            "start",
            scope,
            first,
            args[1] if on_sequencer and len(args) > 1 else "",
            s + "(" + argstr + ")",
            i,
            end,
        )
    elif s in ("start_item", "finish_item") and first:
        yield (
            s,
            scope,
            first,
            args[2] if s == "start_item" and len(args) > 2 else "",
            argstr,
            a,
            end,
        )
    elif s == "run_test":
        name = _formals(args, ("test_name",)).get("test_name", first)
        yield ("run_test", scope, _literal(name), "", argstr, a, end)
    elif s in _OVERRIDES and args:
        old, new = _override(s, owner, args)
        if not old or not new:
            return
        yield ("override", scope, _type_name(old), _type_name(new), _text(t, a, end + 1), a, end)
    elif s == "`uvm_declare_p_sequencer":
        yield ("field", scope, "p_sequencer", first, s, i, end)
    elif s == "`uvm_analysis_imp_decl":
        yield ("field", scope, "uvm_analysis_imp" + first, "write" + first, s, i, end)
    elif (dot and s in (_SEND | _RECV)) or s == "get_response":
        yield (
            "send" if s in _SEND else "receive",
            scope,
            owner,
            first,
            s + "(" + argstr + ")",
            a,
            end,
        )


def extract(tokens, lines=None):
    """Yield kind, scope, name, target, detail and inclusive token offsets."""
    t, n = tokens, len(tokens)
    # Imports such as pkg::* alone should not trigger a second pass on RTL.
    # Out-of-class definitions may appear without the class in this file.
    if _HINTS.isdisjoint(t) and ("::" not in t or _METHODS.isdisjoint(t)):
        return
    if lines is not None and "`define" in t:
        # Hide macro bodies without changing the caller's inclusive offsets.
        t = list(t)
        for i, s in enumerate(t):
            if s == "`define":
                end = i + 1
                while end < n and (lines[end] == lines[end - 1] or t[end - 1] == "\\"):
                    end += 1
                t[i:end] = [";"] * (end - i)
    pairs = _pairs(t)
    package = module = external = method = ""
    classes, declaration = [], -1
    for i, s in enumerate(t):
        nxt = t[i + 1] if i + 1 < n else ""
        if s in ("package", "module", "program", "interface") and nxt != "class":
            if i and t[i - 1] in ("virtual", "typedef", "extern"):
                continue
            unit = t[i + 2] if nxt in ("automatic", "static") and i + 2 < n else nxt
            if s == "package":
                package = unit
            elif not classes:
                module = unit
        elif s == "endpackage":
            package = ""
        elif s in ("endmodule", "endprogram", "endinterface"):
            module = ""
        elif s == "class" and nxt and not (i and t[i - 1] == "typedef"):
            k = i + 1 + int(nxt in ("automatic", "static"))
            if k >= n or not _WORD.match(t[k]):
                continue
            name, base, z = t[k], "", k + 1
            if t[z : z + 2] == ["#", "("] and z + 1 in pairs:
                z = pairs[z + 1] + 1
            if z + 1 < n and t[z] == "extends":
                z += 1
                while z + 2 < n and t[z + 1] == "::":
                    z += 2
                base = t[z]
            end = _header(t, i, pairs)
            yield ("class", package, name, base, _text(t, k + 1, end), i, end - 1)
            classes.append(name)
        elif s == "endclass":
            if classes:
                classes.pop()
            external = method = ""
        elif s in ("task", "function"):
            k = _header(t, i, pairs) - 1
            if k <= i or not _WORD.match(t[k]):
                continue
            declaration = k
            owner = classes[-1] if classes else ""
            if k >= 2 and t[k - 1] == "::":
                j = k - 2
                if t[j] == ")" and j in pairs:
                    j = pairs[j] - 2
                if j >= 0:
                    owner = t[j]
            if not owner:
                continue
            yield ("method", owner, t[k], s, _text(t, i + 1, k), i, k)
            if not any(q in ("extern", "pure") for q in t[max(i - 3, 0) : i]):
                external, method = owner, t[k]
        elif s in ("endtask", "endfunction"):
            external = method = ""
        elif s == "assert" and not (i and t[i - 1] in (".", "::")):
            labeled = i >= 2 and t[i - 1] == ":" and t[i - 2] != "default" and _WORD.match(t[i - 2])
            if not labeled and nxt != "property":
                continue
            opening = i + 1 + int(nxt == "property")
            if opening in pairs and t[opening] == "(":
                end = pairs[opening]
                scope = external or (classes[-1] if classes else module or package)
                yield (
                    "assertion",
                    scope,
                    t[i - 2] if labeled else "",
                    "property" if nxt == "property" else "immediate",
                    _text(t, opening + 1, end)[:240],
                    i - 2 if labeled else i,
                    end,
                )
        elif s in _CALL and nxt == "(" and i + 1 in pairs and i != declaration:
            scope = external or (classes[-1] if classes else module or package)
            if scope or s in _REPORTS or s in ("run_test", "get", "set", "`uvm_analysis_imp_decl"):
                yield from _call(t, i, pairs[i + 1], pairs, scope, method)
        elif classes and not method and s.startswith("uvm_") and nxt == "#":
            if i + 2 in pairs and t[i + 2] == "(":
                j = pairs[i + 2] + 1
                if j + 1 < n and _WORD.match(t[j]) and t[j + 1] in (";", "[", ",", "="):
                    yield ("field", classes[-1], t[j], s, _text(t, i, j), i, j)
