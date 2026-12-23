"""Compare literal observations and denials on *physical* sampled rows only."""

import re
from collections import Counter, defaultdict
from decimal import Decimal
from itertools import islice

import answer_consistency
import draft_bits
import reset_barrier
import reverse_transaction as rev
import table_review as table


_FLAGS = re.ASCII | re.I
_MAX_CLAIMS = 256
_MAX_LENGTH = 32768
_REF = r"(?:日志(?:行)? *)?(?:L *([1-9][0-9]{0,12})|第 *([1-9][0-9]{0,12}) *行)"
_CITED = re.compile(rf"^{_REF}(?: *[:：，,] *| +|(?=[\u4e00-\u9fff]))(.+)", _FLAGS)
_DISTANCE = re.compile(
    r"(?:距|距离|相距) *L[1-9][0-9]{0,12} *(?:为|相差|共)? *[0-9]{1,9} *拍[，,；; ]", _FLAGS)
_OTHER = re.compile(rf"(?<![\w.]){_REF}|(?:\.(?:svh?|vh?)\b|\b(?:scope|clk|clock|domain) *=)", _FLAGS)
_DOUBT = re.compile(
    r"或许|或是|之前|之后|前一(?:行|拍)|下一(?:行|拍)|先前|稍后|修订|原稿|示例|假想|"
    r"不应|无法|并不|并未|未必|不能|只能|没有证据|不确定|否认|误称|误判|错写|"
    r"推测|猜想|设想|预设|排除|若|或|可能|是否|似乎|不知道|反事实|无证据|估算|未(?:验证|核实|复核)|"
    r"另(?:一|外|路)|前件|后件|断言|触发后|更新到|变成|旧版|原文|表中|表内|报告中|"
    r"预估|未知|待(?:核|查|确认)|应复核|后一(?:拍|行)|[0-9] *后 |"
    r"错误(?:说法|表述|描述|推论|结论|举例|示例|示范)|说法(?:有误|不对)|(?:是|为)错误的|不正确|有误|不可信|"
    r"(?:对比|相比|比较|另有|同名)|[a-z0-9_.] +的|[“”「」‘’]|[?？]|"
    r"\b(?:maybe|assume|could|would|might|unless|was|old|before|after|or|next|previous)\b", _FLAGS)
_EXPECTATION = re.compile(r"[，,] *(?:预期|期望|应为|修复后)")
_DENY = (r"(?:未(?:曾)?|没(?:有)?)(?:被)?(?:直接)?"
         r"(?:采样|采到|采集|打印|记录|捕获|观测|探测|给出|提供|输出)(?:到)?")
_LABEL = r"(?:日志|捕获|运行记录|采样日志)(?:里|中|内)?"
_NAMES = rf"{table._NAME}(?: *[/、] *{table._NAME}){{0,5}}"
_ABSENT = re.compile(
    rf"(?P<log>{_LABEL})? *(?:{_DENY} *(?:字段|信号)? *(?P<names>{_NAMES}) *(?:字段|的值)?|"
    rf"(?P<field>{table._NAME}) *(?:字段)? *(?:该行|本行|此行)? *{_DENY})")
_EN_PASSIVE = r"(?:(?:was|is) +)?not +(?:printed|sampled|logged|recorded|captured)"
_EN_ACTIVE = r"(?:did +not +(?:print|sample|log|record|capture)|no +sample +for)"
_EN_ABSENT = re.compile(
    rf"(?:(?P<log>(?:the +)?log) +)?(?:(?P<field>{table._NAME}) +{_EN_PASSIVE}|"
    rf"{_EN_ACTIVE} +(?P<names>{table._NAME}))[.]?", _FLAGS)
_EN_MARK = re.compile(rf"\b(?:{_EN_PASSIVE}|{_EN_ACTIVE})\b", _FLAGS)
_ABSENCE_MARK = re.compile(rf"{_DENY}|{_EN_MARK.pattern}", _FLAGS)
_IGNORED = frozenset(("scope", "sample", "phase", "clk", "clock", "domain", "edge", "event",
                      "time", "timestamp", "severity", "ns", "ps", "fs", "ms", "us", "t", "ts"))
_META = _IGNORED | {"stage", "level", "kind", "type"}
_SCOPE = ("Only exact names in sampled pre/post records. A present value does not prove "
          "ownership, acceptance or cause. Missing claims may have been rephrased.")


def _uncertain(text):
    # "预计算" is a pipeline operation, not a forecast ("预计").
    text = text.replace("预计算", "计算")
    return table._IGNORE.search(text) or table._NEGATED.search(text) or _DOUBT.search(text)


def _plain(draft):
    """Preserve line numbers and skip examples, code blocks and forecasts."""
    lines = [""] * len(draft.splitlines())
    hidden = section = False
    for n, line in draft_bits._lines(draft):
        if line.startswith("#"):
            section = hidden = bool(_uncertain(line))
        elif not line:
            hidden = section
        elif line.endswith((":", "：")):
            hidden = bool(_uncertain(line))
        elif not section and not hidden and not line.count(chr(96)) % 2:
            lines[n - 1] = line
    return lines


def _located(lines, original=None, lookup=None):
    """Yield one explicit log reference per clause or table row, never zip ranges."""
    for n, header, cells in table._cited_tables("\n".join(lines), lookup, original):
        lines[n - 1] = ""
        if not cells or len(cells) != len(header):
            continue
        refs, context, stamps = [], [], []
        for label, (_, cell) in zip(header, cells):
            key = label.replace(" ", "")
            if table._LINE.fullmatch(key) or key.lower() in table._CITATION:
                refs.append(table._references(cell))
            elif table._TIME.fullmatch(key):
                stamps.append(cell)
            elif not _uncertain(label):
                context.append((label, table._observed(cell)))
        if len(refs) == 1 and len(refs[0]) == 1 and context:
            if len(stamps) <= 1 and all(table._STAMP.fullmatch(v) for v in stamps):
                yield n, refs[0][0], context
    for n, line in enumerate(lines, 1):
        if not line or "|" in line:
            continue
        line = " ".join(line.replace(chr(96), " ").replace("**", " ").split())
        for part in re.split(r"[。；;]", line):
            part = re.sub(r"^[-*+] +", "", part.strip())
            match = _CITED.match(part)
            if match:
                yield n, int(match[1] or match[2]), [("", table._observed(match[3]))]
            elif _ABSENCE_MARK.search(part):
                yield n, None, [("", part)]


def _clauses(cell, row):
    if not row or not _ABSENCE_MARK.search(cell):
        yield cell
        return
    # Keep "未打印 (ptr=9)" together. A parenthesized denial itself can
    # qualify as a separate clause, e.g. "ptr=9 (tag not logged)".
    start = depth = 0
    for mark in re.finditer(r"[，,](?! *[0-9])|[；;（）()]", cell):
        if mark[0] in "（(":
            if not depth:
                opening = mark.start()
            depth += 1
        elif mark[0] in "）)":
            if not depth:
                continue
            depth -= 1
            if not depth and _ABSENCE_MARK.search(cell, opening, mark.start()):
                yield cell[start:opening]
                yield cell[opening + 1:mark.start()]
                start = mark.end()
        elif not depth:
            yield cell[start:mark.start()]
            start = mark.end()
    yield cell[start:]


def _claims(draft, lookup=None):
    lines = _plain(draft)
    for n, row, cells in _located(lines, draft, lookup):
        if any(len(v) > 4096 for _, v in cells):
            continue
        cells = [(label, _EXPECTATION.split(_DISTANCE.sub(" ", v), 1)[0]) for label, v in cells]
        context = "；".join(v for _, v in cells)
        # Keep ordinary negations and speculation as row-level exclusions.
        if _OTHER.search(context) or _uncertain(_EN_MARK.sub(" ", context)):
            continue
        phases = {table._PHASE[x.lower()] for x in table._PHASE_WORD.findall(context)}
        phases.update(table._PHASE[label.lower()] for label, _ in cells if label.lower() in table._PHASE)
        events = {x for x in answer_consistency._EVENT.findall(context) if x.lower() not in table._PHASE}
        for label, cell in cells:
            if label.lower() in ("事件", "event"):
                event = table._EVENT_TAG.fullmatch(cell)
                if event and event[1].lower() not in table._PHASE:
                    events.add(event[1])
        if len(phases) > 1 or len(events) > 1:
            continue
        phase = next(iter(phases), None)
        event = next(iter(events), None)
        for label, cell in cells:
            cell = " ".join(cell.split())
            for clause in _clauses(cell, row):
                clause = clause.strip()
                if _ABSENCE_MARK.search(clause):
                    # A denied literal is not an observation, even if the denial
                    # is too specific to establish absence of the entire field.
                    denial = _ABSENT.fullmatch(clause) or _EN_ABSENT.fullmatch(clause)
                    if denial and (row or denial["log"]):
                        names = denial["names"] or denial["field"]
                        for field in re.split(r" *[/、] *", names):
                            yield n, row, field, None, phase, event
                    continue
                if not row or not clause or answer_consistency._FIELD_DOUBT.search(clause):
                    continue
                # Include explicit table columns to track rewording into or out of prose.
                values = table._values(label, clause, None, None) or answer_consistency._embedded(clause)
                for field, literal in values:
                    value = table._unsigned(literal)
                    if value is not None:
                        yield n, row, field, value, phase, event


def _evidence(samples, wanted, names):
    """Parse only requested rows and their simultaneous neighbours."""
    ticks = defaultdict(list)
    seen = set()
    selected = set()
    for i, row in enumerate(samples):
        if i == 512 or not isinstance(row, dict):
            return {}
        n, stamp = row.get("line"), row.get("time")
        if (not rev._line(n) or n in seen or not isinstance(stamp, str)
                or not reset_barrier._TIME.fullmatch(stamp)):
            return {}
        seen.add(n)
        tick = Decimal(stamp)
        ticks[tick].append(row)
        text = row.get("text")
        if n in wanted or names and isinstance(text, str) and (
                len(names) > 8 or "\\u" in text or any(k in text for k in names)):
            selected.add(tick)
    units = set()
    rows = {}
    for tick in selected:
        peers = ticks[tick]
        if any(r.get("barrier") or r.get("truncated") for r in peers):
            continue
        probes = [rev._parse(r) for r in peers]
        if any(not p or p.phase == "@barrier" for p in probes):
            continue
        units.update(p.unit for p in probes)
        counts = Counter((p.scope, p.clock, p.phase, p.label) for p in probes)
        for p in probes:
            if any(key != key.lower() and key.lower() in _META for key in p.fields):
                continue
            if (p.phase in ("pre", "post") and counts[p.scope, p.clock, p.phase, p.label] == 1
                    and not reset_barrier.text_barrier(p.row["text"])):
                rows[p.line] = p
    return rows if len(units) == 1 else {}


def _evaluate(claims, rows, unique):
    issues = []
    matches = {}
    for line, ref, key, claimed, phase, event in claims:
        probe = rows.get(ref) if ref else unique.get(key)
        if (not probe or key.lower() in _META or phase and phase != probe.phase
                or event and event != probe.label):
            continue
        actual = table._unsigned(probe.fields.get(key))
        if actual is None:
            continue
        if claimed == actual:
            matches[probe.line, key] = line
        else:
            issues.append(dict(kind="sample_present" if claimed is None else "sample_value",
                               line=line, log_lines=[probe.line], field=key,
                               claimed="absent" if claimed is None else hex(claimed), actual=hex(actual)))
    return issues, matches


def _identity(item):
    return item["log_lines"][0], item["field"], item["claimed"]


def review(draft, samples, previous=None):
    """Report literal conflicts and lost observation anchors separately."""
    if not samples or not isinstance(draft, str) or not draft:
        return {}
    if any(not isinstance(t, str) or len(t) > _MAX_LENGTH for t in (draft, previous or "")):
        return {}
    texts = (draft, previous or "")
    lookup = None
    if any("@" in t for t in texts) and isinstance(samples, (list, tuple)) and len(samples) <= 512:
        lookup = table._record_lookup(samples)
    current, prior = [list(islice(_claims(t, lookup), _MAX_CLAIMS + 1)) for t in texts]
    if not current and not prior:
        return {}
    limited = max(len(current), len(prior)) > _MAX_CLAIMS
    both = current + prior
    names = {key for _, ref, key, *_ in both if not ref}
    wanted = {ref for _, ref, *_ in both if ref}
    rows = _evidence(samples, wanted, names)
    unique = {}
    if names:
        for p in sorted(rows.values(), key=lambda p: p.line):
            for key in p.fields.keys() & names:
                first = unique.setdefault(key, p)
                if first is None or p.scope != first.scope or p.clock != first.clock:
                    unique[key] = None
                elif table._unsigned(first.fields[key]) is None:
                    unique[key] = p
    old, before = _evaluate(prior[:_MAX_CLAIMS], rows, unique)
    issues, after = _evaluate(current[:_MAX_CLAIMS], rows, unique)
    missing = sorted(before.keys() - after.keys())
    if not issues and not missing and not limited:
        return {}
    result = dict(status="contradicted" if issues else "review_required",
                  issues=issues[:4], conflicts=len(issues), omitted_issues=max(0, len(issues) - 4),
                  partial=True, limited=limited, scope=_SCOPE)
    if previous is not None:
        lost = [dict(line=before[n, k], log_line=n, field=k) for n, k in missing[:4]]
        delta = Counter(map(_identity, issues)) - Counter(map(_identity, old))
        result.update(introduced=None if limited else sum(delta.values()), missing=lost,
                      omitted_missing=len(missing) - len(lost))
    return result


def hint(report):
    """Do not interpolate log text, free-form field names or answer text."""
    for group, field in (("issues", "log_lines"), ("missing", "log_line")):
        for issue in report.get(group, [])[:1]:
            n = issue.get("line")
            m = issue.get(field)
            if group == "issues":
                m = m[0] if isinstance(m, list) and m else None
            if all(rev._line(x) for x in (n, m)):
                if group == "missing":
                    return f"核对首稿第 {n} 行引用的日志 L{m}，修订稿中未再确认该值。"
                why = "相应字段确有采样" if issue.get("kind") == "sample_present" else "所写数值与采样不符"
                return f"核对答卷第 {n} 行和日志 L{m}，{why}。"
    return ""
