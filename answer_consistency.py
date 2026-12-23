"""Extra checks for explicit claims embedded in prose and physical-line tables."""

import json
import re
from collections import Counter
from decimal import Decimal

import answer_numbers
import draft_bits
import draft_numbers
import table_review as table

_FLAGS = re.ASCII | re.I
_DOUBT = re.compile(
    r"不|未|非|误|错|否|若|假|示范|举例|比如|例[子如]|反例|例[:：]|只要|除非|当(?!前)|倘|否则|"
    r"或|疑|约|推演|猜|预[期估]|将|拟|准备|待定|下一|条件|如(?!下)|则|只有|要是|一旦|示意|[?？≈]|"
    r"\b(?:unless|expected|case|examples?|hypothetical|assuming|either|would|should|or)\b",
    _FLAGS,
)
_LEAD = re.compile(r"[\u4e00-\u9fff ]{1,48}(?:[A-Za-z_][A-Za-z_0-9]{0,63} *)?[：:=]? *")
_VALUE_LEAD = re.compile(
    rf"(?:{table._NAME} +)?(?:{table._NAME} *= *{table._WORD} +){{0,15}}"
    rf"(?:[\u4e00-\u9fff ]{{1,48}}(?:{table._NAME})?|{table._NAME})"
    rf" *= *{table._WORD} *[:：] *",
    _FLAGS,
)
_THRESHOLD = re.compile(
    rf" *(?:≥|≤|>=|<=) *(?:{table._NAME}|{table._WORD})(?: *(?:发生|触发|产生)?进[位帧行页段块])?$",
    _FLAGS,
)
# A different assignment can name a faulty operand. It does not negate a preceding sum.
_UPDATE = re.compile(rf"[,，] *{table._NAME} *[+*/&|-]?= *错误的? *{table._NAME} *(?=[,，。；;]|$)")
_HEX_CORRECTION = re.compile(r"[,，] *应为 *0x[0-9a-f](?:_?[0-9a-f])* *(?=[,，。；;]|$)", _FLAGS)
_BITMAP = re.compile(
    rf"(?:(?:沿后|更新后|此时|最终|实际|当前|读回|观察到) *)?"
    rf"(?:(?:(?:[a-z_][a-z0-9_]{{0,62}}_)?(?:busy|bitmap|mask)|"
    rf"(?:忙|占用|状态|错误)?位图|掩码) *(?:更新后|沿后)? *(?:为|是|=|:|：|从|由)? *)?"
    rf"(?:(?:{table._WORD}) *(?:→|->|变为|变成|更新为|降为) *)?"
    rf"(?P<value>{table._WORD}) *(?P<sep>[，,(中]|的| +) *"
    rf"(?:(?:其中|即) *)?(?P<subject>bit *[0-9]{{1,3}}|位图|掩码) *"
    rf"(?:已经|已被|被|已|仍然|仍|保持)? *(?P<state>清零|清除|置零|置位|[为是=置] *[01]) *\)?",
    _FLAGS,
)
_REF = r"(?:L *([1-9][0-9]{0,15})|第 *([1-9][0-9]{0,15}) *行)"
_LOG = re.compile(rf"(?:日志(?:行)? *)?{_REF}(?: *[:：，,] *| +|(?=[\u4e00-\u9fff]))(.*)", _FLAGS)
_OTHER_REF = re.compile(rf"(?<![a-z_0-9]){_REF}", _FLAGS)
_STAMP = re.compile(rf"{table._STAMP.pattern} *(?:->|[-~～–—至→…]|\.\.\.) *{table._STAMP.pattern}")
_CITED = re.compile(
    rf"(?:日志(?:行)? *)?(?P<refs>{_REF}(?: *[-~～–—至/、，,→] *{table._REF}){{0,31}})"
    rf"(?: *[:：，,] *| +|(?=[\u4e00-\u9fff]))(?P<body>.*)", _FLAGS,
)
_FIELD_NAME = re.compile(rf"(?<![\w.])({table._NAME}) *[=:：为]", _FLAGS)
_FIELD_END = re.compile(
    rf" +{table._NAME} *[=:：为]|[)）]? *(?:$|[,，、](?! *[0-9])|[；;。]|[（(][\u4e00-\u9fff]|"
    rf"[—–]{{1,2}} *[\u4e00-\u9fff]|(?!加|减|乘|除|[左右]移|到|至|等于|变为)[\u4e00-\u9fff])",
    _FLAGS,
)
_EVENT = re.compile(
    rf"(?<![\w.])({table._NAME})(?: *[:：] *| +)"
    rf"(?=pre\b|post\b|沿[前后]|{table._NAME} *[=:：为])", _FLAGS,
)
_FIELD_DOUBT = re.compile(
    r"…|\.\.|→|->|=>|≠|!=|[?？]|反证|避免|禁止|排除|勿|别写|对比|改为|应[是当该]|"
    r"没有|目标值|调整为|修正|本该|改成|更新为|替换为|改写|从未|尚无|原本|预设|简写|缩写|"
    r"\b(?:no|neither|nor|instead|invalid|exclude|ignore|avoid|without|would|could|may)\b|n['’]t\b",
    _FLAGS,
)
_EXPECTATION = re.compile(
    r"[(（] *应为 *0x[0-9a-f](?:_?[0-9a-f])*(?: */ *0x[0-9a-f](?:_?[0-9a-f])*)* *[)）]",
    _FLAGS,
)


def _doubt(text):
    text = text.replace("错误位图", "位图")
    return (draft_numbers._AMBIGUOUS.search(text) or table._IGNORE.search(text)
            or _DOUBT.search(text))


def _context(cells):
    return [_UPDATE.sub("", " ".join(cell.split())).replace(r"\|", "|") for _, cell in cells]


def _formulas(draft):
    """Require a whole Chinese clause and a complete bounded integer expression."""
    for n, text in draft_numbers._claims(draft):
        if not re.search(r"[+*×−-]|<<|>>", text) or _doubt(text):
            continue
        plain = text.translate(draft_numbers._DECORATION)
        prefix = _VALUE_LEAD.match(plain) or _LEAD.match(plain)
        bound = _THRESHOLD.search(plain)
        if (not prefix and not bound) or draft_numbers._math(text) is not None:
            continue
        try:
            draft_bits._check(text, None)
            continue  # Existing standalone bit checks own this claim.
        except ValueError:
            pass
        # In "sum = 66 ≥ limit" verify the sum only. The threshold is unknown.
        body = plain[(prefix.end() if prefix else 0):(bound.start() if bound else None)]
        body = re.sub(r"(?: *(?:字节|个周期|拍|项|条|个|位)| +B)$", "", body)
        claim = draft_bits._CLAIM.fullmatch(body)
        if (not claim or (bound and claim[2] != "=") or not re.search(r"[+*-]|<<|>>", claim[1])
                or "[" in claim[1] or "^" in claim[1]):
            continue
        try:
            value = draft_bits._compute(claim[1], claim[2])
            expected = draft_bits._literal(claim[3])
        except ValueError:
            yield n, None
            continue
        shift = "<<" in claim[1] or ">>" in claim[1]
        fmt = hex if shift else str
        yield n, {} if value == expected else dict(
            kind="bitwise" if shift else "arithmetic", actual=fmt(value),
            claimed=fmt(expected), quote=text[:100],
        )


def _bitmap(text, embedded):
    if not embedded and answer_numbers._evaluate(text) is not None:
        return
    match = _BITMAP.fullmatch(text.translate(draft_numbers._DECORATION))
    if not match or (match["sep"] == "(") != text.endswith((")", "）")):
        return
    value = table._unsigned(match["value"])
    bit = re.search(r"[0-9]+", match["subject"])
    if value is None or (bit and int(bit[0]) > 255):
        yield None
        return
    claimed = int(match["state"].endswith(("位", "1")))
    if not bit and claimed:
        return  # "Bitmap set" need not mean that every bit is one.
    actual = (value >> int(bit[0])) & 1 if bit else value
    issue = dict(kind="bitmap", value=hex(value), claimed=claimed,
                 actual=actual if bit else hex(actual), quote=text[:100])
    if bit:
        issue["bit"] = int(bit[0])
    yield {} if actual == claimed else issue


def _embedded(text):
    """Extract whole literals in prose without mistaking an expression prefix for a value."""
    for match in table._ASSIGN.finditer(text):
        start = match.start()
        if start and not re.fullmatch(r"[\s:：,，；;、（(\u4e00-\u9fff]", text[start-1]):
            continue
        # In "start + step = 12", 12 is the sum, not a sample of step.
        # Ignore whitespace around operators as well as Markdown decoration.
        pos = start
        while pos and text[pos - 1].isspace():
            pos -= 1
        if pos and text[pos - 1] in "+-−*/%×÷&|^~!=<>":
            continue
        if _FIELD_END.match(text, match.end()):
            yield match.groups()


def _fields(parts, records, structured=False):
    """Resolve each field on one physical record. Never prefer a row by its value."""
    text = "；".join(cell for _, cell in parts)
    if ("0x" not in text.lower() or _OTHER_REF.search(text) or _FIELD_DOUBT.search(text)
            or _doubt(text)):
        return
    # Missing or malformed rows cannot be used as evidence that a field occurs only once.
    if not all(r and r.fields for r in records):
        records = []
    if structured:
        records = table._context_records(records, parts)
    phases = {table._PHASE[p.lower()] for p in table._PHASE_WORD.findall(text)}
    phases.update(table._PHASE[k.lower()] for k, _ in parts if k.lower() in table._PHASE)
    candidates = table._phase_records(records, phases)
    events = {e for e in _EVENT.findall(text) if e.lower() not in table._PHASE}
    if events:
        candidates = [r for r in candidates if events == {r.event}]
    event = records[0].event if len(records) == 1 else None
    names = Counter(_FIELD_NAME.findall(text))
    claims = []
    for label, cell in parts:
        direct = table._values(label, cell, None, event) if structured else []
        if direct and table._unsigned(cell) is not None:
            names[direct[0][0]] += 1
        for name, token in direct or _embedded(cell):
            if not token.lower().startswith("0x"):
                continue
            # Complete cells belong to table_review unless it could not select one source.
            if direct and (len(records) <= 1 or all(name in r.fields for r in records)):
                continue
            claims.append((name, token))
    for name, token in claims:
        found = [r for r in candidates if name in r.fields]
        raw = found[0].fields[name] if len(found) == 1 else None
        actual, claimed = table._unsigned(raw), table._unsigned(token)
        if names[name] != 1 or actual is None or claimed is None:
            yield None
        else:
            yield {} if actual == claimed else table._field_issue([found[0].line], name, raw, token)


def _range(stamps, refs, records):
    """Check the final endpoint only after anchoring the first at the first cited line."""
    if len(stamps) != 1 or len(refs) < 2 or refs != sorted(set(refs)):
        return
    unit, col, text = stamps[0]
    span = _STAMP.fullmatch(" ".join(text.split()))
    if not span:
        return
    first, a, last, b = span.groups()
    if (not records or not all(records) or len({r.unit for r in records}) != 1
            or (unit and (a or unit, b or unit) != (unit, unit))
            or (a and not b and not unit)
            or not records[0].unit or not (unit or b)
            or any(Decimal(x.stamp) > Decimal(y.stamp) for x, y in zip(records, records[1:]))):
        yield None
        return
    source = records[0].unit
    start, end = a or b or unit or source, b or unit or source

    def exact(value, label):
        return answer_numbers._convert(value, table._POWERS.get(label, 0) - table._POWERS.get(source, 0))

    if exact(first, start) != exact(records[0].stamp, source):
        yield None
        return
    yield {} if exact(last, end) == exact(records[-1].stamp, source) else dict(
        kind="range_end", column=col, log_lines=[refs[-1]],
        claimed=last + end, actual=records[-1].stamp + source,
    )


def _table(header, cells, lookup, structured=True):
    citations, stamps, others = [], [], []
    for label, (col, cell) in zip(header, cells):
        key = label.replace(" ", "")
        if table._LINE.fullmatch(key) or (key.lower() in table._CITATION and re.match(r"[Ll#第]", cell)):
            citations.append(table._references(cell))
        elif (match := table._TIME.fullmatch(key)):
            stamps.append((next((u for u in match.groups() if u), ""), col, cell))
        else:
            others.append((label, _EXPECTATION.sub(" ", " ".join(cell.split())).strip()))
    if len(citations) != 1 or not citations[0]:
        return
    refs = citations[0]
    records = [lookup(r) for r in refs]
    yield from _range(stamps, refs, records)
    if len(set(refs)) != len(refs):
        return
    if stamps and all(records) and len(records) > 1:
        # A single precise time can select one record. Never zip parallel lists.
        if len(stamps) != 1:
            return
        if table._STAMP.fullmatch(stamps[0][2]):
            counts = Counter()
            records, _ = table._times(stamps, records, counts)
            if not counts["matched"]:
                records = []
        elif not _STAMP.fullmatch(stamps[0][2]):
            return
    yield from _fields(others, records, structured)


def _claims(draft, rows):
    raw = {}
    for r in rows:
        n = r["line"]
        invalid = n in raw or any(r.get(k) for k in ("weak_time_field", "clipped", "unterminated"))
        raw[n] = None if invalid else r
    cache = {}

    def lookup(n):
        if n not in cache:
            cache[n] = table._record(raw[n]) if raw.get(n) else None
        return cache[n]

    lines = [""] * len(draft.splitlines())
    excluded = False
    for n, line in draft_bits._lines(draft):
        if not line:
            excluded = False
        elif _doubt(line) and (line.endswith((":", "：")) or line.startswith("#")):
            excluded = True
        elif not excluded and not line.count("`") % 2:
            lines[n - 1] = line
    # Resolve the table layout before skipping individual speculative rows.
    tabular = set()
    for n, header, cells in table._cited_tables("\n".join(lines), lookup, draft):
        tabular.add(n)
        lines[n - 1] = ""
        if not cells or len(cells) != len(header):
            continue
        # Treat proposed repairs as a separate column or suffix. A prediction
        # must neither contradict the faulty capture nor hide its actual value.
        columns = [(label, (col, table._observed(cell))) for label, (col, cell) in zip(header, cells)
                   if not table._REPAIR_MARK.search(label)]
        if not columns:
            continue
        header, cells = zip(*columns)
        if any(_doubt(t) for t in header):
            continue
        context = _context(cells)
        # A local hex correction does not qualify the physical timestamp.
        if any(_doubt(_HEX_CORRECTION.sub("", _EXPECTATION.sub(" ", t))) for t in context):
            continue
        for issue in _table(header, cells, lookup):
            yield n, issue
        if not any(_doubt(t) for t in context):
            lines[n - 1] = "；".join(context)
    for n, line in enumerate(lines, 1):
        if n not in tabular and line.startswith("|") and line.endswith("|"):
            # A copied row must explicitly mark its first cell as a log reference.
            cells = [(col, table._observed(cell)) for col, cell in table._cells(line)]
            if (cells and re.match(r"[Ll第]", cells[0][1])
                    and not _doubt(_EXPECTATION.sub(" ", "；".join(_context(cells))))):
                tabular.add(n)
                header = ["日志行"] + ["事件"] * (len(cells) - 1)
                for issue in _table(header, cells, lookup, structured=False):
                    yield n, issue
            line = lines[n - 1] = "；".join(_context(cells))
        elif n not in tabular:
            line = lines[n - 1] = table._observed(line)
        if _doubt(line):
            lines[n - 1] = ""
    yield from _formulas("\n".join(lines))
    for n, line in enumerate(lines, 1):
        line = re.sub(r"^[-*+] +", "", line)
        for part in answer_numbers._END.split(line):
            text = " ".join(part.replace("`", " ").replace("**", " ").split())
            if not text or len(text) > 768:
                continue
            log = _LOG.fullmatch(text)
            if re.search(r"bit|位图|掩码", text, _FLAGS):
                for issue in _bitmap(log[3] if log else text, log is not None or n in tabular):
                    yield n, issue
            cited = _CITED.fullmatch(text) if n not in tabular else None
            if cited:
                refs = table._references(cited["refs"])
                if refs and len(set(refs)) == len(refs):
                    for issue in _fields([("事件", cited["body"])], [lookup(r) for r in refs]):
                        yield n, issue


def check(draft, rows=()):
    """Return additional checks only. Omitted or unsupported claims are never proof."""
    if type(draft) is not str or not 1 <= len(draft) <= 4096 or not draft.strip():
        raise ValueError("Expected a non-empty answer draft of at most 4096 characters")
    counts = Counter()
    issues = []
    for line, issue in _claims(draft, rows):
        if issue is None:
            counts["unchecked"] += 1
        elif issue:
            issues.append(dict(line=line, **issue))
        else:
            counts["matched"] += 1
    status = "consistent_on_checked_claims" if counts["matched"] else "inconclusive"
    report = dict(
        status="contradicted" if issues else status, checked=counts["matched"] + len(issues),
        matched=counts["matched"], unchecked=counts["unchecked"], issues=[], omitted_issues=len(issues),
        scope="Additional explicit unsigned formulas, bitmap states (LSB=0), cited hex fields "
              "and anchored range ends only. No inferred HDL width, transfer or causality.",
    )
    # Keep the first example of each kind before adding repeated examples.
    examples = {}
    for item in issues:
        examples.setdefault(item["kind"], item)
    for item in sorted(issues, key=lambda issue: issue is not examples[issue["kind"]]):
        if len(report["issues"]) >= 6:
            break
        report["issues"].append(item)
        if len(json.dumps(report)) > 2048:
            report["issues"].pop()
        else:
            report["omitted_issues"] -= 1
    return report
