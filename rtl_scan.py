"""Conservative, unelaborated SystemVerilog source facts. Token spans are inclusive."""

from bisect import bisect_right
import re


_ID = re.compile(r"(?:[a-zA-Z_][\w$]*|\\\S+)\Z").match
_OPEN = {"(": ")", "[": "]", "{": "}", "'{": "}"}
_CLOSE = {")", "]", "}"}
_UNITS = {"module", "interface", "program", "package"}
_UNIT_END = {"end" + name for name in _UNITS}
_DIRECTIVE = {
    "`ifdef": 2,
    "`ifndef": 2,
    "`elsif": 2,
    "`else": 1,
    "`endif": 1,
    "`undef": 2,
    "`include": 2,
    "`default_nettype": 2,
    "`define": 0,
    "`resetall": 1,
    "`timescale": 0,
    "`pragma": 0,
    "`line": 0,
    "`celldefine": 1,
    "`endcelldefine": 1,
}
_PORT = {"input", "output", "inout", "ref"}
_PROC = {"always", "always_ff", "always_comb", "always_latch", "initial", "final"}
_LOOPS = {"for", "foreach", "while", "repeat", "if"}
_CASE = {"case", "casez", "casex", "randcase"}
_END = {"end", "endcase", "endgenerate", "join", "join_any", "join_none"}
_SKIP = {
    "task",
    "function",
    "class",
    "property",
    "sequence",
    "clocking",
    "covergroup",
    "specify",
    "checker",
}
_NOT_INSTANCE = {
    "typedef",
    "parameter",
    "localparam",
    "import",
    "export",
    "assert",
    "assume",
    "cover",
    "return",
    "bind",
    "modport",
    "let",
    "restrict",
    "virtual",
    "default",
    "extern",
    "new",
    "assign",
    "wait",
    "disable",
}
_NET = {"wire", "wand", "wor", "tri", "tri0", "tri1", "uwire", "triand", "trior"}
_VAR = {"logic", "reg", "bit", "integer", "int", "time", "byte"}
_ASSIGN = {"=", "<=", "+=", "-=", "*=", "/=", "|=", "&=", "^=", "%=", "<<=", ">>="}
_ASSERT = {"assert", "assume", "cover", "restrict", "expect"}
_RESTART = _PROC | _END | _ASSERT | {"assign", "generate"}
_AFTER_DEFINE = _RESTART | _UNITS | _UNIT_END | _PORT | _NET | _VAR | set(_DIRECTIVE)


def _clip(text):
    return text if len(text) <= 280 else text[:277] + "..."


def _guard(guards, kind, value):
    if len(guards) >= 8:
        # Keep the edge separate from the eight conditional guards.
        guards = guards[:1] + guards[-7:] if guards[0][0] == "event" else guards[-7:]
    return guards + ((kind, value),)


class _Scan:
    def __init__(self, tokens, lines, structure=False):
        self.structure = structure
        self.t = tokens
        self.scope = ""
        self.cuts = []
        self.offsets = [0]
        self.pair = pair = {}
        stack = []
        dropped = skip = 0
        clean = []
        for i, word in enumerate(tokens):
            if i < skip:
                continue
            if word in _OPEN:
                stack.append((i - dropped, _OPEN[word]))
            elif word in _CLOSE:
                if stack and word == stack[-1][1]:
                    pair[stack.pop()[0]] = i - dropped
            elif word in _UNIT_END:
                stack.clear()
            elif word in _DIRECTIVE:
                # Strip directives, never expand macros or choose a conditional branch.
                clean.extend(tokens[skip:i])
                size = _DIRECTIVE[word]
                if not size and lines is not None:
                    end = i + 1
                    while end < len(tokens) and (
                        lines[end] == lines[end - 1] or tokens[end - 1] == "\\"
                    ):
                        end += 1
                elif not size:
                    # Without line metadata recover at a clear statement boundary.
                    end = i + 1
                    while end < len(tokens) and tokens[end] not in _AFTER_DEFINE:
                        end += 1
                else:
                    end = min(i + size, len(tokens))
                self.cuts.append(i - dropped)
                dropped += end - i
                self.offsets.append(dropped)
                skip = end
        if dropped:
            clean.extend(tokens[skip:])
            self.t = clean

    def top(self, a, b):
        """Indices at the outer level of [a,b), skipping bracket contents."""
        while a < b:
            yield a
            a = self.pair.get(a, a) + 1

    def pieces(self, a, b):
        left = a
        for i in self.top(a, b):
            if self.t[i] == ",":
                yield left, i
                left = i + 1
        if a < b:
            yield left, b

    def expr(self, a, b):
        return _clip(" ".join(self.t[a : min(b, a + 281)]))

    def ports(self, a, b):
        direction = ""
        for left, right in self.pieces(a, b):
            name = None
            for i in self.top(left, right):
                w = self.t[i]
                if w == "=":
                    break
                if w in _PORT:
                    direction = w
                elif _ID(w):
                    name = i
            if name is not None and direction:
                yield "port", self.scope, self.t[name], direction, "", name, name

    def parameters(self, a, b):
        """Names and unevaluated defaults, including comma-separated declarations."""
        kind = "parameter"
        for left, right in self.pieces(a, b):
            name = eq = None
            for i in self.top(left, right):
                token = self.t[i]
                if token == "=":
                    eq = i
                    break
                if token in ("parameter", "localparam"):
                    kind = token
                elif _ID(token):
                    name = i
            if name is not None:
                value = self.expr(eq + 1, right) if eq is not None else ""
                yield kind, self.scope, self.t[name], "", value, name, right - 1

    def bind_path(self, i, end):
        """Consume a hierarchical bind target, including constant selects."""
        t = self.t
        if i + 1 < end and t[i : i + 2] == ["$root", "."]:
            i += 2
        while i < end and _ID(t[i]):
            i += 1
            while i < end and t[i] == "[" and i in self.pair:
                i = self.pair[i] + 1
            if i >= end or t[i] != ".":
                return i
            i += 1
        return end

    def bind_directive(self, a, end, scope):
        # One source site, even if a target list or several instances occur.
        # Never feed these unelaborated sites into the ordinary port wiring.
        t = self.t
        path_end = i = self.bind_path(a + 1, end)
        if i < end and t[i] == ":":
            while i < end and t[i] in (":", ","):
                i = self.bind_path(i + 1, end)
        typ = i
        while i + 1 < end and _ID(t[i]) and t[i + 1] == "::":
            i += 2
        if i >= end or not _ID(t[i]):
            return
        type_end = i = i + 1
        if i + 1 < end and t[i : i + 2] == ["#", "("] and i + 1 in self.pair:
            i = self.pair[i + 1] + 1
        while i < end and _ID(t[i]):
            i += 1
            while i < end and t[i] == "[" and i in self.pair:
                i = self.pair[i] + 1
            if i >= end or t[i] != "(" or i not in self.pair:
                return
            i = self.pair[i] + 1
            if i < end and t[i] == ";":
                name = "".join(t[a + 1 : min(path_end, a + 257)])
                target = "".join(t[typ : min(type_end, typ + 256)])
                yield "bind_directive", scope, name, target, self.expr(a, i + 1), a, i
                return
            if i >= end or t[i] != ",":
                return
            i += 1

    def actual(self, start, stop):
        """Keep a ternary operator distinct from a '?' digit in a based number."""
        if start + 1 == stop:
            return self.t[start]
        tokens = self.t[start:stop]
        return (" " if "?" in tokens else "").join(tokens)

    def instance(self, a, b, path):
        t = self.t
        if a + 2 >= b or not _ID(t[a]) or t[a] in _NOT_INSTANCE:
            return
        i = a + 1
        context = ".".join(path)
        if t[i] == "#" and t[i + 1] == "(" and i + 1 in self.pair:
            i = self.pair[i + 1] + 1
            context = (context + " " + "".join(t[a + 1 : i])).strip()
        while i < b and _ID(t[i]):
            name = t[i]
            j = i + 1
            while j < b and t[j] == "[" and j in self.pair:
                j = self.pair[j] + 1
            if j >= b or t[j] != "(" or j not in self.pair:
                return
            stop = self.pair[j]
            if stop >= b or (stop + 1 < b and t[stop + 1] != ","):
                return
            detail = _clip(context + "".join(t[i + 1 : j]))
            yield "instance", self.scope, name, t[a], detail, i, stop
            if self.structure:
                i = stop + 2
                continue
            for n, (l, r) in enumerate(self.pieces(j + 1, stop)):
                if l < r and (t[l] == ".*" or t[l : l + 2] == [".", "*"]):
                    port = actual = "*"
                elif l + 1 < r and t[l] == ".":
                    port = t[l + 1]
                    actual = port if l + 2 == r else self.actual(l + 3, r - 1)
                else:
                    port, actual = "#" + str(n), self.actual(l, r)
                yield "bind", self.scope, name, port, actual, l, max(l, r - 1)
            i = stop + 2

    def lhs(self, a, b):
        """Base of each lvalue. Do not treat indices and fields as drivers."""
        pending = [(a, b)]
        while pending:
            l, r = pending.pop()
            if l >= r:
                continue
            if self.t[l] == "{" and self.pair.get(l) == r - 1:
                pending.extend(reversed(list(self.pieces(l + 1, r - 1))))
            elif _ID(self.t[l]):
                k = l + 1
                while k < r:
                    if self.t[k] == "[" and k in self.pair:
                        k = self.pair[k] + 1
                    elif self.t[k] == "." and k + 1 < r:
                        k += 2
                    else:
                        break
                if k == r:
                    yield l

    def simple(self, a, b, proc, guards, path):
        t = self.t
        if not proc and t[a] in ("parameter", "localparam"):
            yield from self.parameters(a, b)
            return
        if not proc and t[a] == "bind":
            yield from self.bind_directive(a, min(b + 1, len(t)), self.scope)
            return
        if not proc and t[a] in _PORT:
            yield from self.ports(a, b)
            return
        net = t[a] in _NET or t[a] in _VAR
        if self.structure and (proc or net or t[a] == "assign"):
            return
        if t[a] == "assign":
            proc = "assign"
            a += 1
            if a < b and t[a] == "#":
                a = self.pair.get(a + 1, a + 1) + 1
        elif net:
            proc = proc or ("assign" if t[a] in _NET else "declaration")
        elif not proc:
            yield from self.instance(a, b, path)
            return
        # One outer-level scan finds lvalues, assignments and statement separators.
        l = r = a
        op = None
        pair = self.pair
        while r <= b:
            if r == b or t[r] == ",":
                if op is not None and op + 1 < r:
                    rhs = self.expr(op + 1, r)
                    if l + 1 == op and _ID(t[l]):
                        names = (l,)
                    else:
                        names = self.lhs(l, op)
                    for i in names:
                        yield "driver", self.scope, t[i], proc, rhs, i, r - 1
                        for control, value in guards:
                            yield "guard", self.scope, t[i], control, value, i, r - 1
                if r == b:
                    break
                op = None
                l = r + 1
            elif op is None:
                if t[r] in _ASSIGN:
                    op = r
                elif net and _ID(t[r]):
                    l = r
            r = pair.get(r, r) + 1

    def stmt(self, a, b, proc="", guards=(), path=(), depth=0):
        """Yield one statement, returning the first unconsumed token index."""
        t = self.t
        while a < b:
            w = t[a]
            if w in ("unique", "unique0", "priority", "forever", "generate", "automatic"):
                a += 1
            elif w in ("@", "#", "##"):
                stop = self.pair.get(a + 1, a + 1)
                if w == "@" and stop > a + 2 and stop < b:
                    if any(x in ("posedge", "negedge") for x in t[a + 2 : stop]):
                        guards = (("event", self.expr(a + 2, stop)),) + guards
                a = stop + 1
            elif w == "(" and a + 1 < b and t[a + 1] == "*" and a in self.pair:
                a = self.pair[a] + 1
            elif w in _PROC:
                if not self.structure and w.startswith("always"):
                    yield "always_block", self.scope, w, "", "", a, a
                proc = w
                a += 1
            elif w.startswith("`") and a + 1 in self.pair and t[a + 1] == "(":
                # A standalone macro call may not have its own semicolon.
                a = self.pair[a + 1] + 1
            elif (
                w not in {"begin", "fork"}
                and w not in _END
                and a + 1 < b
                and t[a + 1] == ":"
                and _ID(w)
            ):
                a += 2
            else:
                break
        if a >= b:
            return b
        w = t[a]
        if w == ";" or w in _END:
            return a + 1
        if w in _SKIP:
            end = "endgroup" if w == "covergroup" else "end" + w
            try:
                stop = t.index(end, a + 1, b) + 1
                return stop + 2 if stop + 1 < b and t[stop] == ":" else stop
            except ValueError:
                return b
        if depth >= 150:
            # Recovery on malformed/deeply nested inputs; never exhaust the Python stack.
            return next((i + 1 for i in range(a, b) if t[i] == ";"), b)
        if w in _ASSERT:
            # Failure handlers are not part of the surrounding RTL process.
            i = a + 1
            if i < b and t[i] in ("property", "sequence", "final"):
                i += 1
            if i < b and t[i] == "(" and i in self.pair:
                i = self.pair[i] + 1
                if i < b and t[i] == "else":
                    i += 1
                if i < b and t[i] == "begin":
                    level = 1
                    i += 1
                    while i < b and level:
                        level += (t[i] == "begin") - (t[i] == "end")
                        i += 1
                    return i + 2 if i + 1 < b and t[i] == ":" else i
        if w in _LOOPS and a + 1 in self.pair and t[a + 1] == "(":
            k = self.pair[a + 1]
            cond = self.expr(a + 2, k)
            i = k + 1
            for branch, test in ((w, cond), ("else", _clip("!( " + cond + " )"))):
                if branch == "else":
                    if w != "if" or i >= b or t[i] != "else":
                        break
                    i += 1
                if i >= b:
                    return b
                if not proc and i + 2 < b and t[i : i + 2] == ["begin", ":"]:
                    yield "generate", self.scope, t[i + 2], branch, test, a, i + 2
                ctx = _guard(guards, branch, test)
                i = yield from self.stmt(i, b, proc, ctx, path, depth + 1)
            return i
        if w in ("begin", "fork") or w in _CASE:
            i = a + 1
            if i + 1 < b and t[i] == ":":
                if not proc:
                    path += (t[i + 1],)
                i += 2
            selector = ""
            if w in _CASE and i in self.pair:
                selector = self.expr(i + 1, self.pair[i])
                i = self.pair[i] + 1
            while i < b and t[i] not in _END:
                ctx = guards
                if w in _CASE:
                    label = i
                    if t[i] == "default" and i + 1 < b and t[i + 1] != ":":
                        i += 1
                    else:
                        i = next((k for k in self.top(i, b) if t[k] in {":", ";", "endcase"}), b)
                        if i >= b or t[i] == "endcase":
                            break
                        i += 1
                    desc = _clip(selector + " : " + self.expr(label, max(label + 1, i - 1)))
                    ctx = _guard(guards, w, desc)
                i = yield from self.stmt(i, b, proc, ctx, path, depth + 1)
            return i + 3 if i + 1 < b and t[i + 1] == ":" else i + 1
        stop = a + 1
        pair = self.pair
        while stop < b and t[stop] != ";" and t[stop] not in _RESTART:
            stop = pair.get(stop, stop) + 1
        stop = min(stop, b)
        yield from self.simple(a, stop, proc, guards, path)
        return stop + 1 if stop < b and t[stop] == ";" else stop

    def run(self):
        t = self.t
        a, n = 0, len(t)
        while a + 1 < n:
            kind = t[a]
            if kind == "bind" and (not a or t[a - 1] not in (".", "::")):
                yield from self.bind_directive(a, n, "")
            if kind not in _UNITS or (a and t[a - 1] in {"virtual", "extern", "typedef"}):
                a += 1
                continue
            i = a + 1
            if t[i] in ("automatic", "static"):
                i += 1
            if i >= n or not _ID(t[i]) or t[i] == "class":
                a += 1
                continue
            self.scope = t[i]
            try:
                end = t.index("end" + kind, i + 1)
            except ValueError:
                end = n
            yield kind, "", self.scope, "", "", a, min(end, n - 1)
            a = end + 1
            if kind == "package":
                continue
            i += 1
            while i < end and t[i] == "import":
                i = next((j + 1 for j in range(i, end) if t[j] == ";"), end)
            for j in self.top(i, end):
                if t[j] == "(" and j in self.pair:
                    if t[j - 1] == "#":
                        yield from self.parameters(j + 1, self.pair[j])
                    else:
                        yield from self.ports(j + 1, self.pair[j])
                if t[j] == ";":
                    i = j + 1
                    break
            while i < end:
                i = yield from self.stmt(i, end)


def extract(tokens, lines=None, structure=False):
    """Yield (kind, scope, name, target, detail, first, last) source facts."""
    scan = _Scan(tokens, lines, structure)
    if not scan.cuts:
        yield from scan.run()
        return
    for k, s, n, target, detail, i, j in scan.run():
        i += scan.offsets[bisect_right(scan.cuts, i)]
        j += scan.offsets[bisect_right(scan.cuts, j)]
        yield k, s, n, target, detail, i, j
