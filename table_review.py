"""Check explicit numeric cells in Markdown tables against cited log records."""

import json
import re
from collections import Counter, namedtuple

from answer_numbers import _POWERS, _WORD, _convert
from consumption_review import _columns
from evidence import _LOG_TIME, _NUMBER, _timestamp
from sample_check import _number

_LINE = re.compile(
    r"(?:物理|原始|引用)?(?:日志|log)?(?:物理)?(?:行号?|lines?)|证据行号?|L",
    re.I,
)
_CITATION = {"日志", "引用", "证据", "来源", "位置", "log", "reference"}
_REF = r"(?:(?:L|#|第)\s*)?([1-9][0-9]{0,15})(?:\s*行)?"
_RANGE = re.compile(_REF + r"(?:\s*[-~～–—至]\s*" + _REF + r")?", re.I)
_UNIT = "|".join(_POWERS)
_TIME = re.compile(
    rf"(?:仿真)?(?:时间戳?|时刻|(?i:time|timestamp)|[Tt](?=.))(?:\(({_UNIT})\)|[/_]?({_UNIT}))?"
    rf"|([fnpumμµ]s)"
)
_STAMP = re.compile(rf"@?\s*({_NUMBER})\s*({_UNIT})?")
_PHASE_SUFFIX = re.compile(
    r"\s+(?:(pre/post|沿前/沿后|pre|post|沿前|沿后)|\((pre|post|沿前|沿后)\))$", re.I)
_JOINED = re.compile(rf"(?i:日志行号?|loglines?|L)@(?i:时刻|时间|time|timestamp)\(({_UNIT})\)")
_AT_LINE = re.compile(
    rf"([Ll][1-9][0-9]{{0,15}})\s*@\s*({_NUMBER})(?:\s*({_UNIT}))?(?:\s+([A-Z][A-Z0-9_]{{0,63}}))?"
)
_MORE_LINES = re.compile(
    r"@\s*[0-9]|(?<!\w)(?:[Ll#]\s*[1-9][0-9]*|第\s*[1-9][0-9]*\s*行)(?!\w)", re.ASCII
)
_NAME = r"[A-Za-z_][A-Za-z_0-9]{0,63}"
_ACTUAL = r"(?:实际|实测|采样|观察|观测|日志)值?|(?i:actual|observed)"
_FIELD = re.compile(
    rf"(?:{_ACTUAL})(?:\s+({_NAME})|\s*\(\s*({_NAME})\s*\))|"
    rf"({_NAME})\s*\(\s*(?:{_ACTUAL})\s*\)"
)
_ASSIGN = re.compile(rf"({_NAME})\s*[=:：为]\s*({_WORD})", re.I | re.ASCII)
_SEP = re.compile(r"[\s,，、;；]+|<br\s*/?>", re.I)
_EVENT_SEP = re.compile(r"[\s:：,，]+")
_REPAIR = (r"(?:修复|修正|修改|更正|替换|改正|修补|调整|修好)(?:之)?后|若根因正确|"
           r"\b(?:predicted|after (?:the )?(?:fix|repair|patch)|post[- ]fix)\b")
_REPAIR_MARK = re.compile(_REPAIR, re.I)
_FORECAST = re.compile(
    rf"{_REPAIR}|预期|期望|预计(?!算)|预测|假设|假如|假定|应当|应该|应为|如果|若|"
    r"\b(?:expect(?:ed|ations?)?|predictions?|forecasts?|hypothetical|should|would|if)\b", re.I
)
_LOCAL_EXPECTATION = re.compile(r"[(，,；;]\s*(?:应为|预期|期望|expected\b)", re.I)
_SEPARATE_REPAIR = re.compile(rf"[，,。；;]\s*(?:\*\*|\x60)?(?:{_REPAIR})", re.I)
_IGNORE = re.compile(
    r"预期|期望|预计|预测|应当|应该|应有|假设|推[测断导理论]|可能|猜测|待证|尚未|如果|建议|"
    rf"{_REPAIR}|"
    r"假如|假定|疑似|假想|条件|理想|参考值|估计|待验证|未证实|未确认|应为|"
    r"\b(?:expect(?:ed)?|hypothesis|inferred|if|should|assume[d]?)\b|[?？]", re.I
)
_SCENARIO = {"性质", "证据性质", "类型", "类别", "kind", "type", "事件", "event", "动作"}
_FIELD_NAME = {"信号", "字段", "字段名", "信号名", "field", "signal"}
_PHASE = {"pre": "pre", "post": "post", "沿前": "pre", "沿后": "post"}
_PHASE_KEYS = {"phase", "sample", "stage"}
_PHASE_LABELS = _PHASE_KEYS | _SCENARIO | {"阶段", "相位", "采样阶段"}
_PHASE_WORD = re.compile(r"沿前|沿后|\b(?:pre|post)\b(?!\s*=)", re.I | re.ASCII)
_EVENT_TAG = re.compile(rf"({_NAME})(?:\s+(?:pre|post|沿前|沿后))?[:：]?", re.I | re.ASCII)
_NEGATED = re.compile(r"不是|并非|反例|示例|误写|写错|不成立|\b(?:no|not|never|example|wrong)\b", re.I)
_Record = namedtuple("_Record", "line stamp unit event fields")


def _observed(text):
    """Exclude proposed repairs, preserving separately cited later observations."""
    if not _REPAIR_MARK.search(text):
        return text
    # A later observation needs its own explicit reference. Never reassign a
    # repair's values to the previous L# or let a forecast hide another event.
    observed = []
    for part in re.split(r"[。；;]\s*(?=(?:日志行?)?L[1-9][0-9]*\s*[:：]\s*(?:实际|观测|实测))", text):
        boundary = _SEPARATE_REPAIR.search(part)
        if boundary:
            part = part[:boundary.start()].rstrip()
        if part and not _REPAIR_MARK.search(part):
            observed.append(part)
    # Keep a standalone prediction marked as such for callers that skip a row.
    return "；".join(observed) or text


def _cells(line):
    """Keep 1-based source columns, including with escaped pipes and inline code."""
    parts = []
    start = 0
    code = False
    for match in re.finditer(r"\\.|[|`]", line):
        if match[0] == "`":
            code = not code
        elif match[0] == "|" and not code:
            parts.append((start, line[start:match.start()]))
            start = match.end()
    if code or not parts:
        return []
    parts.append((start, line[start:]))
    if not parts[0][1].strip():
        parts.pop(0)
    if parts and not parts[-1][1].strip():
        parts.pop()
    # Keep code spans separate. Concatenating adjacent literals can invent a value.
    return [
        (offset + len(raw) - len(raw.lstrip()) + 1,
         re.sub(r"`|\*\*", " ", raw).strip().replace("（", "(").replace("）", ")"))
        for offset, raw in parts
    ]


def _tables(draft):
    lines = [_cells(line) for line in draft.splitlines()]
    header = None
    for index, cells in enumerate(lines):
        if not cells:
            header = None
        elif index and len(cells) == len(lines[index - 1]) and all(
            re.fullmatch(r":?-+:?", cell) for _, cell in cells
        ):
            header = [label for _, label in lines[index - 1]]
            yield index, header, None
        elif header:
            yield index + 1, header, cells


def _forecast_lines(lines):
    """An observation-style table under a prediction heading is still hypothetical."""
    section = hidden = False
    for n, raw in enumerate(lines, 1):
        text = raw.strip()
        if text.startswith("#"):
            section = hidden = bool(_FORECAST.search(text))
        elif not text:
            hidden = section
        elif text.endswith((":", "：")):
            hidden = bool(_FORECAST.search(text))
        if section or hidden:
            yield n


def _split_citation(header, cells, raw, hidden, lookup):
    """Never pair separate lists, resolve an extra reference or fall back to another cell."""
    keys = [label.replace(" ", "") for label in header]
    joined = next(((i, m[1]) for i, k in enumerate(keys) if (m := _JOINED.fullmatch(k))), None)
    if not joined:
        return header, cells
    index, unit = joined
    col, text = cells[index]
    match = _AT_LINE.fullmatch(text)
    if hidden or not match or (match[3] and match[3] != unit):
        return [], cells
    if match[4]:
        # The suffix must be the exact event on this physical record, even for time checks.
        record = lookup(int(match[1][1:])) if lookup else None
        if not record or record.event != match[4]:
            return [], cells
    # Cell normalization removed optional Markdown emphasis around the citation.
    stamp_col = raw.index(match[2], raw.index("@", col - 1) + 1) + 1
    labels = ["日志行", f"时刻({unit})"]
    entries = [(col, match[1]), (stamp_col, match[2])]
    for i, key in enumerate(keys):
        if i == index:
            continue
        col, value = cells[i]
        if ("@" in key or _LINE.fullmatch(key) or _TIME.fullmatch(key)
                or key.lower() in _CITATION or _MORE_LINES.search(value)):
            return [], cells
        if _FORECAST.search(header[i]):
            continue
        value = _observed(value)
        # A local correction to a literal does not qualify other measured columns.
        suffix = _LOCAL_EXPECTATION.search(value)
        if suffix and _ASSIGN.search(value, 0, suffix.start()):
            value = value[:suffix.start()].rstrip()
        if _FORECAST.search(value):
            return [], cells
        labels.append(header[i])
        entries.append((col, value))
    return (labels, entries) if len(labels) > 2 else ([], cells)


def _cited_tables(draft, lookup, original=None):
    """Split only a single, explicit L#@time cell for the observation checkers."""
    if "@" not in draft:
        yield from _tables(draft)
        return
    lines = draft.splitlines()
    # Some checkers mask headings while keeping the original line numbers.
    hidden = set(_forecast_lines(original.splitlines() if original else lines))
    for line, header, cells in _tables(draft):
        if cells and len(header) == len(cells) and any("@" in k for k in header):
            header, cells = _split_citation(header, cells, lines[line - 1], line in hidden, lookup)
        yield line, header, cells


def _references(text):
    refs = []
    for part in re.split(r"[,，、/;；→]|<br\s*/?>", text, flags=re.I):
        match = _RANGE.fullmatch(part.strip())
        if not match:
            return []
        first, last = int(match[1]), int(match[2] or match[1])
        if not first <= last < first + 32 or len(refs) + last - first >= 32:
            return []
        refs.extend(range(first, last + 1))
    return refs


def _record(row):
    text = row["text"].lstrip()
    try:
        stamp, unit, weak = _timestamp(text, text.startswith("{"))
        if weak or not stamp or _convert(stamp, 0) != _convert(str(row["time"]), 0):
            return None
        # Keep a verified leading timestamp such as "@ 7 ns" in one token.
        lead = _LOG_TIME.match(text)
        if lead and lead[2] and text[lead.end():lead.end()+1].isspace():
            prefix = lead[1] + "=" if lead[1] else "@"
            text = prefix + lead[2] + (lead[3] or "") + text[lead.end():]
        event, fields = _columns(text)
    except (ValueError, RecursionError):
        return None
    return _Record(row["line"], stamp, unit, event, fields)


def _unsigned(text):
    if isinstance(text, str) and len(text) <= 513 and re.fullmatch(_WORD, text, re.I | re.ASCII):
        return _number(text.replace("_", ""))
    return None


def _field_issue(lines, name, raw, claimed):
    """Preserve display precision. Never infer HDL width or pad a claimed subgroup."""
    issue = dict(kind="field", log_lines=lines, field=name, claimed=claimed, actual=raw,
                 xor_hex=hex(_unsigned(raw) ^ _unsigned(claimed)))
    if raw.lower().startswith("0x") and claimed.lower().startswith("0x"):
        digits = raw[2:].replace("_", "").lower()
        written = claimed[2:].replace("_", "").lower()
        groups = [digits[max(0, i - 8):i] for i in range(len(digits), 0, -8)]
        issue.update(actual_hex_digits=len(digits), claimed_hex_digits=len(written),
                     actual_display_bits=4 * len(digits), suggested="0x" + "_".join(reversed(groups)))
        # A shorter display alone says nothing. Only flag a demonstrable shift.
        high = written.lstrip("0")
        observed = digits.lstrip("0")
        shift = len(observed) - len(high)
        if high and shift > 0 and observed == high + "0" * shift:
            issue["trailing_hex_zeros_to_append"] = shift
    return issue


def _values(label, cell, field, event):
    """Only accept whole numeric cells or complete lists of literal assignments."""
    if _IGNORE.search(label) or label.lower() in _PHASE:
        return []
    value = _unsigned(cell)
    if value is not None:
        match = _FIELD.fullmatch(label)
        if field and re.fullmatch(_ACTUAL + r"|值|value", label):
            label = field
        elif match:
            label = next(group for group in match.groups() if group)
        return [(label, cell)] if re.fullmatch(_NAME, label) else []
    if event and cell.startswith(event):
        gap = _EVENT_SEP.match(cell, len(event))
        if gap:
            cell = cell[gap.end():]
    cell = re.sub(r"^(?:实际|实测|读到|读出|读回|写入|返回|记录|采样|观测到)[:：\s]+", "", cell)
    values = []
    start = 0
    while start < len(cell):
        match = _ASSIGN.match(cell, start)
        if not match or _unsigned(match[2]) is None:
            return []
        values.append(match.groups())
        if match.end() == len(cell):
            break
        gap = _SEP.match(cell, match.end())
        if not gap:
            return []
        start = gap.end()
    return values


def _time_header(key):
    return _TIME.fullmatch(re.sub(r"/(?:时钟)?域$", "", key))


def _sample_stamp(text):
    """A phase suffix qualifies one time. A pair label does not specify either phase."""
    suffix = _PHASE_SUFFIX.search(text)
    if not suffix:
        return _STAMP.fullmatch(text), None
    tag = (suffix[1] or suffix[2]).lower()
    return _STAMP.fullmatch(text[:suffix.start()]), _PHASE.get(tag, "mixed")


def _times(timestamps, records, counts):
    """Narrow a list of physical citations only by an unambiguous timestamp."""
    unit, col, text = timestamps[0]
    stamp, phase = _sample_stamp(text)
    if stamp and phase in ("pre", "post") and len(timestamps) == 1:
        records = _phase_records(records, {phase})
    if (len(timestamps) != 1 or not records or not stamp
            or (unit and stamp[2] and unit != stamp[2])
            or (not records[0].unit and (unit or stamp[2]))
            or len({r.unit for r in records}) != 1):
        counts["unchecked"] += len(timestamps)
        return records, None
    source = records[0].unit
    target = stamp[2] or unit or source
    places = _POWERS.get(target, 0) - _POWERS.get(source, 0)
    exact = _convert(stamp[1], places)
    hits = [r for r in records if _convert(r.stamp, 0) == exact]
    if hits:
        counts["matched"] += 1
        return hits, None
    issue = dict(kind="time", column=col, log_lines=[r.line for r in records],
                 claimed=stamp[1] + target, actual=[r.stamp + source for r in records])
    return records if len(records) == 1 else [], issue


def _phase_records(records, phases):
    """A cited pre-edge record cannot disprove a post-edge value."""
    if not phases:
        return records
    selected = []
    for row in records:
        tags = {str(row.fields[k]).lower() for k in _PHASE_KEYS & row.fields.keys()}
        if tags not in ({"pre"}, {"post"}):
            return []
        if tags == phases:
            selected.append(row)
    return selected


def _context_records(records, parts):
    """Apply explicit event and sampling tags to other cells on the same row."""
    phases, events = set(), set()
    for label, cell in parts:
        if label.lower() in _PHASE_LABELS:
            phases.update(_PHASE[p.lower()] for p in _PHASE_WORD.findall(cell))
        if label.lower() in ("事件", "event"):
            tag = _EVENT_TAG.fullmatch(cell)
            if tag and tag[1].lower() not in _PHASE:
                events.add(tag[1])
    selected = _phase_records(records, phases)
    return [r for r in selected if not events or events == {r.event}]


def _review(header, cells, lookup, counts):
    counts["rows"] += 1
    if len(cells) != len(header):
        counts["unchecked"] += sum(bool(re.search("[0-9]", cell)) for _, cell in cells)
        return
    columns = [(label, col, _observed(cell)) for label, (col, cell) in zip(header, cells)]
    refs = []
    names = []
    timestamps = []
    domain_time = False
    others = []
    speculative = False
    for label, col, cell in columns:
        key = label.replace(" ", "")
        if _LINE.fullmatch(key) or (key.lower() in _CITATION and re.match(r"[Ll#第]", cell)):
            refs.append(_references(cell))
        elif label.lower() in _FIELD_NAME:
            names.append(cell)
        elif (match := _time_header(key)):
            unit = next((u for u in match.groups() if u), "")
            domain_time = domain_time or key.endswith("/域") or key.endswith("/时钟域")
            timestamps.append((unit, col, cell))
        else:
            if (label.lower() in _SCENARIO and (_IGNORE.search(cell) or _NEGATED.search(cell))
                    and not _ASSIGN.match(cell)):
                speculative = True
            others.append((label, col, cell))

    records = [lookup(n) for n in refs[0]] if len(refs) == 1 else []
    if records and all(records):
        counts["resolved_rows"] += 1
    else:
        records = []
    if speculative:
        records = []
    if timestamps:
        # A post-state description may cite an earlier sample for context only.
        phases = {_PHASE[p.lower()] for label, _, cell in others if label.lower() in _PHASE_LABELS
                  for p in _PHASE_WORD.findall(cell)}
        if len(records) == 1 and phases and not _phase_records(records, phases):
            records = []
        timed, issue = _times(timestamps, records, counts)
        if issue:
            yield issue
        # A shared time need not describe the other cells of a pre/post summary.
        # Preserve the original evidence set for the subsequent phase/field check.
        if len(records) <= 1 or not (domain_time or _sample_stamp(timestamps[0][2])[1] == "mixed"):
            records = timed

    records = _context_records(records, ((label, cell) for label, _, cell in others))
    event = records[0].event if len(records) == 1 else None
    field = names[0] if len(names) == 1 else None
    claims = []
    for label, col, cell in others:
        values = _values(label, cell, field, event)
        if not values and re.search("[0-9]", cell):
            counts["unchecked"] += 1
        claims.extend((col, k, v) for k, v in values)
    occurrences = Counter(k for _, k, _ in claims)
    for col, key, claimed in claims:
        observed = [_unsigned(r.fields.get(key)) for r in records]
        if occurrences[key] != 1 or len(set(observed)) != 1 or observed[0] is None:
            counts["unchecked"] += 1
        elif observed[0] == _unsigned(claimed):
            counts["matched"] += 1
        else:
            yield dict(_field_issue([r.line for r in records], key, records[0].fields[key], claimed),
                       column=col)


def _record_lookup(rows):
    """Parse each requested physical row once, rejecting duplicates and damaged records."""
    raw = {}
    for row in rows:
        if not isinstance(row, dict) or type(row.get("line")) is not int:
            continue
        number = row["line"]
        if (number in raw or not isinstance(row.get("text"), str) or "time" not in row
                or any(row.get(k) for k in ("weak_time_field", "clipped", "unterminated"))):
            raw[number] = None
        else:
            raw[number] = row
    cache = {}

    def lookup(number):
        if number not in cache:
            cache[number] = _record(raw[number]) if raw.get(number) else None
        return cache[number]

    return lookup


def check(draft, rows):
    """Check only explicit physical lines from the caller's reliable capture window."""
    if type(draft) is not str or not 1 <= len(draft) <= 4096 or not draft.strip():
        raise ValueError("Expected a non-empty answer draft of at most 4096 characters")
    lookup = _record_lookup(rows)
    counts = dict(tables=0, rows=0, resolved_rows=0, matched=0, unchecked=0)
    issues = []
    for line, header, cells in _cited_tables(draft, lookup):
        if cells is None:
            counts["tables"] += 1
        else:
            issues.extend(dict(line=line, **i) for i in _review(header, cells, lookup, counts))
    checked = counts["matched"] + len(issues)
    status = "consistent_on_checked_claims" if checked else "inconclusive"
    report = dict(
        counts, checked=checked, status="contradicted" if issues else status,
        issues=[], omitted_issues=len(issues),
        scope="Markdown only. resolved_rows have all physical lines available. Check exact "
              "timestamps and unsigned fields only. unchecked counts skipped claims or numeric "
              "cells. No inference of event identity, phase, transfer or causality.",
    )
    for item in issues:
        report["issues"].append(item)
        if len(json.dumps(report).encode()) > 3000:
            report["issues"].pop()
            break
        report["omitted_issues"] -= 1
    return report
