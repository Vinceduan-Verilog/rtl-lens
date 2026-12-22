"""Separate the end of an antecedent, evaluation and an actual SVA report.

Reason about one single-clock implication at a time. A failure at the instant
of an enabled attempt can belong to an older attempt. Only contradict explicit
same-attempt claims. Reuse witness replay for conditional failure estimates.
"""

import re
from decimal import Decimal, localcontext
from itertools import islice

import assertion_candidates as candidates
import assertion_syntax
import assertion_witness as replay
import observation_gaps as gaps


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
    r"总线(?:上|的)?(?:报错|失败)|测试台|测试平台|软件|固件|读回|读出|\$fatal|"
    r"\b(?:TB|UVM|monitor|checker|testbench|scoreboard|software|firmware|SW|FW)\b|"
    r"不能|不代表|不足|无从|不等于|无关|未确认|错误说法|误认为|错误地|"
    r"(?:说法|结论|描述|判断|表述)\s*(?:有误|不对|不正确|不成立|错了|不准确|是错的)|"
    r"前一|上拍|上周期|上(?:一|个|一个)(?:采样|时钟)?(?:拍|沿|周期)|先前|另一|上次|上笔|另笔|其他|其它|"
    r"也许|或许|可能|假定|前后|随后|同时存在|同一时刻.*不同|不同尝试|前一次|先不论|原先|误报|"
    r"\b(?:older|previous|another|unknown|different|earlier|might|could)\b",
    re.I | re.A,
)
_RELATION = re.compile(r"^\s*##\s*([0-9]{1,4})\s+(?=\S)")
_PERIOD = re.compile(
    r"(?:(?<![A-Za-z0-9_.])(?P<clock>[A-Za-z_]\w{0,63})\s*(?:的\s*)?)?"
    r"(?:时钟)?周期\s*(?:为|是|=|：|:)?\s*"
    r"(?P<duration>[0-9]{1,32}(?:\.[0-9]{1,18})?)\s*(?P<unit>[munpf]?s)"
    r"(?![A-Za-z0-9_+\-]|[.][0-9])", re.I | re.A,
)
_END = re.compile(r"前件|触发沿|(?<!\w)E\s*[=：:]|\bantecedent\b", re.A | re.I)
_ANCHOR = re.compile(r"前件末沿|前件(?:已)?(?:命中|成立|满足)|触发沿|(?<!\w)E\s*[=：:]", re.A)
_CHECK = re.compile(r"后件|检查|求值|评估|失败|报错|首报|违例|违规")
_TARGET = re.compile(r"后件|断言|本属性|该属性|首报|(?:检查|求值|评估)沿|\b(?:SVA|assertion|consequent)\b",
                     re.I | re.A)
_FIRST = re.compile(r"首报|首次|首个|最早|\bfirst\b", re.I | re.A)
_UNCERTAIN = re.compile(
    r"假设|估计|不明|推断|假想|或为|约|若|未证|未验证|不确定|暂按|待确认|假定|"
    r"预测|未必|候选|也可|设为|不适用|不是|不等|猜测|假如|不正确|不成立|有误|不对|"
    r"跨域|跨时钟|复位期间|复位打断|取消|未使能|未命中|未成立|不满足|未满足|未采样"
)
_CLOCK_WORD = re.compile(r"(?<!\w)\w{0,60}(?:clk|clock)(?:\d+|_\w{1,32})?(?!\w)", re.A | re.I)
_NOTE = ("One attempt, assuming the gate holds and no disable. An older attempt can fail "
         "on a new trigger. Arithmetic checks use stated periods. First sampled is local "
         "to the observed epoch. Neither is a simulator report.")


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


def _prose(draft):
    for start, part, reason, fenced in candidates._sections(draft):
        if reason or fenced:
            continue
        for line, raw in enumerate(part.splitlines(), start):
            if len(raw) > 4096 or raw.startswith(("    ", "\t")):
                continue
            clean = raw.replace("*", "").replace("\x60", "")
            for s in re.split(r"[。；;！]|[，,](?=\s*(?:修正|修复)后)", clean):
                if (len(s) <= 768 and not candidates._START.search(s)
                        and not replay._NEGATIVE.search(s) and not _SKIP.search(s)):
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


def _durations(sentence):
    if "周期" in sentence and not _UNCERTAIN.search(sentence):
        for m in _PERIOD.finditer(sentence):
            if not re.match(r"\s*(?:到|至|或|/|±|~|～|[+\-]|\d)", sentence[m.end():]):
                yield m["clock"], (m["duration"], m["unit"].lower())


def _periods(prose):
    """Keep declarations separate by clock. A gap between events is not a period."""
    periods = {}
    for _, sentence in prose:
        for clock, value in _durations(sentence):
            if clock:
                periods.setdefault(clock, set()).add(value)
    return periods


def _timing_statement(sentence, clocks):
    return not (_POST.search(sentence) or _UNCERTAIN.search(sentence)
                or replay._RELATIVE.search(sentence)
                or any(not clocks or token != clocks[0][1] for token in _CLOCK_WORD.findall(sentence))
                or re.search(r"复位|reset|NBA", sentence, re.I | re.A))


def _anchors(sentence):
    """An explicit antecedent end, optionally paired with an evaluation time."""
    plain = _PERIOD.sub("", sentence)
    tokens = list(islice(replay._TICK.finditer(plain), 3))
    if len(tokens) not in (1, 2):
        return None
    begin = tokens[0]
    head, tail = plain[:begin.start()], plain[tokens[-1].end():]
    gap = plain[begin.end():tokens[-1].start()]
    if not (_END.search(head) or re.search(r"^\s*(?:沿)?触发", gap)):
        return None
    if len(tokens) == 1:
        if (_CHECK.search(head) or _FAILURE.search(tail)
                or not (_ANCHOR.search(head) or re.match(r"\s*(?:采样)?(?:成立|满足|命中)", tail))):
            return None
    else:
        # A later symptom in the same sentence need not be this attempt's check.
        left = re.split(r"[，,、]", gap)[-1]
        right = re.split(r"[，,、]", tail, maxsplit=1)[0]
        clause = left + " " + right
        if not (_TARGET.search(clause) and _CHECK.search(clause)):
            return None
    if (_FAILURE.search(head) or re.search(r"之前|之后|先于|后来|误差|偏差|另一个", gap)
            or re.match(r"\s*(?:之?内|以?[前后]|左右|起|以来|至|到|以外)", tail)):
        return None
    # An unrelated signal assignment must not be read as a time.
    for prefix, tick in zip((head, gap), tokens):
        if re.search(r"[A-Za-z_]\w*\s*=\s*$", prefix, re.A) and not re.search(
                r"(?<!\w)E\s*=\s*$", prefix, re.A):
            return None
        if not (tick[1] or tick[3]) and not re.search(
                r"(?:[（(在于@]|(?:时间|时刻|沿|拍|(?<!\w)E(?:\+\d+)?)\s*[为:=：]?)\s*$",
                prefix, re.A):
            return None
    return tokens


def _calculation(sentence, block, item, periods, unit, observed):
    """Prefer replay of the exact attempt. Keep period arithmetic conditional."""
    clocks = block[3][0]
    if not clocks or unit == "mixed" or not _timing_statement(sentence, clocks):
        return None
    anchors = _anchors(sentence)
    if not anchors:
        return None
    values = list(periods.get(clocks[0][1], ()))
    # An unqualified period can only bind inside the very same timing statement.
    values.extend(t for clock, t in _durations(sentence) if clock is None)
    if not values and not observed:
        return None
    if unit not in replay._SCALE:
        if unit is not None or not all(t[1] or t[3] for t in anchors):
            return None
        unit = (anchors[0][1] or anchors[0][3]).lower()
    times = [replay._convert(t, unit) for t in anchors]
    if None in times:
        return None
    start = times[0]
    if start in observed:
        attempt = observed[start]
        expected = Decimal(attempt["evaluation_time"])
        kind = "sampled_evaluation"
        item.update(attempt, basis="sampled_pre_edges")
    else:
        with localcontext() as ctx:
            ctx.prec = 80
            durations = {Decimal(value).scaleb(replay._SCALE[u] - replay._SCALE[unit])
                         for value, u in values}
            if len(durations) != 1:
                return None
            period = durations.pop()
            if period <= 0:
                return None
            offset = item["offset_cycles"]
            expected = start + period * offset
        kind = "period_arithmetic"
        item.update(assumed_period=format(period, "f"), basis="draft_arithmetic",
                    formula=f"{start:f} + {offset} * {period:f} = {expected:f}")
    item.update(trigger_time=format(start, "f"),
                expected_time=format(expected, "f"), claim_unit=unit)
    if len(times) == 2:
        item["claimed"] = format(times[1], "f")
        return kind, times[1] != expected
    return kind, False


def _capture(block, samples, args, context, unit, diagnose):
    """Replay across attempts in one reset epoch, without treating a selected
    trigger as the first possible one. Unobserved attempts can still be earlier.
    """
    context = samples if context is None else context
    spec = args.get("assertion", {})
    if spec.get("operator", block[3][1][2]) != block[3][1][2]:
        return None, gaps.report("binding")
    if block[3][2] or spec.get("enable_after") or spec.get("delay"):
        return None, gaps.report("delay")
    if "[" in block[2]:
        return None, gaps.report("indexed_input", fields=gaps.inputs(block))
    if unit == "mixed":
        return None, gaps.report("unit")
    if (len(samples) > 512 or len(context) > 512 or
            any(b["line"] != a["line"] + 1 for a, b in zip(context, context[1:])) or
            any(r.get(k) for r in context
                for k in ("clipped", "truncated", "weak_time_field", "unterminated"))):
        return None, gaps.report("window")
    if not samples:
        return None, gaps.report("pre_sample", "clock", "scope", fields=gaps.inputs(block))
    unit = replay.timing._axis(context, unit)
    if unit not in replay._SCALE:
        return None, gaps.report("unit")
    records = list(replay._records(samples))
    selected = spec.get("line")
    # Validate the supplied line and domain before expanding the attempt set.
    raw = (*block[:3], "")
    ambiguous = list(replay._ambiguous(context, records))
    reasons = {} if diagnose else None
    try:
        _, rows = replay._clocked(raw, records, args, ambiguous)
        pivot = rows[-1][1][0] if selected is None else next(
            rec[0] for row, rec in rows if row["line"] == selected)
        attempts, barriers = replay._attempts(
            raw, records, {"scope": args.get("scope", {})}, context, {}, ambiguous, gaps=reasons)
    except (ValueError, StopIteration):
        return None, gaps.unbound(block, samples, args, records, ambiguous) if diagnose else None
    if any(t < 0 or t == pivot for t in barriers):
        reset = args.get("scope", {}).get("reset")
        return None, gaps.report("reset", fields=[reset] if reset else (), lines=[selected])
    low = max((t for t in barriers if t < pivot), default=Decimal(-1))
    high = min((t for t in barriers if t > pivot), default=Decimal("Infinity"))
    observed = {Decimal(a["trigger_time"]): a for a in attempts
                if "evaluation_time" in a and low < Decimal(a["trigger_time"])
                and Decimal(a["evaluation_time"]) < high}
    first = next((a for a in observed.values() if "conditional_failure_time" in a), None)
    if first:
        first = dict(first, candidate_line=block[0], status="conditional", unit=unit,
                     basis="sampled_pre_edges")
    missing = gaps.within(block, rows, spec, attempts, low, high, reasons) if diagnose and not first else None
    return (observed, first, low, high, unit), missing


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


def review(draft, samples, unit=None, args=None, context=None, witness=None, *, diagnose=False):
    """Keep arithmetic, observed attempts and simulator reports separate."""
    args = args or {}
    arithmetic = bool(("周期" in draft or samples) and _END.search(draft))
    automatic = args.get("assertion", {}).get("property_text")
    diagnose = bool((automatic and samples) or
                    (diagnose and (automatic or candidates._START.search(draft))))
    if not (diagnose or automatic or arithmetic or (_FAILURE.search(draft) and _PROPERTY.search(draft))):
        return {}
    blocks = _blocks(draft, args)
    if not blocks:
        if diagnose and (automatic or any(
                not reason and candidates._OPERATOR.search(text)
                and (candidates._WRAPPER.search(text) or candidates._CLOCK.search(text))
                for _, text, reason in candidates._extract(draft))):
            return dict(status="review_required", partial=True, checked=0, unchecked=0,
                        conflicts=0, issues=[], items=[], observation_gaps=gaps.report("binding"))
        return {}
    if witness is None:
        witness = replay.review(draft, samples, unit, args, context)
    unit = unit or witness.get("unit")
    proofs = {(q["line"], q.get("candidate_line"), q["claimed"]): q
              for q in witness.get("items", [])}
    prose = list(_prose(draft))
    periods = _periods(prose) if arithmetic else {}
    first, observed, missing = None, {}, None
    wants_first = diagnose or automatic or any(
        _FIRST.search(s) and _PROPERTY.search(s) and _FAILURE.search(s)
        and _timing_statement(s, blocks[0][3][0]) for _, s in prose)
    if len(blocks) == 1 and (wants_first or any(
            arithmetic and _END.search(s) and _timing_statement(s, blocks[0][3][0])
            and _anchors(s) for _, s in prose)):
        capture, missing = _capture(blocks[0], samples, args, context, unit, wants_first)
        if capture:
            observed, first, low, high, unit = capture
            if not wants_first:
                first = None
        if not wants_first:
            missing = None
    elif len(blocks) > 1 and wants_first:
        missing = gaps.report("binding")
    items, issues = [], []
    total = conflicts = matched = 0
    for line, sentence in prose:
        timed = arithmetic and _END.search(sentence)
        failure = _PROPERTY.search(sentence) and _FAILURE.search(sentence)
        if (not timed and not failure) or replay._RELATIVE.search(sentence):
            continue
        block = replay._select(blocks, sentence)
        if block is None:
            continue
        ticks = _ticks(sentence, unit)
        proof = proofs.get((line, block[0], format(ticks[-1], "f"))) if ticks else None
        _, parsed, delay = block[3]
        op = parsed[2]
        item = dict(line=line, candidate_line=block[0], operator=op,
                    offset_cycles=int(op == "|=>") + delay)
        if proof and proof.get("status") == "contradicted":
            continue
        if (first and proof and replay._global_first(sentence) and len(ticks) == 1
                and _timing_statement(sentence, block[3][0])
                and low < ticks[0] < high and Decimal(first["conditional_failure_time"]) < ticks[0]):
            item.update(first, claimed=format(ticks[0], "f"))
            kind, conflict = "earlier_sampled_failure", True
        elif proof and proof.get("status") == "conditional":
            continue
        elif timed and (result := _calculation(sentence, block, item, periods, unit, observed)):
            kind, conflict = result
            matched += int(not conflict and "claimed" in item)
        elif failure:
            kind, conflict = _advice(item, sentence, ticks, proof)
        else:
            continue
        if not kind:
            continue
        total += 1
        conflicts += int(conflict)
        status = "conditional" if kind in ("period_arithmetic", "sampled_evaluation") else "unknown"
        item.update(kind=kind, status="contradicted" if conflict else status)
        if "claim_times" in item:
            item["claim_unit"] = unit if unit in replay._SCALE else (
                "ps" if all(t[1] or t[3] for t in replay._times(sentence)) else "raw")
        target = issues if conflict else items
        if len(target) < _LIMIT:
            target.append(item)
    if not total and not first and not missing:
        return {}
    visible = (issues + items)[:_LIMIT]
    out = dict(status="contradicted" if issues else "review_required", partial=True,
               checked=conflicts+matched, unchecked=total-conflicts-matched, conflicts=conflicts,
               items=visible, issues=issues, omitted=total-len(visible),
               omitted_issues=conflicts-len(issues), unit=unit, scope=_NOTE)
    if first:
        out["first_sampled"] = first
    elif missing:
        out["observation_gaps"] = missing
        if not total:
            out.pop("scope")
    return out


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
        if item.get("kind") in ("period_arithmetic", "sampled_evaluation"):
            if item.get("status") != "contradicted":
                continue
            formula, unit = item.get("formula"), item.get("claim_unit")
            if (item.get("kind") == "sampled_evaluation" and ref
                    and isinstance(unit, str) and unit in replay._SCALE
                    and isinstance(item.get("expected_time"), str)
                    and re.fullmatch(r"[0-9]{1,32}(?:\.[0-9]{1,18})?", item["expected_time"])):
                return (f"核对答卷 L{line}。{ref}此次后件检查沿为 {item['expected_time']} {unit}。"
                        "检查更早尝试，未实测勿断定首报。")
            if (isinstance(formula, str) and len(formula) <= 112
                    and re.fullmatch(r"[0-9. +*=]+", formula)
                    and isinstance(unit, str) and unit in replay._SCALE):
                return (f"核对答卷 L{line}。按文中周期，后件检查沿为 {formula} {unit}。"
                        "再核实实际周期、复位和更早尝试，勿当作实测首报。")
        if item.get("kind") == "earlier_sampled_failure" and ref:
            return f"核对答卷 L{line}。同一复位段内已有更早的失败候选。{ref}未实测勿断定首报。"
        return (f"核对答卷 L{line}。以前件末沿为起点，本次后件在{when}求值。{ref}"
                "区分前一笔失败和本次前件，沿后打印不能代替时钟沿。未实测勿写死首报时刻。")
    return gaps.hint(report.get("observation_gaps"))
