"""Static Ruby/Perl source hints. No subprocesses, imports from the project or eval.

File directions are lexical hints at the call site. Never resolve interpolation,
open a mentioned file, or assume that a generator actually ran.
"""

import re


_RUBY = re.compile(
    r"^(?:(?:private|protected|public)\s+)?(module|class|def)\s+"
    r"(?:self\.)?([\w:]+[!?=]?)"
)
_PERL = re.compile(r"^(package|sub)\s+([\w:]+)")
_IMPORT = {
    "ruby": re.compile(r"(?<![\w.])(require_relative|require|load)\b"),
    "perl": re.compile(r"(?<![\w$])(use|require|do)\b"),
}
_IO = {
    "ruby": re.compile(
        r"(?<![\w.])(?:(?:File|IO)\.(open|new|readlines|read|binread|foreach|write|binwrite)|open)\b"
    ),
    "perl": re.compile(r"(?<![\w$])(open|read_file|write_file|slurp|spew)\b"),
}
_ARG = re.compile(r"""\s*(?:\(\s*)?(?:'([^']+)'|"([^"]+)"|([\w:$]+))""")
_CALL = re.compile(r"(?<![\w$])(system|exec|spawn)\b")
_COMMAND = re.compile(
    r"""\s*(?:(?:[^\s,'"]*/)?(?:ruby|perl)(?:\.exe)?(?:['"]\s*,\s*['"]|\s+))?"""
    r"""([^\s,'";|()]+?\.(?:rb|pl|perl|plx))(?=['",\s;)]|$)""",
    re.I,
)
_CONT = re.compile(r"\b(?:require_relative|require|load|use)\s*$")
_DYNAMIC = re.compile(r"[$@]|#\{|\{[\w:]+\}|%[-+.\d]*[sdi]|[*?]")
_VARIABLE = re.compile(r"[$@]?[\w]+(?:::\w+)*|\$\{\w+\}")
_JOIN = re.compile(r"(?:File\.join|File::Spec->catfile|catfile)\s*\(")
_ASSIGN = re.compile(r"^(?:(?:my|our|local)\s+)?[$@]?\w+\s*=(?!=|>)")
_INTEREST = {
    "ruby": re.compile(
        r"\b(?:module|class|def|if|unless|case|begin|while|until|for|do|end|"
        r"open|require_relative|require|load|system|spawn|exec)\b"
    ),
    "perl": re.compile(
        r"[{}]|\b(?:package|sub|open|use|require|do|system|exec|"
        r"spawn|read_file|write_file|slurp|spew)\b"
    ),
}
_MAX_STATEMENT = 16384
_MAX_LINES = 24
_PATH = re.compile(
    r"(?<![\w./$@{}#%*\\:-])[\w./$@{}#%*\\:-]*"
    r"\.(?:svh?|vh?|svi|f|flist|filelist|erb|rb|pl|pm|inc|tpl|tmpl|tt2?|hex|mem|"
    r"csv|ya?ml|json|vhdl?|tcl|xdc|sdc|xml|h|list|txt)(?![\w.])",
    re.I,
)
_STRING = re.compile(r"""("(?:[^"\\]|\\.)*"?|'(?:[^'\\]|\\.)*'?|`(?:[^`\\]|\\.)*`?)|#""")
_OPEN_BLOCK = re.compile(r"^(?:if|unless|case|begin|until|while|for)\b|\bdo\s*(?:\|[^|]*\|)?\s*$")
_HEREDOC = re.compile(r"""<<[-~]?(?:['"]([\w]+)['"]|([A-Z_]\w*))\s*[;,)]*\s*$""")


def _clean(line):
    """Remove trailing comments, and produce a same-width string-free mask."""
    parts = []
    last = 0
    for m in _STRING.finditer(line):
        if not m[1]:
            line = line[: m.start()]
            break
        parts.extend((line[last : m.start()], " " * len(m[0])))
        last = m.end()
    parts.append(line[last:])
    return line, "".join(parts)


def _args(line, mask, start):
    """Offsets of the first arguments, ignoring commas in strings or nested calls."""
    while start < len(line) and line[start].isspace():
        start += 1
    if line[start : start + 1] == "(":
        start += 1
    depth = 0
    for item in _DELIM.finditer(mask, start):
        n, c = item.start(), item[0]
        if c in "([{":
            depth += 1
        elif c in ")]}" and depth:
            depth -= 1
        elif depth == 0 and c in ",;)]}":
            yield start, n
            if c != ",":
                return
            start = n + 1
    yield start, len(line)


_DELIM = re.compile(r"[][(){};,]")


def _operand(line, mask, lang, allow_join=True):
    """Recognize concatenations but keep identifiers as explicit placeholders."""
    lead = len(line) - len(line.lstrip())
    line, mask = line[lead:], mask[lead:]
    suffix = re.search(r"(?<=\s)(?:or\b|do\b|\|\|)", mask)
    if suffix:
        # Strings are spaces in the mask. Trim just the operator and its tail.
        end = suffix.start()
        line, mask = line[:end], mask[:end]
    join = _JOIN.match(mask) if allow_join else None
    if join:
        parts = []
        for a, b in _args(line, mask, join.end() - 1):
            part, var = _operand(line[a:b], mask[a:b], lang, False)
            if not part:
                return "", True
            parts.append("{" + part + "}" if var and _VARIABLE.fullmatch(part) else part)
        return "/".join(parts), True
    op = "+" if lang == "ruby" else "."
    parts = []
    dynamic = False
    pos = 0
    while pos < len(line):
        end = mask.find(op, pos)
        part = (line[pos:] if end < 0 else line[pos:end]).strip()
        if len(part) >= 2 and part[0] in ('"', "'") and part[0] == part[-1]:
            parts.append(part[1:-1])
        elif _VARIABLE.fullmatch(part):
            dynamic = True
            parts.append(part if pos == 0 and end < 0 else "{" + part + "}")
        else:
            return "", True
        if end < 0:
            break
        pos = end + 1
    path = "".join(parts).lstrip("<> ")
    return path, dynamic or bool(_DYNAMIC.search(path))


def _direction(mode):
    mode = mode.strip().lstrip("\"'").lstrip(":")
    if mode.startswith((">", "w", "a", "+>", "+<", "r+")):
        return "write"
    if not mode or mode.startswith(("<", "r")):
        return "read"
    return "mention"


def _io_paths(line, mask, lang):
    covered = 0
    for m in _IO[lang].finditer(mask):
        if m.start() < covered:
            continue
        args = _args(line, mask, m.end())
        if m[1] == "open" and lang == "perl":
            next(args, None)  # filehandle
            second = next(args, None)
            if not second:
                continue
            third = next(args, None)
            a, b = third or second
            mode = line[second[0] : second[1]].strip().strip("\"'")
            direction = _direction(mode) if third or mode.startswith(("<", ">")) else "read"
        else:
            a, b = next(args)
            if m[1] in ("open", "new", None):
                s, t = next(args, (0, 0))
                direction = _direction(line[s:t])
            else:
                direction = (
                    "write" if m[1] in ("write", "binwrite", "write_file", "spew") else "read"
                )
        covered = b
        path, dynamic = _operand(line[a:b], mask[a:b], lang)
        yield a, b, path, direction, dynamic


def _file_hints(line, mask, lang):
    def literals(start, end, direction=None):
        if line.find(".", start, end) < 0:
            return
        for m in _PATH.finditer(line, start, end):
            hint = "template" if m[0].lower().endswith(".erb") else "mention"
            yield m[0], direction or hint, bool(_DYNAMIC.search(m[0]))

    # Retain a constructed basename even when its use is on a different line.
    assign = _ASSIGN.match(mask)
    if assign and "." in line and ("+" in mask or "." in mask or "catfile" in mask):
        stop = len(line.rstrip().rstrip(";"))
        begin = assign.end()
        if ";" not in mask[begin:stop] and not _IO[lang].search(mask):
            value, dynamic = _operand(line[begin:stop], mask[begin:stop], lang)
            if value and _PATH.fullmatch(value):
                yield value, "template" if value.endswith(".erb") else "mention", dynamic
                return
    # Sweep disjoint path arguments once; the payload of a write may be a read.
    pos = 0
    for a, b, path, direction, dynamic in _io_paths(line, mask, lang):
        yield from literals(pos, a)
        if path:
            yield path, direction, dynamic
        else:
            yield from literals(a, b, direction)
        pos = b
    yield from literals(pos, len(line))


def _physical(text, lang):
    """Filter documentation and comments before grouping adjacent statements."""
    ruby = lang == "ruby"
    comment = False
    heredoc = ""
    for i, match in enumerate(re.finditer(r"[^\n]*(?:\n|\Z)", text), 1):
        raw = match[0].strip()
        if not raw:
            continue
        if heredoc:
            if raw.rstrip(";") == heredoc:
                heredoc = ""
                continue
            line, mask = raw, ""
        else:
            if comment:
                comment = not raw.startswith("=end" if ruby else "=cut")
                continue
            if (ruby and raw.startswith("=begin")) or (not ruby and re.match(r"^=[A-Za-z]", raw)):
                comment = True
                continue
            if raw in ("__END__", "__DATA__"):
                break
            if raw.startswith("#"):
                continue
            # Very long generated payloads are treated only as file mentions.
            if len(raw) > 65536:
                if "." in raw:
                    yield i, raw, ""
                continue
            line, mask = _clean(raw)
            here = _HEREDOC.search(line)
            if here and mask[here.start() :].startswith("<<"):
                heredoc = here[1] or here[2]
        yield i, line, mask


def _statements(text, lang):
    """Join a bounded window only when a recognized operation is incomplete."""
    pending = None
    for j, line, mask in _physical(text, lang):
        i = j
        if not pending and "." not in line and not _INTEREST[lang].search(mask):
            continue
        if pending:
            first, last, prev, old = pending
            pending = None
            if not mask or len(prev) + len(line) > _MAX_STATEMENT or j - first >= _MAX_LINES:
                yield first, last, prev, old
            else:
                i = first
                line = prev + " " + line
                mask = old + " " + mask
        if mask and len(line) < _MAX_STATEMENT and not line.rstrip().endswith(";"):
            unfinished = line.rstrip().endswith((",", "+", ".", "\\")) or mask.count(
                "("
            ) > mask.count(")")
            if (_CONT.search(mask) and _CONT.search(line)) or (
                unfinished
                and (
                    i != j
                    or _IO[lang].search(mask)
                    or _IMPORT[lang].search(mask)
                    or _CALL.search(mask)
                )
            ):
                pending = (i, j, line, mask)
                continue
        yield i, j, line, mask
    if pending:
        yield pending


def extract(text, lang):
    """Yield (kind, scope, name, target, detail, first_line, last_line).

    Scope denotes a containing module/class/package. Block ranges are best
    effort. Unbalanced blocks retain only their declaration line.
    """
    if lang not in _IO:
        raise ValueError("expected ruby or perl")
    ruby = lang == "ruby"
    frames = []
    scope = ""
    depth = 0
    for i, j, line, mask in _statements(text, lang):
        detail = line.strip()[:480]
        decl = (_RUBY if ruby else _PERL).match(mask)
        if decl:
            what, name = decl.groups()
            rec = ("script_def", scope if what != "package" else "", name, what, detail, i)
            before = scope
            if what in ("module", "class"):
                scope = (scope + "::" if scope else "") + name
            elif what == "package":
                scope = name
            if ruby and what == "def" and re.match(r"(?:\s*\([^)]*\))?\s+=\s", mask[decl.end() :]):
                yield rec + (i,)
            elif ruby or "{" in mask or (what == "sub" and ";" not in mask):
                frames.append((depth, before, rec))
            else:
                yield rec + (i,)
        elif ruby and _OPEN_BLOCK.search(mask):
            frames.append((depth, scope, None))
        for dep in _IMPORT[lang].finditer(mask):
            arg = _ARG.match(line, dep.end())
            if arg and arg[3] and _JOIN.match(mask, arg.start(3)):
                a, b = next(_args(line, mask, dep.end()))
                value, dynamic = _operand(line[a:b], mask[a:b], lang)
                if value:
                    yield "script_dep", scope, value, dep[1], "dynamic | " + detail, i, j
            elif arg and (not arg[3] or (not ruby and dep[1] != "do" and not arg[3][0].isdigit())):
                yield "script_dep", scope, arg[1] or arg[2] or arg[3], dep[1], detail, i, j
        for call in _CALL.finditer(mask):
            arg = _ARG.match(line, call.end())
            if arg and not arg[3]:
                cmd = _COMMAND.match(line, arg.start(1 if arg[1] else 2), call.end() + 1024)
                if cmd:
                    name = cmd[1].replace("\\", "/").rsplit("/", 1)[-1]
                    yield "script_call", scope, name, call[1], "possible | " + detail, i, j
        for path, direction, dynamic in _file_hints(line, mask, lang):
            name = path.replace("\\", "/").rsplit("/", 1)[-1]
            if name:
                note = ("dynamic | " if dynamic else "") + path[:480] + " | " + detail
                yield "script_file", scope, name, direction, note[:720], i, j
        if ruby:
            closes = len(re.findall(r"(?:^|;)\s*end\b", mask))
        else:
            depth = max(0, depth + mask.count("{") - mask.count("}"))
            closes = len(frames) if "}" in mask else 0
        while closes and frames and (ruby or depth <= frames[-1][0]):
            _, scope, rec = frames.pop()
            if rec:
                yield rec + (j,)
            closes -= 1
    for _, _, rec in reversed(frames):
        if rec:
            yield rec + (rec[-1],)
