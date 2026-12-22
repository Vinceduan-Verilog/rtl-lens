"""Compare proposed SVA failure times with bounded, two-state sampled attempts.

An enabled implication and a failing consequent need separate evidence. Never
read the next printed event as the next tick or a post-NBA value as a sample.
"""

import re
from collections import Counter
from decimal import Decimal, localcontext

import assertion_candidates as candidates
import assertion_scope
import assertion_semantics as sem
import assertion_timing as timing
import reset_barrier
from sample_check import _number
from consumption_review import _columns, _phases


_SCALE = {"s": 0, "ms": -3, "us": -6, "ns": -9, "ps": -12, "fs": -15}
_TICK = re.compile(
    r"(?<![A-Za-z0-9_.+\-])(?:(?P<prefix>[munpf]?s)\s*=\s*)?"
    r"(?P<number>[0-9]{1,32}(?:\.[0-9]{1,18})?)"
    r"(?:\s*(?P<unit>[munpf]?s))?(?![A-Za-z0-9_+]|[.][0-9])", re.I
)
_FAILURE = re.compile(r"评估失败|失败|首报|违规|违例|报错|fail(?:s|ed|ure)?\b", re.I)
_ASSERT = re.compile(r"断言|首报|评估(?:沿|失败)|\b(?:SVA|assertion)\b", re.I | re.A)
_NEGATIVE = re.compile(
    r"不会|不应|不能|没有|未曾|不在|未在|并非|不是|未失败|未报错|未发生|不失败|不报错"
    r"|不可能|误写|修复后|修正后|预计不会|不得|先前误|原先误"
    r"|反例|假设|例如|示例|可能|是否|如果|若|假如|要是|万一|倘|不再|不曾|未出现|尚未|无需"
    r"|不一定|未必|不应该|并未|不会再|不必|是错误的|说法错误|[?？“”‘’「」『』\"]"
    r"|\b(?:no|not|never|may|example|if|unless|suppose|within|after|before)\b", re.I
)
_RELATIVE = re.compile(
    r"延迟|延时|间隔|推迟|提前|持续|等待|相对|经过|再过|至少|最多|约为|大约|超过|"
    r"晚于|早于|之后才|下一拍才|下个周期才|下一周期才|下一沿才"
)
_RESERVED = frozenset(
    "clock clk cycle edge phase sample stage scope event time timestamp".split()
) | _SCALE.keys()
_MAX = 8


def _convert(token, unit):
    """A bare claim uses the capture time axis. Never assume an unknown unit is ns."""
    before, value, after = token.groups()
    label = (before or after or "").lower()
    if not label:
        return Decimal(value)
    if unit not in _SCALE or (before and after and before.lower() != after.lower()):
        return None
    with localcontext() as ctx:
        ctx.prec = 70
        return Decimal(value).scaleb(_SCALE[label] - _SCALE[unit])


def _times(sentence):
    for m in _TICK.finditer(sentence):
        left, right = sentence[:m.start()].rstrip(), sentence[m.end():].lstrip()
        if left.endswith(("=", "+", "-", "第", "L", "l", "周期", "宽度", "→", "->")):
            continue
        if right.startswith(("+", "-", "拍", "次", "个", "周期", "→", "->")):
            continue
        if (m[1] or m[3] or left.endswith(("在", "于", "@", "时刻", "时间", "(", "（", "at"))
                or re.match(r"沿|处|时|评估|失败|报错", right)):
            yield m


def _claims(draft, unit, blocks):
    """Accept explicit prose only. Ambiguous alternatives must stay unbound."""
    for start, part, reason, fenced in candidates._sections(draft):
        if reason or fenced:
            continue
        for line, raw in enumerate(part.splitlines(), start):
            if raw.startswith(("    ", "\t")) or len(raw) > 4096:
                continue
            clean = raw.replace("*", "").replace("~", "").replace("\x60", "")
            for sentence in re.split(r"[。；;！]|[，,](?=\s*(?:修正|修复)后)", clean):
                if (_NEGATIVE.search(sentence) or _RELATIVE.search(sentence)
                        or not _FAILURE.search(sentence)):
                    continue
                near = any(0 <= line - end <= 10 for _, end, _, _ in blocks)
                if not _ASSERT.search(sentence) and not (
                    near and re.search(r"故障行为|原\s*RTL|该属性|本属性|原设计|本记录", sentence, re.I)
                ):
                    continue
                ticks = list(_times(sentence))
                if not ticks:
                    continue
                anchor = None
                if len(ticks) == 2 and re.search(
                    r"触发|前件|antecedent|trigger", sentence[ticks[0].end():ticks[1].start()], re.I
                ):
                    anchor = _convert(ticks[0], unit)
                elif len(ticks) != 1:
                    continue
                tick = ticks[-1]
                # A trigger followed by an untimed failure is not a failure time.
                tail = sentence[tick.end():]
                if re.match(r"\s*(?:之?内|以?[前后]|之[前后]|左右|起|以来|至|到|以外)", tail):
                    continue
                # A time belonging to an earlier bus/TB failure must not be
                # carried over to an untimed assertion in the next clause.
                mention = _ASSERT.search(tail)
                if (not _ASSERT.search(sentence[:tick.start()]) and mention
                        and (re.search(r"[,，、]", tail) or _FAILURE.search(tail[:mention.start()]))):
                    continue
                if re.search(r"触发|前件|trigger", tail, re.I) and not _FAILURE.search(
                    sentence[:tick.start()]
                ):
                    continue
                if len(ticks) == 2 and not _FAILURE.search(tail):
                    continue
                yield (line, _convert(tick, unit), tick[0], anchor, sentence)


def _select(blocks, sentence):
    matches = []
    for block in blocks:
        _, _, text, _ = block
        name = re.search(r"\bproperty\s+([A-Za-z_]\w*)\s*;", text, re.A)
        if name and re.search(r"\b" + re.escape(name[1]) + r"\b", sentence, re.A):
            matches.append(block)
    if len(matches) == 1:
        return matches[0]
    if len(blocks) == 1 and not re.search(r"备选|替代|alternative", sentence, re.I):
        return blocks[0]


def _clocked(block, records, args, ambiguous):
    _, _, text, reason = block
    if reason:
        raise ValueError
    clocks, parsed = candidates._key(text)
    scope = args.get("scope", {})
    if not clocks and "clock" in scope and "edge" in scope:
        clocks = [(scope["edge"], scope["clock"])]
    if len(clocks) != 1:
        raise ValueError
    edge, name = clocks[0]
    if scope.get("edge", edge) != edge or scope.get("clock", name) != name:
        raise ValueError
    polarity = "rise" if edge == "posedge" else "fall"
    matching = [(row, rec) for row, rec in records if rec[1][1:] == (name, polarity)]
    signals = set(assertion_scope._names(parsed[1]))
    if not signals or signals.intersection(_RESERVED):
        raise ValueError
    # A silent sibling may have the same clock and fields. No cross-scope join.
    owners = {rec[1] for _, rec in matching if signals.intersection(rec[2])}
    if len(owners) != 1:
        raise ValueError
    owner = next(iter(owners))[0]
    if any((s is None or s == owner) and (c is None or c == name) for s, c in ambiguous):
        raise ValueError
    local = [(r, rec) for r, rec in matching if rec[1] in owners]
    selected = args.get("assertion", {}).get("line")
    if selected is not None:
        matches = [r for r, _ in local if r["line"] == selected]
        if len(matches) != 1:
            raise ValueError
    if any(a[1][0] >= b[1][0] for a, b in zip(local, local[1:])):
        raise ValueError
    return parsed, local


def _frame(fields, names):
    values = {}
    for name in names.intersection(fields):
        try:
            values[name] = sem._observation(fields[name])
        except ValueError:
            # X/Z on an irrelevant input cannot supply a value or rewrite an edge.
            continue
    return values


def _disable_times(context, disable, scope):
    """An asynchronous disable can cancel an attempt even between clock samples."""
    if not disable:
        return
    names = set(assertion_scope._names(disable))
    for row in context:
        text = row.get("text", "")
        if not any(name in text for name in names):
            continue
        try:
            event, fields = _columns(text)
        except (ValueError, RecursionError):
            event, fields = None, {}
        if not event:
            yield Decimal(-1)
            continue
        if not names.intersection(fields) or not reset_barrier.affects(fields.get("scope"), scope):
            continue
        try:
            sampled = sem._Replay([{}, _frame(fields, names), {}])
            if sampled.word(disable, 1).bits == 0:
                continue
        except ValueError:
            pass
        tick = row.get("time")
        if row.get("weak_time_field") or not isinstance(tick, str) or not timing._DECIMAL.fullmatch(tick):
            yield Decimal(-1)
        else:
            yield Decimal(tick)


def _attempts(block, records, args, context, resets, ambiguous):
    parsed, local = _clocked(block, records, args, ambiguous)
    disable, trigger, operator, check = parsed
    names = set().union(*(set(assertion_scope._names(n)) for n in (trigger, disable, check)))
    # Metadata are not signal observations. A vector's index order and array
    # layout cannot be reconstructed from a flat log.
    if names.intersection(_RESERVED) or "[" in block[2]:
        raise ValueError
    cycles = Counter(_number(rec[2].get("cycle")) for _, rec in local)
    identity = local[0][1][1]
    scope = identity[0]
    if scope not in resets:
        resets[scope] = list(timing._barriers(context, scope, Decimal(-1), 0))
    barriers = resets[scope] + list(_disable_times(context, disable, scope))
    selected = args.get("assertion", {}).get("line")
    frames = [_frame(rec[2], names) for _, rec in local]
    total = []
    for i, (row, rec) in enumerate(local):
        if rec[3] or (selected is not None and row["line"] != selected):
            continue
        at, _, values, _ = rec
        try:
            frame = frames[i]
            replay = sem._Replay([{}, frame, {}])
            gate = replay.word(trigger, 1).bits
            if not gate or (disable and replay.word(disable, 1).bits != 0):
                continue
        except ValueError:
            continue
        witness = {"trigger_time": format(at, "f"), "trigger_line": row["line"]}
        total.append(witness)
        dest, target = row, rec
        if operator == "|=>":
            if i + 1 == len(local):
                continue
            dest, target = local[i + 1]
            number = _number(values.get("cycle"))
            if (number is None or number >= timing._LIMIT or cycles[number] != 1
                    or _number(target[2].get("cycle")) != number + 1
                    or cycles[number + 1] != 1 or target[3]):
                continue
            next_frame = frames[i + 1]
            if any(frame[k][:2] != next_frame[k][:2] for k in frame.keys() & next_frame.keys()):
                continue
            replay.frames[2] = next_frame
        if any(t < 0 or at <= t <= target[0] for t in barriers):
            total.pop()
            continue
        witness.update(evaluation_time=format(target[0], "f"), evaluation_line=dest["line"])
        try:
            result = sem._attempt(replay, *parsed)
        except ValueError:
            continue
        if result == "violated":
            witness["conditional_failure_time"] = witness["evaluation_time"]
        elif result == "satisfied":
            witness["satisfied"] = True
    return total, barriers


_LOCAL_ATTEMPT = re.compile(
    r"(?:仅限|只看|针对|限于|就|对于|仅对|从)\s*(?:日志\s*)?L[0-9]+"
    r"|(?:这个|该|当前|目标|本|这|选中|指定)(?:次|笔|个)?(?:的)?(?:尝试|触发|传输|请求|事务|交易|命令|任务)"
    r"|(?:这|本|该)一?笔|第\s*[0-9一二三四五六七八九十]+\s*笔"
    r"|\b(?:(?:this|target|selected|current) (?:attempt|transaction|transfer)|for L[0-9]+)\b",
    re.I | re.A,
)


def _global_first(sentence):
    return (re.search(r"首(?:次|个|报)|最早|\bfirst\b", sentence, re.I | re.A)
            and not _LOCAL_ATTEMPT.search(sentence))


def _assess(item, attempts, barriers, anchor, tick, first):
    if first:
        # "First after reset" is relative to the current epoch. An observation
        # before a reset cannot refute an onset after it.
        last = max((t for t in barriers if t <= tick), default=Decimal(-1))
        attempts = [x for x in attempts if Decimal(x["trigger_time"]) > last]
    if anchor is not None:
        attempts = [x for x in attempts if Decimal(x["trigger_time"]) == anchor]
    failures = [x for x in attempts if "conditional_failure_time" in x]
    earlier = next((x for x in failures if Decimal(x["conditional_failure_time"]) < tick), None)
    at_tick = next((x for x in attempts if "evaluation_time" in x
                    and Decimal(x["evaluation_time"]) == tick), None)
    if first and earlier:
        item.update(earlier, status="contradicted", kind="earlier_failure",
                    actual=earlier["conditional_failure_time"])
    elif at_tick and "conditional_failure_time" in at_tick:
        item.update(at_tick, status="conditional")
    elif at_tick and at_tick.get("satisfied"):
        item.update(at_tick, status="contradicted", kind="consequent_holds")
    elif anchor is not None and len(failures) == 1:
        item.update(failures[0], status="contradicted", kind="wrong_failure_edge",
                    actual=failures[0]["conditional_failure_time"])
    elif len(attempts) == 1:
        item.update(attempts[0])
        item["reason"] = ("No witnessed failure for that time. Verify sampling and initialize "
                          "missing signals. An unlogged attempt is possible.")
    elif failures:
        item.update(failures[0], reason="Check another failing attempt in the window.")
    else:
        item["reason"] = "Need one matching enabled pre-edge attempt and consequent."


def _records(samples):
    for row in samples:
        if row.get("clipped") or row.get("truncated"):
            continue
        rec = timing._sample(row)
        if rec and rec[1][2] and timing._pre(rec[2]):
            yield row, rec


def _ambiguous(context, records):
    """Reject a possible intervening/repeated tick hidden by an invalid tag."""
    usable = {r["line"] for r, _ in records}
    for row in context:
        if row["line"] in usable:
            continue
        text = row.get("text", "")
        if any(row.get(k) for k in ("clipped", "truncated", "weak_time_field", "unterminated")):
            yield None, None
            continue
        try:
            event, fields = _columns(text)
        except (ValueError, RecursionError):
            event, fields = None, {}
        if not event:
            if "cycle" in text or "sample=pre" in text:
                yield None, None
            continue
        phases = _phases(fields)
        if phases and all(phase == "post" for phase in phases):
            continue
        if "cycle" not in fields and not phases:
            continue
        clocks = [fields[k] for k in ("clock", "clk", "domain") if k in fields]
        scope = fields.get("scope")
        for clock in clocks or [None]:
            yield scope if isinstance(scope, str) else None, clock


def review(draft, samples, unit=None, args=None, context=None):
    """Audit explicit failure claims, keeping unknown and conditional reports distinct."""
    if not _FAILURE.search(draft):
        return {}
    args = args or {}
    blocks = [
        (line, line + text.count("\n"), text, reason)
        for line, text, reason in candidates._extract(draft)
        if reason != candidates._NEGATIVE
    ]
    explicit = args.get("assertion", {}).get("property_text")
    if not blocks and explicit and not candidates._START.search(draft):
        blocks = [(None, 0, explicit, "")]
    if not blocks:
        return {}
    if unit is None:
        labels = {m[1] for row in samples
                  if (m := re.match(r"([munpf]?s)=", row.get("text", "")))}
        if len(labels) == 1:
            unit = labels.pop()
        elif labels:
            unit = "mixed"
    claims = list(_claims(draft, unit, blocks[:_MAX]))
    if not claims:
        return {}
    records = list(_records(samples))
    context = samples if context is None else context
    ambiguous = list(_ambiguous(context, records))
    lines = [row["line"] for row in context]
    gap = any(b != a + 1 for a, b in zip(lines, lines[1:]))
    items, issues, cache, resets = [], [], {}, {}
    for line, claim, raw, anchor, sentence in claims[:_MAX]:
        item = dict(line=line, claimed=format(claim, "f") if claim is not None else raw,
                    status="unknown")
        items.append(item)
        if anchor is not None:
            item["claimed_trigger"] = format(anchor, "f")
        block = _select(blocks, sentence) if len(blocks) <= _MAX else None
        if not block:
            item["reason"] = "Bind the failure time to one named assertion."
            continue
        item["candidate_line"] = block[0]
        if claim is None or unit == "mixed":
            item["reason"] = "Verify time units."
            continue
        if block not in cache:
            try:
                if len(records) > 512 or (gap and "|=>" in block[2]):
                    raise ValueError
                # A primary clock override cannot bind an unclocked alternative.
                local = args if len(blocks) == 1 else {}
                cache[block] = _attempts(block, records, local, context, resets, ambiguous)
            except ValueError:
                cache[block] = None
        attempts = cache[block]
        if attempts is None:
            item["reason"] = "Verify the exact clock, polarity, scope, inputs and property."
            continue
        first = bool(_global_first(sentence))
        _assess(item, *attempts, anchor, claim, first)
        if item["status"] == "contradicted":
            issues.append(dict(item))
    checked = sum(x["status"] != "unknown" for x in items)
    return dict(
        status="contradicted" if issues else "review_required",
        checked=checked, unchecked=len(claims)-checked, conflicts=len(issues),
        items=items, issues=issues, omitted_issues=0, omitted=len(claims)-len(items),
        partial=True, unit=unit,
        scope="Two-state sampled attempts only. Conditional on complete clock/reset monitoring, "
              "matching scope and consecutive cycle counters for |=>. Not simulator reports. "
              "A matching time does not prove this is the first failure.",
    )
