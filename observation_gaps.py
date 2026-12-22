"""Bounded sampling advice for an implication without a witnessed failure.

These diagnostics do not evaluate a property, infer a clock or count as issues.
Only the witness engine supplies trigger, evaluation and failure lines.
"""

import re
from decimal import Decimal

import assertion_scope
import assertion_syntax
import assertion_timing as timing
import assertion_witness as replay
from consumption_review import _columns
from sample_check import _number


_ACTION = {
    "binding": "单独核对一条受支持的单时钟属性，确认与答卷、operator 一致",
    "delay": "另行逐沿核对额外延迟和使能生效沿",
    "indexed_input": "平面日志无法确定下标映射，逐沿补选址和对应元素，区分历史与当前取值",
    "window": "补连续未截断的原始记录，保留复位和异步取消",
    "unit": "统一并明确时间单位",
    "clock": "对齐属性的 clock 和 edge，分开不同域",
    "edge": "明确记录对应的 edge=posedge 或 edge=negedge",
    "scope": "限定唯一实例 scope，核对前件行与信号映射",
    "metadata": "将信号与日志保留字段分开命名",
    "pre_sample": "按同一实例同一时钟沿补 sample=pre，沿后打印不能替代",
    "cycle": "补同一复位段连续且唯一的 cycle，不能按打印顺序推一拍",
    "reset": "核对复位和 disable，取消前后分段重采",
    "history": "回放未覆盖更早帧，另核 $past 和 $stable 的历史值",
    "input": "补采所列输入的逐沿已知值，核对 X/Z 和 RTL 名称映射",
    "width": "核对输入的位宽、符号和表达式语义",
    "trigger": "定位使能有效且前件成立的采样沿",
    "no_failure": "已回放的后件未失败，核对更早尝试和实际断言报错记录",
}


def report(*codes, fields=(), lines=()):
    keys = list(dict.fromkeys(codes))[:4]
    out = dict(codes=keys, action="。".join(_ACTION[k] for k in keys[:2]) + "。")
    names = sorted({k for k in fields if re.fullmatch(r"[A-Za-z_]\w{0,63}", k, re.A)})
    if names:
        out["fields"] = names[:6]
    refs = [n for n in lines if type(n) is int and 1 <= n <= timing._LIMIT]
    if refs:
        out["lines"] = list(dict.fromkeys(refs))[:2]
    return out


def hint(gaps):
    # Stop feedback must not interpolate fields, raw text or the action string.
    if isinstance(gaps, dict) and isinstance(gaps.get("codes"), list):
        for key in gaps["codes"][:4]:
            if isinstance(key, str) and key in _ACTION:
                return f"断言首报未定，{_ACTION[key]}。"
    return ""


def inputs(block):
    disable, trigger, _, check = block[3][1]
    return set().union(*(assertion_scope._names(n) for n in (disable, trigger, check)))


def attach_earlier(result, samples):
    """Reuse an independent early_state lead. A post is never a check edge."""
    gap = result.get("assertion_edge", {}).get("observation_gaps", {})
    trigger = gap.get("trigger_line")
    if not trigger or len(samples) > 512:
        return
    for item in result.get("early_state", {}).get("items", ()):
        if (item.get("kind") != "blocked_change" or item.get("sample") != "post"
                or item.get("before_line") != trigger or item.get("later_line") not in gap.get("lines", ())
                or item.get("field") not in gap.get("fields", ())):
            continue
        refs = (trigger, item["line"], item["later_line"])
        if not refs[0] < refs[1] < refs[2]:
            return
        seen = [timing._sample(row) for row in samples if row["line"] in refs]
        if (len(seen) == 3 and all(seen) and len({r[1] for r in seen}) == 1
                and seen[0][1][2] and seen[0][0] <= seen[1][0] < seen[2][0]):
            gap["earlier_change"] = dict(before_line=trigger, after_line=item["line"],
                                         sample="post", status="lead_only")
        return


def _metadata(row, key, required=None):
    """Name deficient tags on a specific row, without using it as evidence."""
    rec = timing._sample(row)
    codes = []
    if rec:
        _, (_, clock, polarity), fields, _ = rec
        if clock != key[0]:
            codes.append("clock")
        if polarity != key[1]:
            codes.append("edge")
    else:
        try:
            event, fields = _columns(row.get("text", ""))
        except (ValueError, RecursionError):
            event, fields = None, {}
        if not event:
            return None if required is not None else report("window", lines=[row["line"]])
        if not fields.get("scope"):
            codes.append("scope")
        if timing._clock(fields) != key[0]:
            codes.append("clock")
        if not fields.get("edge"):
            codes.append("edge")
    if required is not None and not required.intersection(fields):
        return None
    if not timing._pre(fields):
        codes.append("pre_sample")
    return report(*(codes or ["scope", "window"]), lines=[row["line"]])


def unbound(block, samples, args, records, ambiguous):
    """Describe a failed clock/scope binding. Never fill inputs from another scope."""
    clocks, parsed, _ = block[3]
    reserved = replay._RESERVED.intersection(inputs(block))
    if reserved:
        return report("metadata", fields=reserved)
    spec, scope = args.get("assertion", {}), args.get("scope", {})
    edge, name = clocks[0] if clocks else (scope.get("edge"), scope.get("clock"))
    if not name or not edge or name != scope.get("clock", name) or edge != scope.get("edge", edge):
        return report("clock")
    key = name, "rise" if edge == "posedge" else "fall"
    required = set(assertion_scope._names(parsed[1]))
    if not required:
        return report("binding")
    matching = [(row, rec) for row, rec in records if rec[1][1:] == key]
    owners = {rec[1][0] for _, rec in matching if required.intersection(rec[2])}
    if len(owners) > 1:
        return report("scope")
    if matching and not owners and required:
        return report("input", "scope", fields=required)
    selected = spec.get("line")
    if selected is not None and not any(row["line"] == selected for row, _ in matching):
        target = next((r for r in samples if r["line"] == selected), None)
        if not target:
            return report("window")
        return _metadata(target, key)
    if not matching:
        for row in samples:
            if target := _metadata(row, key, required):
                return target
        return report("clock", "pre_sample", "scope", fields=required)
    if ambiguous:
        return report("pre_sample", "scope")
    return report("scope", "window")


def within(block, rows, spec, attempts, low, high, reasons):
    """Explain one incomplete attempt in the same epoch, never a new verdict."""
    parsed = block[3][1]
    disable, trigger, operator, check = parsed
    local = [(row["line"], rec) for row, rec in rows if low < rec[0] < high]
    pending = {a["trigger_line"]: a for a in attempts
               if low < Decimal(a["trigger_time"]) < high and not a.get("satisfied")}
    selected = spec.get("line")
    focus = selected if selected in pending else next(iter(pending), selected)
    if focus is None:
        if any(a.get("satisfied") and low < Decimal(a["trigger_time"]) < high for a in attempts):
            return report("no_failure")
        focus = local[0][0]
    index = next(i for i, (line, _) in enumerate(local) if line == focus)
    at, dest = local[index], local[index + 1] if index + 1 < len(local) else None
    lines, codes = [focus], []
    # Reuse the parser's bounded temporal walk. A false gate needs no consequent.
    source = parsed if focus in pending else (disable, trigger, "|->", None)
    try:
        required = {(frame - 1, name) for frame, name, _, _ in assertion_syntax.accesses(*source)}
    except ValueError:
        return report("history", fields=inputs(block), lines=lines)
    if focus in pending:
        offset = int(operator == "|=>")
        if offset and not dest:
            if high.is_finite():
                return report("reset", lines=lines)
            codes.append("pre_sample")
        if focus in reasons:
            codes.append(reasons[focus])
        elif offset and not dest and _number(at[1][2].get("cycle")) is None:
            codes.append("cycle")
        if offset and dest:
            lines.append(dest[0])
    history = {name for delta, name in required if delta < 0}
    if history:
        codes.append("history")
    missing = set()
    for delta, row in enumerate((at, dest)):
        names = {name for shift, name in required if shift == delta}
        missing.update(names - timing._frame(row[1][2], names).keys() if row else names)
    if missing:
        codes.append("input")
    if not pending and not attempts and (high.is_finite() or low >= 0):
        codes.append("reset")
    if not codes:
        if focus in pending:
            codes.append("width")
        elif any(a.get("satisfied") and a["trigger_line"] == focus for a in attempts):
            codes.append("no_failure")
        elif high.is_finite() or low >= 0:
            codes.append("reset")
        else:
            codes.append("trigger")
    # When cycle identity is unproven, logged values cannot stand in for the next pre edge.
    if "cycle" in codes and not missing:
        missing.update(assertion_scope._names(check))
    out = report(*codes, fields=missing | history, lines=lines)
    if focus in pending and ("input" in codes or "cycle" in codes):
        out["trigger_line"] = focus
    return out
