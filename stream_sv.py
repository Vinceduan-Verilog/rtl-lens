"""Chunked Verilog indexing, with source line numbers kept across windows."""

import hashlib
import re

import lex_sv
import rtl_scan
import uvm_scan
import sv_semantics

# Read to a complete line. Oversized physical lines are rejected, never silently split.
BLOCK = 128 * 1024
MAX_LINE = 4 * 1024 * 1024
WINDOW = 32768
HARD = 524288
UNITS = ("module", "interface", "package", "program")
CLOSE = {"end" + k: k for k in UNITS}
KEEP = {
    "define",
    "macro_ref",
    "type_ref",
    "typedef",
    "enum_member",
    *sv_semantics.EVENTS,
    "parameter",
    "localparam",
    "module",
    "interface",
    "program",
    "package",
    "generate",
    "port",
    "instance",
    "bind_directive",
}
HEADERS = {".svh", ".vh"}
# Shield comments and string literals from the very fast unit scanner.
SPECIAL = re.compile(r'//[^\n]*|/\*.*?(?:\*/|\Z)|"(?:[^"\\]|\\.)*(?:"|\Z)|\\[^\s]+', re.S)
QUALIFIERS = ("virtual", "extern", "typedef")
DECL = re.compile(
    r"(?<![\w$`\\])(?:virtual|extern|typedef|(?:end)?(?:module|interface|program|package))(?![\w$])"
)
UNIT_NAME = re.compile(r"\s*(\\\S+|[a-zA-Z_][\w$]*)?")
_DIRECTIVE = re.compile(r'"(?:[^"\\]|\\.)*(?:"|\Z)|\\[^\s]+|(?<!`)`([a-zA-Z_][\w$]*)', re.DOTALL)
_LITERAL = re.compile(r'[ \t]*"([^"\r\n]+)"')
_COMPOUND = re.compile(r"[ \t]*(?:&&|\|\||->|<->)")
_MACRO = re.compile(r"[ \t]+([A-Za-z_][\w$]*)")


class InputTooLong(ValueError):
    pass


class Blocks:
    def __init__(self, path, warn, progress=None):
        self.path, self.warn = path, warn
        self.progress = progress
        self.offsets = []
        self.lines = 0
        self.hash = hashlib.sha256()
        self.invalid = False

    def __iter__(self):
        with self.path.open("rb") as f:
            while True:
                pos = f.tell()
                raw = f.read(BLOCK)
                if not raw:
                    break
                if not raw.endswith(b"\n"):
                    tail = f.readline(MAX_LINE + 1)
                    if len(tail) > MAX_LINE:
                        raise InputTooLong(
                            "physical line exceeds streaming budget near line %d" % (self.lines + 1)
                        )
                    raw += tail
                if b"\0" in raw:
                    raise InputTooLong("binary content")
                self.hash.update(raw)
                if self.progress:
                    self.progress(file_bytes=pos + len(raw))
                line = self.lines + 1
                self.offsets.append((line, pos))
                self.lines += raw.count(b"\n") + int(not raw.endswith(b"\n"))
                text = raw.decode("utf-8-sig" if not pos else "utf-8", errors="replace")
                if not self.invalid and "\ufffd" in text:
                    self.invalid = True
                    self.warn("invalid UTF-8 characters replaced")
                yield text, line


def blank(match):
    return " " + "\n" * match.group().count("\n")


class _Directives:
    """Keep physical ranges without expanding macros or evaluating branches."""

    def __init__(self):
        self.pending = None

    def strip(self, text, line, units):
        parts, rows = [], []
        pos = start = counted = 0
        while pos < len(text):
            if not self.pending:
                match = _DIRECTIVE.search(text, pos)
                if match is None:
                    break
                pos = match.end()
                if not match[1]:
                    # Quoted strings and escaped names are opaque.
                    continue
                line += text.count("\n", counted, match.start())
                counted = match.start()
                word = match[1]
                if word not in ("define", "include"):
                    if not units:
                        if word in sv_semantics.EVENTS:
                            arg = (
                                _MACRO.match(text, pos) if word in sv_semantics.DIRECTIONS else None
                            )
                            if arg and _COMPOUND.match(text, arg.end()):
                                arg = None
                            rows.append((word, "", arg[1] if arg else "", "", "", line, line))
                        elif word not in sv_semantics.IGNORE:
                            rows.append(("macro_ref", "", word, "", "", line, line))
                    continue
                parts.append(text[start : match.start()])
                if match[1] == "include":
                    arg = _LITERAL.match(text, pos)
                    if arg:
                        pos = arg.end()
                        rows.append(("include", "", arg[1], "", "", line, line))
                    elif not units:
                        rows.append(("dynamic_include", "", "", "", "", line, line))
                    parts.append(" ")
                    start = pos
                    continue
                name = _MACRO.match(text, pos)
                self.pending = (name[1] if name else "", line, "")
                if name:
                    pos = name.end()

            # Each block ends on a physical line. Carry at most one short preview.
            name, first, detail = self.pending
            end = text.find("\n", pos)
            stop = len(text) if end < 0 else end
            last = stop - int(stop > pos and text[stop - 1] == "\r")
            more = last > pos and text[last - 1] == "\\"
            if not units and "`" in text[pos:last]:
                for ref in _DIRECTIVE.finditer(text, pos, last):
                    if ref[1] and ref[1] not in sv_semantics.IGNORE:
                        rows.append(("macro_ref", "", ref[1], name, "macro body", line, line))
            if not units and len(detail) < 500:
                fragment = text[pos : min(last - int(more), pos + 500)].strip()
                detail = (detail + " " + fragment).strip()[:500]
            if more:
                self.pending = name, first, detail
            else:
                if name and not units:
                    rows.append(("define", "", name, "", detail, first, line))
                self.pending = None
            parts.append("\n" if end >= 0 else " ")
            line += 1
            counted = start = pos = stop + 1
        parts.append(text[start:])
        return "".join(parts), rows


def cleaned(stream, units, warn):
    """Strip comments across input blocks and shield macro bodies before splitting."""
    comment = quoted = False
    directives = _Directives()
    for text, line in stream:
        scan = directives.pending or (
            "`" in text and (not units or "`define" in text or "`include" in text)
        )
        prefix = ""
        if comment:
            stop = text.find("*/")
            if stop < 0:
                continue
            comment = False
            prefix = " " * 1 + "\n" * text.count("\n", 0, stop + 2)
            text = text[stop + 2 :]
        if quoted:
            text = '"' + text
            quoted = False

        def sub(match, hide_strings=units and not scan):
            nonlocal comment, quoted
            val = match.group()
            if val.startswith("/*"):
                comment = not val.endswith("*/") or len(val) < 4
                return blank(match)
            if val.startswith("//"):
                return " "
            if val.startswith('"'):
                quoted = len(val) == 1 or not val.endswith('"')
                if quoted:
                    return blank(match)
                return blank(match) if hide_strings else val
            return val

        text = prefix + (
            SPECIAL.sub(sub, text) if any(w in text for w in ("/", '"', "\\")) else text
        )
        rows = ()
        if scan:
            text, rows = directives.strip(text, line, units)
            if units and '"' in text:
                text = SPECIAL.sub(lambda m: blank(m) if m[0].startswith('"') else m[0], text)
        yield text, line, rows
    if warn and (comment or directives.pending or quoted):
        warn("unterminated comment, string or macro at EOF")


def locations(stream):
    """Keep only a possible prefix and unit keyword across physical blocks."""
    opened = None
    pending = None
    qualified = False
    for text, line, rows in cleaned(stream, True, stream.warn):
        yield from rows
        if opened and "end" + opened[0] not in text:
            continue
        if not (opened or pending or qualified or any(w in text for w in UNITS + QUALIFIERS)):
            continue
        pos = prev = 0
        while pos < len(text):
            if pending:
                m = UNIT_NAME.match(text, pos)
                name = m[1]
                pos = m.end()
                if name in ("automatic", "static") or (not name and pos == len(text)):
                    continue
                if name and name != "class":
                    opened = (pending[0], name, pending[1])
                pending = None
                continue
            m = DECL.search(text, pos)
            if qualified:
                gap = text[pos : m.start() if m else len(text)]
                if gap and not gap.isspace():
                    qualified = False
            if not m:
                break
            line += text.count("\n", prev, m.start())
            prev, pos = m.start(), m.end()
            word = m[0]
            if opened and CLOSE.get(word) == opened[0]:
                yield opened[0], "", opened[1], "", "", opened[2], line
                opened = None
            elif not opened and word in UNITS and not qualified:
                pending = (word, line)
            qualified = word in QUALIFIERS and not opened
    if opened:
        stream.warn("unclosed %s %s from line %d" % opened)
        yield opened[0], "", opened[1], "", "incomplete", opened[2], stream.lines


def facts(tokens, lines, mode):
    for k, s, n, t, d, i, j in rtl_scan.extract(tokens, lines, structure=mode == "map"):
        if mode == "full" or k in KEEP:
            yield k, s, n, t, d, lines[i], lines[j]
    if mode == "full":
        for k, s, n, t, d, i, j in uvm_scan.extract(tokens, lines):
            yield k, s, n, t, d, lines[i], lines[j]


def _small_facts(tokens, lines):
    import sv_header

    yield from facts(tokens, lines, "full")
    if "typedef" in tokens:
        yield from sv_header.declarations(tokens, lines, types_only=True)
    yield from sv_header.references(tokens, lines, False)


def small_file(text, warn=None):
    """Use the same directive shielding below and above the streaming threshold."""
    if "`" in text:
        for body, _, rows in cleaned(((text, 1),), False, warn):
            yield from rows
            yield from _small_facts(*lex_sv.tokenize(body))
        return
    yield from _small_facts(*lex_sv.tokenize(text))


# Block delimiters internal to one design unit. Explicit generate is transparent.
BEGIN = {
    "begin": "end",
    "fork": "join",
    "case": "endcase",
    "casez": "endcase",
    "casex": "endcase",
    "function": "endfunction",
    "task": "endtask",
    "class": "endclass",
    "covergroup": "endgroup",
    "clocking": "endclocking",
    "specify": "endspecify",
}
END = set(BEGIN.values()) | {"join_any", "join_none"}
PARENS = {"(": ")", "[": "]", "{": "}"}
CLOSERS = set(PARENS.values())


class Sections:
    """Replay a synthetic unit header at safe statement boundaries."""

    def __init__(self, stream, mode, is_header=False):
        self.stream, self.mode = stream, mode
        self.is_header = is_header
        self.t, self.l = [], []
        self.unit, self.name, self.first = "", "", 0
        self.header = True
        self.header_item = 0
        self.skip = False
        self.stack = []
        self.open_at = []
        self.complete = 0
        self.parens = []
        self.cut = False
        self.chars = 0
        self.prev = ""
        self.prototype = False

    def drain(self, final=False, replay=0):
        if not self.t:
            return
        t, l = self.t, self.l
        self.t, self.l = [], []
        if self.unit:
            if not self.header:
                t = [self.unit, self.name, ";"] + t
                l = [self.first] * 3 + l
            if replay:
                t = t + list(reversed(self.stack))
                l = l + [l[-1]] * len(self.stack)
            t.append("end" + self.unit)
            l.append(l[-1])
        if self.mode != "units":
            for row in facts(t, l, self.mode):
                if self.unit and row[0] == self.unit and not row[1]:
                    continue
                if row[5] < 0:
                    continue
                yield row
        if self.is_header or self.mode != "units":
            import sv_header

            if self.is_header or "typedef" in t:
                yield from sv_header.declarations(t, l, types_only=not self.is_header)
            yield from sv_header.references(t, l, self.is_header)
        self.header = False
        self.chars = 0
        self.complete = 0
        if replay:
            # A replay is only allowed after an isolated simple begin / case header.
            self.t = t[3 : 3 + replay]
            self.l = [-1] * replay
            self.chars = sum(map(len, self.t))

    def continue_block(self):
        # Retire any complete siblings before the large block. Preserve active
        # headers and suppress repeated facts with a negative source line.
        if self.complete and self.complete <= self.open_at[0]:
            pos = self.complete
            tail, lines = self.t[pos:], self.l[pos:]
            self.t, self.l = self.t[:pos], self.l[:pos]
            yield from self.drain()
            self.t, self.l = tail, lines
            self.chars = sum(map(len, self.t))
            self.open_at = [n - pos for n in self.open_at]
        if self.open_at[-1] > 512 or any(w not in ("end", "endcase") for w in self.stack):
            return
        k = self.open_at[-1] + 1
        if self.stack[-1] == "endcase":
            if self.t[k : k + 1] != ["("]:
                return
            nesting = 0
            while k < min(1024, len(self.t)):
                x = self.t[k]
                k += 1
                nesting += (x == "(") - (x == ")")
                if not nesting:
                    break
            if nesting:
                return
        elif self.t[k : k + 1] == [":"]:
            k += 2
        if k < len(self.t):
            yield from self.drain(replay=k)

    def tokens(self, tokens, lines, base):
        for i, w in enumerate(tokens):
            ln = base + lines[i] - 1
            if w in ("else", ":") and not self.stack and self.complete == len(self.t):
                self.complete = 0
            if self.cut:
                self.cut = False
                if w not in ("else", ":") and not self.stack and not self.parens:
                    yield from self.drain()
            if not self.unit and w in UNITS and self.prev not in QUALIFIERS + ("interface",):
                if self.t and not self.stack:
                    yield from self.drain()
                if not self.stack:
                    self.unit, self.first, self.header = w, ln, True
                    self.name = ""
            if self.unit == "interface" and not self.name and w == "class":
                self.unit = ""
            if self.unit and not self.name and w not in (self.unit, "automatic", "static"):
                self.name = w
                self.header_item = len(self.t) + 1
            if self.unit and w == "end" + self.unit:
                if not self.skip:
                    yield from self.drain(True)
                yield self.unit, "", self.name, "", "", self.first, ln
                self.__init__(self.stream, self.mode, self.is_header)
                continue
            if not self.skip:
                self.t.append(w)
                self.l.append(ln)
                self.chars += len(w)
            if w in PARENS:
                if len(self.parens) < 4096:
                    self.parens.append(PARENS[w])
            elif w in CLOSERS and self.parens and self.parens[-1] == w:
                self.parens.pop()
            elif not self.parens:
                # A virtual class/method has a body. Only prototypes such as
                # pure virtual, extern and imported DPI methods end at ';'.
                if w in ("extern", "typedef", "pure", "import", "export"):
                    self.prototype = True
                elif w == ";":
                    self.prototype = False
                if (
                    w in BEGIN
                    and not (self.prototype and w in ("function", "task", "class"))
                    and not (w == "fork" and self.prev in ("disable", "wait"))
                ):
                    if len(self.stack) < 4096:
                        self.stack.append(BEGIN[w])
                        self.open_at.append(len(self.t) - 1)
                elif (
                    self.stack
                    and w in END
                    and (
                        self.stack[-1] == w or (self.stack[-1] == "join" and w.startswith("join_"))
                    )
                ):
                    self.stack.pop()
                    self.open_at.pop()
                if w == ";" or w in END:
                    if not self.stack:
                        if self.skip:
                            self.skip = False
                            self.header = False
                            self.chars = 0
                            self.complete = 0
                        elif self.header and self.unit and w == ";":
                            # Only consecutive imports directly after the unit name
                            # may end before the parameter or port list. Their tokens
                            # can span blocks, so retain the start of the current item.
                            if (
                                self.header_item < len(self.t)
                                and self.t[self.header_item] == "import"
                            ):
                                self.header_item = len(self.t)
                            else:
                                yield from self.drain()
                        elif len(self.t) >= WINDOW or self.chars > 2**20:
                            self.cut = True
                        else:
                            self.complete = len(self.t)
                    elif (
                        not self.skip
                        and len(self.t) >= WINDOW
                        and self.unit
                        and not self.header
                        and i + 1 < len(tokens)
                        and tokens[i + 1] not in ("else", ":")
                    ):
                        yield from self.continue_block()
            if not self.skip and (len(self.t) > HARD or self.chars > 8 * 1024 * 1024):
                # Preserve complete siblings before discarding the oversized statement.
                if 0 < self.complete < len(self.t):
                    start = self.l[self.complete]
                    self.t, self.l = self.t[: self.complete], self.l[: self.complete]
                    yield from self.drain()
                else:
                    start = self.l[0]
                self.stream.warn(
                    "unsplittable HDL region starting line %d exceeds window at %d; skipped until safe boundary"
                    % (start, ln)
                )
                self.t, self.l = [], []
                self.complete = self.chars = 0
                # The semicolon itself can be the first token over budget.
                self.skip = bool(self.stack or self.parens or (w != ";" and w not in END))
            self.prev = w

    def finish(self):
        if self.t and not self.skip:
            yield from self.drain(True)
        if self.unit:
            self.stream.warn("unclosed %s %s from line %d" % (self.unit, self.name, self.first))
            yield self.unit, "", self.name, "", "incomplete", self.first, self.stream.lines


def extract(stream, mode):
    is_header = stream.path.suffix.lower() in HEADERS
    if mode == "units" and not is_header:
        yield from locations(stream)
        return
    section = Sections(stream, mode, is_header)
    for text, line, rows in cleaned(stream, False, stream.warn):
        yield from rows
        tokens, lines = lex_sv.tokenize(text)
        yield from section.tokens(tokens, lines, line)
    yield from section.finish()
