"""Plan one small FSDB window from an explicit time or a bounded failure excerpt."""

import re

from fsdb_reader import MAX_TIME, SCALE, UNITS, parse_time


MAX_TEXT = 4096
_FLAGS = re.ASCII | re.IGNORECASE
_LOCAL_UNITS = {
    "飞秒": "fs", "皮秒": "ps", "纳秒": "ns", "微秒": "us", "毫秒": "ms", "秒": "s",
    "µs": "us", "μs": "us",
}
_STAMP = re.compile(
    r"(?<![a-z0-9_$+'./-])(?<![0-9],)([+-]?[0-9]+(?:\.[0-9]+)?(?:e[+-]?[0-9]+)?)"
    r"(?:[ \t]*(fs|ps|ns|us|ms|s|[µμ]s|[飞皮纳微毫]?秒|ticks?))?(?![a-z0-9_$/]|\.[0-9])", _FLAGS
)
_VCS = re.compile(
    r'(\b(?:Fatal|Error):)\s*"[^"]+",\s*[0-9]+:\s*\S+:\s*(?=(?:at time|started at|failed at))',
    _FLAGS,
)
_UVM = re.compile(r"(\bUVM_(?:ERROR|FATAL))\s+[^@]+?\.svh?\([0-9]+\)\s*(?=@)", _FLAGS)
_LEVEL = re.compile(r"\b(?:uvm_)?(info|warning|error|fatal)\b", _FLAGS)
_FAIL = re.compile(
    r"\b(?:(?:uvm_)?(?:error|fatal)|fail(?:s|ed|ure)?|mismatch|violation|timed out|timeout)\b"
    r"|出错|报错|错误|异常|失败|超时|失配|不匹配|不一致|断言触发", _FLAGS
)
_MARK = re.compile(
    r"(?:@|\bat\b\s*(?:time\b)?|\b(?:sim(?:ulation)?\s*)?time\b|\bt\s*(?=[:=])"
    r"|(?:时间|时刻)(?:为|是|在)?|在|于|仿真到)\s*[:：=]?\s*$", _FLAGS
)
_POINT = re.compile(
    r"(?:@|at time|t\s*[:=]|(?:sim(?:ulation)? )?time\s*[:=]|仿真(?:时间|时刻)[为是：:=]?)",
    _FLAGS,
)
_QUANTITY = re.compile(
    r"\s*(?:这[一个]\s*)?(?:个|笔|次|路|拍|位|字节|号|通道|条|包|组|行|段|级|周期|长度|'s?[bodh]|"
    r"(?:id|beats?|cycles?|bits?|bytes?|packets?|transactions?|[kmgt]?i?b)\b)", _FLAGS
)
_ACTUAL = re.compile(r"\b(?:actual(?:ly)?|observed|got|seen)\b|实际|实测|观测到|却", _FLAGS)
_NOT_OBSERVED = re.compile(
    r"\b(?:expect(?:ed|ing|ation)?|exp|should|must|would|planned|scheduled|predicted|due|deadline"
    r"|if|no|not|never|without|before|after|until|within|duration|period|latency|delay|offset"
    r"|count|addr(?:ess)?|start(?:s|ed)?|began|finish(?:es|ed)?)\b"
    r"|预期|期望|期待|预计|应当|应该|理应|计划|假设|如果|若|没有|并未|未见|不会|未发生|不应|尚未"
    r"|未在|不曾|周期|延时|延迟|持续|耗时|地址|计数|开始|结束", _FLAGS
)
_RELATIVE = re.compile(
    r"^\s*(?:[+/]|之?[前后内]|(?:ago|later|earlier|before|after|clock period|delay)\b)", _FLAGS
)
_RANGE = re.compile(r"^\s*(?:[~-](?=\s*(?:[0-9]|$))|到|至|左右|附近|(?:to|until|through)\b)", _FLAGS)
_DENIAL = re.compile(
    r"^(?:(?:was|were|is|are|did|does|had|has|will|would|should)\s+(?:not|never|expected"
    r"|planned|predicted)\b|(?:did|does|was|is|has)n['’]t\b|(?:not|never)\s+(?:observed|seen"
    r"|detected|reported|reproduced|present)\b|(?:时(?:刻)?\s*)?(?:并|还|仍|尚|也|一直)?"
    r"(?:没(?:有)?|无|未|不曾|不会|不应)(?:观察到|发现|出现|发生|产生)?(?:任何|新的)?\s*"
    r"(?:报错|出错|错误|异常|失败|超时|失配|触发))", _FLAGS
)
_CLAUSE = re.compile(r"[,;，；。!?！？]")
_LIST = re.compile(r"[,，、]?\s*(?:or|and|或者?|及|和|与|以及)?", _FLAGS)
_BARE = re.compile(r"(?:\b(?:uvm_)?(?:error|fatal|failed)|错误|报错|出错|失败)\s*[:：]?\s*$", _FLAGS)
_THRESHOLD = re.compile(
    r"(?:timeout\s+(?:time|(?:set|configured)\s+at)|超时时间[为是]?)\s*[:：=]?\s*$", _FLAGS
)
_NEXT = "Check the failure line and its time unit. Set at to an exact time or a verified FSDB tick."


def failure_line(text):
    """Filter potential report lines. A keyword alone cannot establish an observed time."""
    return isinstance(text, str) and bool(_FAIL.search(text))


def _groups(line):
    """Visit each gap once. Group lists such as 'at 1 ns and 2 ns' before classification."""
    stamps, previous = [], 0
    for match in _STAMP.finditer(line):
        if not match[2]:
            # Whitespace is normalized. A marker fits in the last 32 characters.
            if not _MARK.search(line, max(0, match.start() - 32), match.start()):
                continue
            if _QUANTITY.match(line, match.end()):
                continue
        gap = line[previous:match.start()].strip()
        left = _CLAUSE.split(gap)[-1].strip()
        mark = _MARK.search(left)
        joiner = gap[:-len(mark[0])].strip() if mark else gap
        if stamps and not _LIST.fullmatch(joiner):
            yield head, stamps, gap
            stamps = []
        if not stamps:
            head = left
        stamps.append(match)
        previous = match.end()
    if stamps:
        yield head, stamps, line[previous:]


def _observations(text):
    """Yield timestamp fields only. A unitless log number is never an FSDB tick."""
    prior_failure = False
    lines = text.splitlines()
    for raw in lines:
        # File and hierarchy names can legally contain words like expected or count.
        line = re.sub(r"\s+", " ", raw).strip()
        line = _UVM.sub(r"\1 ", _VCS.sub(r"\1 ", line))
        level = _LEVEL.search(line)
        if level and level[1].lower() in ("info", "warning"):
            prior_failure = False
            continue
        failed = _FAIL.search(line)
        continuation = prior_failure and re.match(r"^\s*#?\s*Time\s*[:=]", line, _FLAGS)
        prior_failure = failed and not _NOT_OBSERVED.search(line[:failed.start()])
        listed = False
        for index, (left, stamps, suffix) in enumerate(_groups(line)):
            mark = _MARK.search(left)
            another = listed and mark and mark[0].startswith("@")
            header = level and index == 0 and level.end() <= stamps[0].start()
            listed = False
            parts = _CLAUSE.split(suffix, 2)
            right = parts[0].strip()
            if _RELATIVE.match(right) or _THRESHOLD.search(left) or _NOT_OBSERVED.search(left):
                continue
            # VCS prints both "started at" and "failed at". Only the latter
            # identifies the assertion failure. Ignore expectations in the body.
            standalone = left in ("", "[", "仿真在") or _MARK.fullmatch(left)
            if standalone and len(parts) > 1 and right in ("", "]", "时", "时刻", "处"):
                right = parts[1].strip()
            if _DENIAL.match(right):
                prior_failure = False
                continue
            after = _FAIL.search(right)
            actual = _ACTUAL.search(left)
            context = header or continuation or _FAIL.search(left) or actual
            prefixed = (after and (mark or actual or left in ("", "[", "断言"))
                        and not _NOT_OBSERVED.search(right[:after.start()]))
            field = len(lines) == 1 and _POINT.fullmatch(left) and not _NOT_OBSERVED.search(right)
            if not (another or mark and context or prefixed or field or _BARE.search(left)):
                continue
            listed = True
            source = "log" if level or continuation else "symptom"
            if _RANGE.match(right):
                yield None, source
                continue
            for match in stamps:
                unit = (match[2] or "").lower()
                value = match[1] + _LOCAL_UNITS.get(unit, unit) if unit else None
                yield value, source


def no_anchor(text):
    """True only if a bounded symptom has no observed time, even an unresolved one."""
    return (isinstance(text, str) and len(text) <= MAX_TEXT
            and next(_observations(text), None) is None)


def _stop(reason, status="needs_time", step=_NEXT):
    return dict(status=status, notes=[reason], next=step)


def _extract(text, unit):
    if not isinstance(text, str) or len(text) > MAX_TEXT:
        return _stop("Use a failure excerpt of at most 4096 characters, or supply at.")
    found = {}
    invalid = False
    for value, source in _observations(text):
        try:
            tick = parse_time(value, unit)
        except ValueError:
            invalid = True
            continue
        found.setdefault(tick, source)
    if len(found) > 1 or found and invalid:
        return _stop("Conflicting or unresolved failure times. Select one failure.", "ambiguous")
    if invalid:
        return _stop("A failure timestamp lacks a unit or is not an exact FSDB tick.")
    if not found:
        result = _stop("No observed failure time. The last recorded tick is not evidence.")
        result["reason"] = "no_anchor"
        return result
    return found.popitem()


def _ticks(value):
    if type(value) is int and 0 <= value <= MAX_TIME:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,20}", value):
        return parse_time(value)
    raise ValueError("Invalid tick limit or recording bound.")


def choose(info, *, at=None, text="", span=None, period=None, max_ticks=None):
    """Propose a window using wave_info metadata only. Explicit at overrides text.

    Span bounds end - start. Otherwise request three clock periods before the
    target plus one tick, and one period after it. Without a period, try 40 ns.
    A ready result still needs wave_read to confirm coverage and observed values.
    """
    scale = info.get("time_unit") if isinstance(info, dict) else None
    unit = SCALE.fullmatch(scale) if isinstance(scale, str) else None
    if not unit:
        return _stop("Missing or unsupported time_unit.", step="Check the scale in wave_info.")
    first, last = info.get("first_tick"), info.get("last_tick")
    try:
        low = 0 if first is None else _ticks(first)
        high = MAX_TIME if last is None else _ticks(last)
        limit = _ticks(info.get("max_ticks", 1_000_000))
        if max_ticks is not None:
            limit = min(limit, _ticks(max_ticks))
        if not limit or low > high:
            raise ValueError
    except ValueError:
        return _stop("Invalid bounds or tick limit.", step="Check wave_info and max_ticks.")

    try:
        if at is None:
            result = _extract(text, scale)
            if isinstance(result, dict):
                return result
            target, basis = result
        else:
            target, basis = parse_time(at, scale), "explicit"
        width = parse_time(span, scale) if span is not None else None
        cycle = parse_time(period, scale) if period is not None else None
        if width == 0 or cycle == 0:
            raise ValueError
    except ValueError:
        return _stop("Use exact tick strings or physical times. Span and period must be positive.",
                     step="Check at, span and period against the wave_info time unit.")
    if not low <= target <= high:
        return _stop("Failure time outside recorded bounds. Check the capture and time reference.")
    if target == low:
        return _stop("No recorded tick precedes the target. Its edge cannot be checked.",
                     step="Use an earlier capture, or check only the initial value via wave_read.")

    notes = []
    if first is None or last is None:
        notes.append("Recording bounds incomplete. Check coverage in wave_read.")
    if width is None:
        if cycle is not None:
            width = cycle * 4 + 1
            notes.append("Requested three periods before and one after, plus one prior tick.")
        else:
            width = max(1, 40 * UNITS["ns"] // (int(unit[1]) * UNITS[unit[2]]))
            notes.append("No period supplied. Probe only. Check through_tick and the clock edges.")
    if width > limit:
        width = limit
        notes.append("Span reduced to the tick limit.")
    # The value at start is the initial state. Only (start, end] contains edges.
    left = target - (width - width // 4)
    right = target + width // 4
    if left < low or right > high:
        notes.append("Window clipped to recording bounds.")
    return dict(status="ready", start=str(max(low, left)), end=str(min(high, right)),
                at=str(target), basis=basis, notes=notes)
