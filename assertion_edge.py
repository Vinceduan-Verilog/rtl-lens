"""Separate the end of an antecedent, evaluation and an actual SVA report.

Reason about one single-clock implication at a time. A failure at the instant
of an enabled attempt can belong to an older attempt. Only contradict explicit
same-attempt claims. Reuse witness replay for conditional failure estimates.
"""

import re
from decimal import Decimal
from itertools import islice

import assertion_candidates as candidates
import assertion_syntax
import assertion_witness as replay


_LIMIT = 8
_FAILURE = re.compile(
    r"失败|首报|违规|违例|报错|违反|报警|\bfail(?:ed|s|ure)?\b", re.I | re.A
)
_PROPERTY = re.compile(r"断言|该属性|本属性|前件|后件|首报|\b(?:assertion|SVA|antecedent)\b", re.I | re.A)
_ATTEMPT = re.compile(r"前件|antecedent|触发沿|触发拍|triggering edge", re.I)
_SAME = re.compile(r"同(?:一|个|一个)?(?:采样|时钟)?(?:拍|沿|周期|时刻)|当(?:拍|沿)|same (?:clock )?(?:edge|cycle)", re.I)
_CURRENT = re.compile(r"本(?:采样|时钟)?(?:拍|沿|周期)")
_NEXT = re.compile(r"下(?:一|个|一个)(?:采样|时钟)?(?:拍|沿|周期)|次(?:拍|沿)|next (?:clock )?(?:edge|cycle)", re.I)
_POST = re.compile(r"沿后|后态|post(?:[-_ ]?nba)?\b|NBA\s*后", re.I | re.A)
_SKIP = re.compile(
    r"未能|未见|未触发|未首报|未违例|不要|不可能|不适用|实际并未|无报错|未知|未核|"
    r"吗|猜测|推测|不该|断言号|待核|不确定|无失败|会否|可否|计分板|外部|监视器|检查器|比较器|仿真器|"
    r"总线(?:上|的)?(?:报错|失败)|\$fatal|\b(?:TB|UVM|monitor|checker|testbench|scoreboard)\b|"
    r"不能|不代表|不足|无从|不等于|无关|未确认|错误说法|误认为|错误地|"
    r"(?:说法|结论|描述|判断|表述)\s*(?:有误|不对|不正确|不成立|错了|不准确|是错的)|"
    r"前一|上拍|上周期|上(?:一|个|一个)(?:采样|时钟)?(?:拍|沿|周期)|先前|另一|上次|上笔|另笔|其他|其它|"
    r"也许|或许|可能|假定|前后|随后|同时存在|同一时刻.*不同|不同尝试|前一次|先不论|原先|误报|"
    r"\b(?:older|previous|another|unknown|different|earlier|might|could)\b",
    re.I | re.A,
)
_RELATION = re.compile(r"^\s*##\s*([0-9]{1,4})\s+(?=\S)")
_NOTE = ("One attempt, assuming the gate holds and no disable. An older attempt can fail "
         "on a new trigger. A post-state or a predicted evaluation is not a simulator report.")


def _shape(text):
    """Admit only the supported syntax plus a constant leading consequent delay."""
    text = assertion_syntax.expression(text)
    delay = 0
    if "##" in text:
        parts = candidates._OPERATOR.split(text)
        if len(parts) != 2 or text.count("##") != 1:
            raise ValueError
        match = _RELATION.match(parts[1])
        if not match or int(match[1]) > 1024:
            raise ValueError
        delay = int(match[1])
        text = text[:len(parts[0]) + 3] + " " + parts[1][match.end():]
    clocks, parsed = candidates._key(text)
    if len(clocks) > 1:
        raise ValueError
    return clocks, parsed, delay


def _blocks(draft, args):
    supplied = args.get("assertion", {}).get("property_text")
    entries = (entry for entry in candidates._extract(draft) if entry[2] != candidates._NEGATIVE)
    chosen = list(islice(entries, _LIMIT + 1))
    if not chosen and supplied and not candidates._START.search(draft):
        chosen = [(None, supplied, "")]
    if len(chosen) > _LIMIT:
        return []
    blocks = []
    for line, text, reason in chosen:
        if reason:
            return []
        try:
            shape = _shape(text)
            if supplied and len(chosen) == 1 and _shape(supplied) != shape:
                return []
        except ValueError:
            return []
        blocks.append((line, (line or 0) + text.count("\n"), text, shape))
    return blocks


def _sentences(draft):
    for start, part, reason, fenced in candidates._sections(draft):
        if reason or fenced:
            continue
        for line, raw in enumerate(part.splitlines(), start):
            if len(raw) > 4096 or raw.startswith(("    ", "\t")):
                continue
            clean = raw.replace("*", "").replace("~", "").replace("\x60", "")
            for s in re.split(r"[。；;！]|[，,](?=\s*(?:修正|修复)后)", clean):
                if (len(s) <= 768 and _PROPERTY.search(s) and _FAILURE.search(s)
                        and not replay._NEGATIVE.search(s) and not _SKIP.search(s)
                        and not replay._RELATIVE.search(s) and not candidates._START.search(s)):
                    yield line, s


def _ticks(sentence, unit):
    # Comparing two explicit units is possible even without a capture. Do not
    # silently interpret a bare time in units taken from the other claim.
    tokens = list(islice(replay._times(sentence), 3))
    if len(tokens) > 2:
        return []
    if unit not in replay._SCALE and all(t[1] or t[3] for t in tokens):
        unit = "ps"
    values = [replay._convert(t, unit) for t in tokens]
    if None in values:
        return []
    return values


def _relation(sentence, ticks):
    """Use an explicit relative claim or order the times of one attempt."""
    same, following = _SAME.search(sentence), _NEXT.search(sentence)
    # "This edge" can refer to the later of two separately stated times.
    if len(ticks) < 2:
        same = same or _CURRENT.search(sentence)
    antecedent = _ATTEMPT.search(sentence)
    if same and following:
        return None
    if antecedent and (same or following):
        if re.search(r"保持|延迟|同拍更新|同拍采样|同拍握手|同沿更新|同沿采样", sentence):
            return None
        edge = same or following
        if antecedent.start() < edge.start() and re.match(
            r"\s*(?:(?:即|就|便|才|应|将|会|必须|发生|评估|检查|后件|断言|SVA|it|assertion)\s*){0,4}"
            r"(?:失败|首报|违例|违规|报错|报警|fails?|failed)", sentence[edge.end():], re.I
        ):
            return "next" if following else "same"
        if re.search(r"fails? on the same (?:clock )?(?:edge|cycle) as (?:the )?antecedent", sentence, re.I):
            return "same"
    if re.search(r"前件(?:成立|满足|命中)(?:时|的当拍)?(?:即|立即|立刻)(?:断言)?(?:失败|报错)", sentence):
        return "same"
    if re.search(r"(?:前件(?:成立|满足|命中)?沿|触发沿)与(?:本次)?断言(?:报错|失败)沿相同", sentence):
        return "same"
    if len(ticks) != 2:
        return None
    a, b = list(replay._times(sentence))
    between = sentence[a.end():b.start()]
    if (_FAILURE.search(sentence[:b.start()]) or not _FAILURE.search(sentence[b.end():])
            or re.search(r"之前|之后|先于|才在|误差|偏差|起初", between)):
        return None
    if (_ATTEMPT.search(sentence[:a.start()]) or
            re.search(r"触发|前件(?:成立|满足)|trigger(?:ed|s)?\b", between, re.I)):
        if ticks[1] == ticks[0]:
            return "same"
        return "before" if ticks[1] < ticks[0] else "later"


def _advice(item, sentence, ticks, proof):
    offset = item["offset_cycles"]
    if offset and _POST.search(sentence) and not _NEXT.search(sentence):
        return "post_not_sample", False
    relative = _relation(sentence, ticks)
    if relative is not None:
        item["claimed_relation"] = relative
        if len(ticks) == 2:
            item["claim_times"] = [format(t, "f") for t in ticks]
        if (relative == "before" or (relative == "same") != (offset == 0)
                or relative == "next" and offset != 1):
            return "inconsistent_edge", True
        return None, False
    # The original witness can establish the evaluation for a *candidate*,
    # never an actual simulator error. Do not replay an unbound clock here.
    if proof and proof.get("status") == "unknown" and proof.get("trigger_time"):
        at = Decimal(proof["trigger_time"])
        if len(ticks) == 1 and ticks[0] == at and offset > 0:
            item["trigger_line"] = proof["trigger_line"]
            if "conditional_failure_time" in proof:
                item["evaluation_line"] = proof["evaluation_line"]
                item["conditional_failure_time"] = proof["conditional_failure_time"]
            return "possible_prior_attempt", False
    if offset and not _NEXT.search(sentence) and (
        _SAME.search(sentence) or re.search(
            r"握手|接纳|消费沿|触发沿|handshake|L[0-9]+\s*(?:→|->)\s*L?[0-9]+", sentence, re.I)
    ):
        return "verify_attempt", False
    if offset and proof and len(ticks) == 1 and not _NEXT.search(sentence):
        return "verify_attempt", False
    return None, False


def review(draft, samples, unit=None, args=None, context=None, witness=None):
    """Return bounded, draft-line findings. Never extrapolate a period."""
    args = args or {}
    if not _FAILURE.search(draft) or not _PROPERTY.search(draft):
        return {}
    blocks = _blocks(draft, args)
    if not blocks:
        return {}
    if witness is None:
        witness = replay.review(draft, samples, unit, args, context)
    unit = unit or witness.get("unit")
    proofs = {(q["line"], q.get("candidate_line"), q["claimed"]): q
              for q in witness.get("items", [])}
    items, issues = [], []
    total = conflicts = 0
    for line, sentence in _sentences(draft):
        block = replay._select(blocks, sentence)
        if block is None:
            continue
        ticks = _ticks(sentence, unit)
        proof = proofs.get((line, block[0], format(ticks[-1], "f"))) if ticks else None
        if proof and proof.get("status") != "unknown":
            continue
        _, parsed, delay = block[3]
        op = parsed[2]
        item = dict(line=line, candidate_line=block[0], operator=op,
                    offset_cycles=int(op == "|=>") + delay)
        kind, conflict = _advice(item, sentence, ticks, proof)
        if not kind:
            continue
        total += 1
        conflicts += int(conflict)
        item.update(kind=kind, status="contradicted" if conflict else "unknown")
        if "claim_times" in item:
            item["claim_unit"] = unit if unit in replay._SCALE else (
                "ps" if all(t[1] or t[3] for t in replay._times(sentence)) else "raw")
        target = issues if conflict else items
        if len(target) < _LIMIT:
            target.append(item)
    if not total:
        return {}
    visible = (issues + items)[:_LIMIT]
    return dict(status="contradicted" if issues else "review_required", partial=True,
                checked=conflicts, unchecked=total-conflicts, conflicts=conflicts,
                items=visible, issues=issues, omitted=total-len(visible),
                omitted_issues=conflicts-len(issues), unit=unit, scope=_NOTE)


def hint(report):
    """Do not echo free text from the draft or the capture into a Stop hook."""
    for item in report.get("issues") or report.get("items", []):
        line, offset = item.get("line"), item.get("offset_cycles")
        if (type(line) is not int or not 1 <= line <= 32768
                or type(offset) is not int or not 0 <= offset <= 1025):
            continue
        when = "同一采样沿" if not offset else f"第 {offset} 个后续采样沿"
        start, end = item.get("trigger_line"), item.get("evaluation_line")
        ref = (f"核对日志 L{start} 与 L{end} 的条件性推算。"
               if all(type(n) is int and 1 <= n <= 9007199254740991 for n in (start, end)) else "")
        return (f"核对答卷 L{line}。以前件末沿为起点，本次后件在{when}求值。{ref}"
                "区分前一笔失败和本次前件，沿后打印不能代替时钟沿。未实测勿写死首报时刻。")
    return ""
