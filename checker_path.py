"""Lexical context for stop candidates in already sampled, masked SystemVerilog."""

import re


_NAME = rb"[a-zA-Z_][a-zA-Z0-9_$]{0,127}"
# Only direct task calls. Do not try to bind classes, generate scopes or macros.
_TASK = re.compile(
    rb"(?<![\w$\x60.\\])(?:task\s+(?:(?:automatic|static)\s+)?("
    + _NAME + rb")\s*(?=[(;])|endtask\b)"
)
_CHECK = re.compile(
    rb"(?<![\w$\x60.\\])(\$(?:fatal|error|stop)|\x60uvm_(?:fatal|error)(?:_context)?"
    rb"|uvm_report_(?:fatal|error)|assert)(?=\s*[(;]|\s+property\b)"
)
_LABEL = re.compile(rb"(?<![\w$])(" + _NAME + rb")\s*:\s*$")
_GUARD = re.compile(rb"(?<![\w$\x60.\\])(?:if|assert(?:\s+property)?)\s*\(")
_BEGIN = re.compile(rb"\s*(else\b\s*)?(?:begin\b\s*(?::\s*" + _NAME + rb"\s*)?)?")
_LEFT = re.compile(rb"[\w$\x60.:\\]")
_DECL = re.compile(rb"\b(?:task|function)\s+(?:(?:automatic|static)\s+)?$")
_PARENS = re.compile(rb"[()]")
_SEMI = re.compile(rb"\s*;")
_READ = re.compile(
    rb"(?<![\w$\x60.\\])((?:[a-zA-Z_][a-zA-Z0-9_$]{0,80}_)?(?:read|rd)(?:_\w+)?)"
    rb"\s*\(([^;()]{1,144})\)\s*;", re.I
)


def excerpt(raw, limit):
    s = " ".join(raw.decode("utf-8", "replace").split())
    return s if len(s) <= limit else s[:limit - 1] + "…"


def macro(code, pos):
    start = code.rfind(b"\n", 0, pos) + 1
    return (b"\x60define" in code[start:pos]
            or code[max(0, start - 3):start].endswith((b"\\\n", b"\\\r\n")))


def _close(code, start, stop):
    depth = 0
    for mark in _PARENS.finditer(code, start, stop):
        depth += 1 if mark[0] == b"(" else -1
        if depth == 0:
            return mark.end()
    return None


def _guard(code, pos, line):
    """Only a direct lexical guard. An unrelated older if must not qualify the stop."""
    start = max(0, pos - 768)
    before = code[start:pos].rsplit(b";", 1)[-1]
    found = list(_GUARD.finditer(before))
    if not found:
        return {}
    guard = found[-1]
    end = _close(before, guard.end() - 1, len(before))
    if not end:
        return {}
    tail = _BEGIN.fullmatch(before[end:])
    if not tail:
        return {}
    assertion = guard[0].startswith(b"assert")
    # An ordinary if-else has an intervening statement. Do not guess its association.
    if not assertion and tail[1]:
        return {}
    mode = ("assert_fail" if tail[1] else "assert_pass") if assertion else "if_true"
    check = before[guard.start():end]
    result = dict(condition_line=line - before.count(b"\n", guard.start()),
                  condition=excerpt(check, 240), gate=mode)
    # Lexical overlap only. A task declaration is needed to verify direction.
    at = pos - len(before) + guard.start()
    prev = code[max(0, at - 640):at].rsplit(b"endtask", 1)[-1].rsplit(b"task ", 1)[-1]
    args = set(re.findall(_NAME, check))
    reads = []
    for read in _READ.finditer(prev):
        if any(token.strip() in args for token in read[2].split(b",")):
            reads.append(dict(line=result["condition_line"] - prev.count(b"\n", read.start()),
                              text=excerpt(read[0], 98)))
    if reads:
        result["read_candidates"] = reads[-3:]
    return result


def possible(raw):
    return any(x in raw for x in (
        b"$fatal", b"$error", b"$stop", b"\x60uvm_", b"uvm_report_", b"assert"
    ))


def _tasks(code):
    for m in _TASK.finditer(code):
        if not macro(code, m.start()) and not re.search(
            rb"\b(?:extern|pure\s+virtual)\s*$", code[max(0, m.start() - 64):m.start()]
        ):
            yield m


def sites(path, raw, code, count, reported):
    """Yield complete calls and standalone assertions, retaining exact lines."""
    tasks = _tasks(code)
    ahead = next(tasks, None)
    enclosing = None
    line, prev = 1, 0
    for i, call in enumerate(_CHECK.finditer(code)):
        # A reported location can be after a long run of generated checks.
        if i >= count and not reported:
            break
        pos = call.start()
        line += code.count(b"\n", prev, pos)
        prev = pos
        if i >= count:
            if line > max(reported):
                break
            if line not in reported:
                continue
        if macro(code, pos):
            continue
        while ahead and ahead.start() < pos:
            enclosing = ahead if ahead[1] else None
            ahead = next(tasks, None)
        name = call[1]
        stop = min(len(code), pos + 768)
        first = code.find(b"(", pos, stop)
        semi = code.find(b";", pos, stop)
        guard = {}
        if first >= 0 and (semi < 0 or first < semi):
            end = _close(code, first, stop)
            if not end:
                continue
            if name == b"assert":
                if not _SEMI.match(code, end, stop):
                    continue  # The explicit action, if present, is a separate site.
                guard = dict(condition_line=line, condition=excerpt(code[pos:end], 240),
                             gate="assert_fail")
            elif not name.startswith(b"\x60") and semi < 0:
                continue
        elif semi >= 0 and name.startswith(b"$"):
            end = semi
        else:
            continue
        item = dict(file=path, line=line, call=name.decode("ascii"), text=excerpt(raw[pos:end], 160))
        if enclosing:
            item["scope"] = enclosing[1].decode("ascii")
        item.update(guard or _guard(code, pos, line))
        if item.get("gate", "").startswith("assert"):
            start = pos if guard else code.rfind(b"assert", max(0, pos - 768), pos)
            label = _LABEL.search(code[max(0, start - 160):start])
            if label:
                item["label"] = label[1].decode("ascii")
        yield item


def callers(sources, name, score):
    """Sample unqualified calls. Keep two useful witnesses, with no binding claim."""
    token = name.encode("ascii")
    found = []
    seen = 0
    for path, raw, code in sources:
        if code is None:
            if token not in raw:
                continue
            import debug_stimulus
            code = debug_stimulus.clean(raw)
        cursor = 0
        while seen < 96:
            pos = code.find(token, cursor)
            if pos < 0:
                break
            cursor = pos + len(token)
            seen += 1
            if pos and _LEFT.fullmatch(code[pos - 1:pos]):
                continue
            open_paren = re.match(rb"\s*\(", code[cursor:cursor + 64])
            if not open_paren or _DECL.search(code[max(0, pos - 96):pos]) or macro(code, pos):
                continue
            end = _close(code, cursor + open_paren.end() - 1, min(pos + 512, len(code)))
            if not end or not _SEMI.match(code, end):
                continue
            item = dict(file=path, line=code.count(b"\n", 0, pos) + 1,
                        text=excerpt(raw[pos:end], 132))
            found.append((score(item["text"]), item))
    found.sort(key=lambda pair: -pair[0])
    return [row for _, row in found[:2]]
