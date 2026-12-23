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
_OTHER_DECL = re.compile(rb"\b(?:function|task)\b")
_PROTOTYPE = re.compile(rb"\b(?:extern|pure\s+virtual)\s*$")
_SCOPE = re.compile(rb"\b(?:end)?(?:module|interface|package|program|class|checker)\b")
_CONDITIONAL = re.compile(rb"\x60(ifdef|ifndef|elsif|else|endif)\b")
_FORMAL = re.compile(
    rb"\s*(?:input\s+)?(?:(?:var\s+)?(?:bit|logic|reg|byte|shortint|int|longint|integer|"
    rb"time|string|real|shortreal|realtime)(?![\w$])(?:\s+(?:un)?signed(?![\w$]))?\s*)?"
    rb"(?:\[[^][]+\]\s*)*(" + _NAME + rb")\s*(?:=(?!=)(.*))?", re.S)
_NAMED = re.compile(rb"\.\s*(" + _NAME + rb")\s*\(")
_BLOCK_START = re.compile(rb"(?<![\w$])begin(?![\w$])\s*(?::\s*" + _NAME + rb")?")
_SETUP = re.compile(
    rb"(?:" + _NAME + rb"\s*\.\s*)*(" + _NAME + rb")\s*(?:=(?!=)(.*)|\((.*)\))", re.S
)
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
        if not macro(code, m.start()) and not _PROTOTYPE.search(
            code, max(0, m.start() - 64), m.start()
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
            if enclosing:
                task_line = line - code.count(b"\n", enclosing.start(), pos)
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
            item["task_line"] = task_line
        item.update(guard or _guard(code, pos, line))
        if item.get("gate", "").startswith("assert"):
            start = pos if guard else code.rfind(b"assert", max(0, pos - 768), pos)
            label = _LABEL.search(code[max(0, start - 160):start])
            if label:
                item["label"] = label[1].decode("ascii")
        yield item


def _arguments(raw):
    """Split bounded argument lists. Mask strings for syntax but keep their exact contents."""
    from debug_stimulus import _NO_CODE

    if len(raw) > 1024:
        return
    clean = _NO_CODE.sub(lambda m: m[0] if m[0].startswith(b'"') else b" ", raw)
    code = _NO_CODE.sub(lambda m: b"#" * len(m[0]), clean)
    if not code.strip():
        return []
    if b"\\" in code or b";" in code or b"\x60" in code:
        return
    parts, stack, start = [], [], 0
    closes = dict(zip(b"([{", b")]}"))
    for i, ch in enumerate(code):
        if ch in closes:
            stack.append(closes[ch])
        elif ch in closes.values():
            if not stack or stack.pop() != ch:
                return
        elif ch == ord(",") and not stack:
            parts.append((clean[start:i].strip(), code[start:i].strip()))
            start = i + 1
    if not stack and len(parts) < 12:
        return parts + [(clean[start:].strip(), code[start:].strip())]


def _formals(header):
    formals = {}
    args = _arguments(header)
    if args is None:
        return
    for text, masked in args:
        m = _FORMAL.fullmatch(masked)
        if not m or m[1] in formals or m[1] in (b"input", b"output", b"inout", b"ref"):
            return
        default = text[m.start(2):].strip() if m[2] is not None else None
        if default == b"":
            return
        formals[m[1]] = default
    return formals


def _bind(formals, actual):
    """Lexical input expressions only. Reject the entire mapping on any ambiguity."""
    args = _arguments(actual)
    if not formals or args is None or len(args) > len(formals):
        return
    named, assigned = False, {}
    for key, (text, masked) in zip(formals, args):
        if masked.startswith(b"."):
            named = True
            m = _NAMED.match(masked)
            if not m or _close(masked, m.end() - 1, len(masked)) != len(masked):
                return
            key, text = m[1], text[m.end():-1].strip()
        elif named:
            return
        if key not in formals or key in assigned:
            return
        assigned[key] = text
    values, defaults = {}, []
    for key, default in formals.items():
        name = key.decode("ascii")
        value = assigned.get(key)
        if not value:
            defaults.append(name)
            value = default
        if not value or len(value) > 120:
            return
        values[name] = value.decode("utf8", "replace")
    if sum(len(k) + len(v) for k, v in values.items()) <= 300:
        return dict(arguments=values, defaulted=defaults)


def _setup(raw, code, pos, boundary, token, origin, resolve):
    """Nearest first. Never cross a block, directive, guard or previous check."""
    start = max(0, pos - 768)
    parts = code[start:boundary].rsplit(b";", 8)
    if start or len(parts) > 8:
        parts = parts[1:]  # The first statement may be clipped.
    for part in reversed(parts):
        start = boundary - len(part)
        boundary = start - 1
        blocks = _BLOCK_START.split(part)
        body = blocks[-1].strip()
        match = _SETUP.fullmatch(body)
        offset = start + len(part.rstrip()) - len(body)
        if (not match or match[1] == token or b"\x60" in part or b"\\" in part
                or macro(code, offset)):
            break
        if match[2] is not None:
            yield match[1].decode(), match[2].strip().decode("ascii", "replace")
        elif match[3].strip():
            signature = resolve(match[1]) if not match.start(1) else None
            if not signature or signature[:2] != origin or pos not in signature[3]:
                break
            actual = raw[offset + match.start(3):offset + match.end(3)]
            binding = _bind(signature[2], actual)
            if not binding:
                break
            yield from binding["arguments"].items()
        if len(blocks) > 1:
            break


def _local_scope(code, pos):
    start = 0
    for mark in _SCOPE.finditer(code):
        if mark.start() > pos:
            return range(start, mark.start())
        start = mark.end()
    return range(start, len(code))


def _scan(sources, token, declaration=None):
    """Use the same occurrence bound and branch identity for all declarations."""
    found = []
    declarations = []
    seen = 0
    for index, (path, raw, code) in enumerate(sources):
        if seen >= 96:
            break
        if token not in raw:
            continue
        if code is None:
            import debug_stimulus
            code = debug_stimulus.clean(raw)
            sources[index] = (path, raw, code)
        cursor = 0
        directives = _CONDITIONAL.finditer(code)
        directive = next(directives, None)
        branch, uncertain = [], False
        while seen < 96:
            pos = code.find(token, cursor)
            if pos < 0:
                break
            cursor = pos + len(token)
            seen += 1
            if (pos and re.match(rb"[\w$]", code[pos - 1:pos])) or re.match(rb"[\w$]", code[cursor:cursor + 1]):
                continue
            # Compare branch identity without trying to evaluate macro definitions.
            while not uncertain and directive and directive.start() < pos:
                if directive[1] in (b"ifdef", b"ifndef"):
                    branch.append(directive.start())
                    uncertain = len(branch) > 24
                elif not branch:
                    uncertain = True
                elif directive[1] == b"endif":
                    branch.pop()
                else:
                    branch[-1] = directive.start()
                directive = next(directives, None)
            context = (path, tuple(branch)) if branch else ()
            start = max(0, pos - 1024)
            boundary = code.rfind(b";", start, pos)
            if boundary < 0 and start:
                # The beginning of a possible typed declaration lies outside the window.
                declarations.append(None)
                continue
            before = code[boundary + 1:pos]
            open_paren = re.match(rb"\s*\(", code[cursor:cursor + 64])
            if _OTHER_DECL.search(before):
                declarations.append(None)
                decl = _DECL.search(before)
                if (not decl or not decl[0].startswith(b"task") or not open_paren or uncertain
                        or macro(code, pos) or _PROTOTYPE.search(before, 0, decl.start())):
                    continue
                line = code.count(b"\n", 0, boundary + 1 + decl.start()) + 1
                if declaration and declaration != (path, line):
                    continue
                begin = cursor + open_paren.end() - 1
                end = _close(code, begin, begin + 1026)
                if end and _SEMI.match(code, end, end + 64):
                    declarations[-1] = path, context, raw[begin + 1:end - 1], code, pos
                continue
            if declaration is None:
                continue  # Only a setup declaration was requested.
            if (not open_paren or macro(code, pos) or (pos and _LEFT.fullmatch(code[pos - 1:pos]))
                    or before.rstrip().endswith((b".", b"::"))):
                continue
            begin = cursor + open_paren.end() - 1
            end = _close(code, begin, min(pos + 1024, len(code)))
            if not end or not _SEMI.match(code, end, end + 64):
                continue
            item = dict(file=path, line=code.count(b"\n", 0, pos) + 1,
                        text=excerpt(raw[pos:end], 132))
            previous = (raw, code, pos, boundary) if boundary >= 0 and not before.strip() else None
            found.append((code[pos:end], item, raw[begin + 1:end - 1],
                          None if uncertain else context, previous))
    # A late declaration or conditional can invalidate every earlier binding.
    header = declarations[0] if seen < 96 and len(declarations) == 1 else None
    if header:
        path, context, text, code, pos = header
        scope = _local_scope(code, pos) if declaration is None else None
        header = path, context, _formals(text), scope
    return header, found


def callers(sources, name, score, *, declaration, rank_fields=None):
    """Sample unqualified calls. Keep two useful witnesses, with no binding claim."""
    sources = list(sources)
    token = name.encode("ascii")
    header, found = _scan(sources, token, declaration)
    formals = header[2] if header else None
    if not rank_fields or formals is None:
        # Preserve textual labels for searches without structured field evidence.
        found.sort(key=lambda pair: -score(pair[1]["text"]))
        found = found[:2]
    cache = {}

    def resolve(helper):
        # Bound extra searches of sampled bytes, including unresolved names.
        if helper not in cache and len(cache) < 4:
            cache[helper] = _scan(sources, helper)[0]
        return cache.get(helper)

    rows = []
    for masked, row, actual, context, previous in found:
        weak = score(excerpt(masked, 1024)) if rank_fields and formals is not None else 0
        strength = (0, 0, 0)
        if formals is not None and header[1] == context:
            if formals:
                row.update(_bind(formals, actual) or {})
            complete = "arguments" in row or (not formals and _arguments(actual) == [])
            if rank_fields and len(found) > 1 and complete:
                origin = row["file"], context
                nearby = _setup(*previous, token, origin, resolve) if previous else ()
                strength = rank_fields(row.get("arguments", {}), nearby)
        rows.append(((strength, weak), row))
    rows.sort(key=lambda pair: pair[0], reverse=True)
    return [row for _, row in rows[:2]]
