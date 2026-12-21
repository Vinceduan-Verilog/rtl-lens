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
_DESCRIPTION = re.compile(r"^[\u4e00-\u9fff ]{1,32}[:：]? *")
_PHASE = re.compile(r"沿前|沿后|\b(?:pre|post)\b", _FLAGS)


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


def _fields(text, record):
    """Only compare literal assignments with one exact cited record, never pad groups."""
    if ("0x" not in text.lower() or _OTHER_REF.search(text)
            or re.search(r"…|\.\.|→|->|[?？]", text)):
        return
    phases = {table._PHASE[p.lower()] for p in _PHASE.findall(text)}
    if record and not table._phase_records([record], phases):
        record = None
    claims = []
    for part in re.split(r"[,，、]", text):
        body = _DESCRIPTION.sub("", part.strip())
        if record and record.event and body.startswith(record.event + " "):
            body = body[len(record.event):].strip()
        assignments = table._values("事件", body, None, None)
        claims.extend((name, token) for name, token in assignments if token.lower().startswith("0x"))
    for name, token in claims:
        raw = record.fields.get(name) if record else None
        actual, claimed = table._unsigned(raw), table._unsigned(token)
        if actual is None or claimed is None or len(re.findall(
                rf"(?<![A-Za-z_0-9]){re.escape(name)} *[=:：为]", text)) != 1:
            yield None
        else:
            yield {} if actual == claimed else dict(
                kind="field", log_lines=[record.line], field=name,
                claimed=token, actual=raw, xor_hex=hex(actual ^ claimed),
            )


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


def _table(header, cells, lookup):
    citations, stamps, others = [], [], []
    for label, (col, cell) in zip(header, cells):
        key = label.replace(" ", "")
        if table._LINE.fullmatch(key) or (key.lower() in table._CITATION and re.match(r"[Ll#第]", cell)):
            citations.append(table._references(cell))
        elif (match := table._TIME.fullmatch(key)):
            stamps.append((next((u for u in match.groups() if u), ""), col, cell))
        else:
            others.append((label, cell))
    if len(citations) != 1 or not citations[0]:
        return
    refs = citations[0]
    records = [lookup(r) for r in refs]
    yield from _range(stamps, refs, records)
    if len(records) != 1 or any(_doubt(cell) for _, cell in others):
        return
    record = records[0]
    phases = {table._PHASE[p.lower()] for _, cell in others for p in _PHASE.findall(cell)}
    if record and not table._phase_records(records, phases):
        record = None
    for label, cell in others:
        if not table._values(label, cell, None, record.event if record else None):
            yield from _fields(cell, record)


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
    for n, header, cells in table._tables("\n".join(lines)):
        tabular.add(n)
        lines[n - 1] = ""
        if not cells or len(cells) != len(header) or any(_doubt(t) for t in header):
            continue
        context = _context(cells)
        # A local hex correction does not qualify the physical timestamp.
        if any(_doubt(_HEX_CORRECTION.sub("", t)) for t in context):
            continue
        for issue in _table(header, cells, lookup):
            yield n, issue
        if not any(_doubt(t) for t in context):
            lines[n - 1] = "；".join(context)
    for n, line in enumerate(lines, 1):
        if n not in tabular and line.startswith("|") and line.endswith("|"):
            # A copied row without its header can still contain literal arithmetic.
            line = lines[n - 1] = "；".join(_context(table._cells(line)))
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
            if log and n not in tabular:
                record = lookup(int(log[1] or log[2]))
                for issue in _fields(log[3], record):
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
