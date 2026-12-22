"""Retain traceable claims when the answer is edited. A match is not a proof."""

import re
from collections import Counter
from decimal import Decimal

from reset_barrier import inhibited, text_barrier

import chain_coverage
import table_review as table
from sample_check import _number

_ABSENT = re.compile(
    r"(?:读(?:回|出)?(?:数据|值)|prdata)(?:本身)?\s*(?:并没|没|未曾|未)(?:有)?(?:被)?(?:直接)?(?:记录|采到|给出|打印|捕获)"
    r"|(?:没有|未曾|未)(?:直接)?(?:记录|捕获|采集|给出|打印)(?:到)?(?:了)?(?:任何)?(?:实际)?(?:的)?\s*"
    r"(?:读(?:回|出)?(?:数据|值)|prdata)", re.I)
_AMBIGUOUS = re.compile(
    r"假设|如果|若|或许|可能|并非|不代表|不能说|不能认为|不是|错误|误称|示例|例如|[?？“”「」]"
    r"|无法确认|怀疑|该(?:行|笔|拍|次)|这(?:行|笔|拍|次)|上(?:一|次)|复位|完整|所有|部分|某|仅|除了|通道"
    r"|不(?:能|可)|依然|之前|以前|当时|当拍|期间|该段|起初|当前|曾经|曾有|来源|筛选|筛出|日志片段|日志段"
    r"|表格|表中|表里|说明中|原文|报告|文档|标题|字段名|列中|文件中|波形|除外|引用|一部分|遗漏部分"
    r"|axi|ahb|fifo|uart|其他|另一个|另一路|0x[0-9a-f]|[a-z_]\w*\.svh?|(?<!\w)L\d+|第\s*\d+", re.I | re.ASCII)
_LOG = re.compile(r"日志|记录中|观测(?:中|文本)|捕获中|log\b", re.I | re.ASCII)
_APB = re.compile(r"(?<![a-z0-9_])apb(?![a-z0-9_])|prdata", re.I)
_ASSIGN = re.compile(r"(?<![\w.])(" + table._NAME + r")\s*[=:：为]\s*(" + table._WORD
                     + r")(?![\w.]|\s*(?:->|→|[+*/]))", re.I | re.ASCII)


def _read(rec):
    """An explicit read-data channel, or a monitor's direction-selected APB data."""
    if not rec or str(rec.event).lower() not in ("apb", "apb_read"):
        return None
    f = rec.fields
    if any(f.get(name, "pre") != "pre" for name in ("phase", "sample")):
        return None
    if inhibited(rec.event, f) or f.get("direction", "read") != "read":
        return None
    if any(_number(f[k]) != 1 for k in ("fire", "take", "accepted", "handshake") if k in f):
        return None

    def bit(*keys):
        values = {_number(f[k]) for k in keys if k in f}
        return values.pop() if len(values) == 1 else None

    if bit("write", "pwrite") != 0 or bit("ready", "pready") != 1:
        return None
    if "valid" in f:
        if bit("valid") != 1:
            return None
    elif bit("psel") != 1 or bit("penable") != 1:
        return None
    if any(_number(f[k]) != 1 for k in ("psel", "penable", "rst_n", "prst_n") if k in f):
        return None
    if any(_number(f[k]) != 0 for k in ("error", "pslverr", "reset") if k in f):
        return None
    explicit = [k for k in ("rdata", "prdata", "read_data") if k in f]
    if explicit:
        return bit(*explicit)
    # A zero on a generic 'data' wire may simply be an idle write bus.
    if f.get("direction") == "read" or rec.event.lower() == "apb_read":
        return bit("data")
    return None


def denials(draft, samples):
    """Only compare unqualified assertions of absence against positive observations."""
    if not _ABSENT.search(draft):
        return {}
    witnesses = []
    records = []
    blocked = set()
    for row in samples:
        rec = table._record(row)
        if not rec or not rec.fields or inhibited(rec.event, rec.fields) or text_barrier(row["text"]):
            blocked.add(Decimal(row["time"]))
        else:
            records.append(rec)
    for rec in records:
        if Decimal(rec.stamp) in blocked:
            continue
        value = _read(rec)
        if value is not None:
            witnesses.append((rec.line, hex(value)))
            if len(witnesses) == 4:
                break
    checked = skipped = 0
    issues = []
    for line, text in enumerate(draft.splitlines(), 1):
        if not (_ABSENT.search(text) and _LOG.search(text) and _APB.search(text)):
            continue
        if not witnesses or _AMBIGUOUS.search(text) or len(text) > 512:
            skipped += 1
            continue
        checked += 1
        if len(issues) < 4:
            issues.append(dict(kind="read_data_present", line=line, claimed="absent",
                               log_lines=[n for n, _ in witnesses], actual=[v for _, v in witnesses]))
    return dict(status="contradicted" if checked else "review_required", partial=True,
                checked=checked, unchecked=skipped, conflicts=checked,
                issues=issues, omitted_issues=checked - len(issues))


def matches(seen, samples):
    """Keep bounded anchors for explicitly observed unsigned assignments only."""
    facts = set()
    clauses = chain_coverage._clauses(seen)
    budget = 65536
    for row in samples:
        n = row["line"]
        if n not in clauses:
            continue
        rec = table._record(row)
        if not rec:
            continue
        for text, refs in clauses[n]:
            if len(refs) != 1 or len(text) > 4096:
                continue
            budget -= len(text)
            if budget < 0:
                return facts, True
            text = table._observed(text)
            if table._IGNORE.search(text) or table._NEGATED.search(text):
                continue
            for m in _ASSIGN.finditer(text.replace("`", " ").replace("**", " ")):
                key = m[1]
                value = table._unsigned(m[2])
                if value is not None and value == _number(rec.fields.get(key)):
                    facts.add((n, key))
                    if len(facts) == 64:
                        return facts, True
    return facts, False


def compare(before, after, prev, now, samples):
    old, limited = matches(prev, samples)
    current, clipped = matches(now, samples)
    lost = sorted(old - current)
    a, b = [r.get("candidates", {}) for r in (before, after)]
    def ids(d):
        return Counter(x["sha256"] for x in d.get("items", []) if "sha256" in x and not x.get("excluded"))
    new = ids(b) - ids(a)
    removed = ids(a) - ids(b)
    return dict(matched_before=len(old), retained_matches=len(old & current),
                missing_matches=[dict(line=n, field=k) for n, k in lost[:8]],
                omitted_matches=max(0, len(lost)-8),
                added_candidates=sum(new.values()), removed_candidates=sum(removed.values()),
                limited=bool(limited or clipped or a.get("omitted") or b.get("omitted")),
                scope="Recheck changed evidence and properties. Rephrasing can hide a match.")


def decision(delta):
    if delta["introduced"]:
        return "hold_revision"
    if delta["status"] == "inconclusive" or delta["guard"]["limited"]:
        return "inconclusive"
    if delta["status"] == "inspect":
        return "compare_evidence"
    return "manual_review"
