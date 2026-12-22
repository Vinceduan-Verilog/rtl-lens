"""Check a proposed aligned write test, independently of the observed fault.

The contract is explicit: one dense byte range per independent frame. No
inference of bus width, packet merging, accepted writes or actual AW splits.
"""

import re


_LIMIT = (1 << 53) - 1
_COUNT = 16
_BEATS = 32
_WORD = {"type": ["integer", "string"], "minimum": 0, "maximum": _LIMIT,
         "pattern": r"^(?:0[xX][0-9a-fA-F]{1,32}|[0-9]{1,39})$", "maxLength": 39}
_ARRAY = {"type": "array", "minItems": 1, "maxItems": _BEATS, "items": _WORD}
SCHEMA = {
    "type": "object", "required": ["address", "length_bytes", "beat_bytes"],
    "additionalProperties": False,
    "description": (
        "Predict independent dense frames using aligned full-width INCR writes. "
        "address is the logical start. Supply per-frame length_bytes and bus beat_bytes. "
        "Signed gap_bytes is added to each length for the next start. "
        "Optional awaddr lists first AW per frame. wstrb lists every W beat in order. "
        "Use 0x strings for wide values. This checks the proposed test only."
    ),
    "properties": {
        "address": _WORD,
        "length_bytes": {"type": "integer", "minimum": 1, "maximum": _LIMIT},
        "beat_bytes": {"type": "integer", "enum": [1, 2, 4, 8, 16, 32, 64, 128]},
        "frames": {"type": "integer", "minimum": 1, "maximum": _COUNT},
        "gap_bytes": {"type": "integer", "minimum": -_LIMIT, "maximum": _LIMIT},
        "awaddr": _ARRAY, "wstrb": _ARRAY,
    },
}
_SCOPE = ("Conditional on independent dense frames and aligned full-width INCR. "
          "Check RTL packing, narrow/unaligned transfers and burst splits separately.")


def _word(value):
    if type(value) is int and 0 <= value <= _LIMIT:
        return value
    if type(value) is str and len(value) <= 39 and re.fullmatch(_WORD["pattern"], value):
        number = int(value, 16 if value[:2].lower() == "0x" else 10)
        if number < 1 << 128:
            return number
    raise ValueError("Use safe unsigned integers or decimal/0x strings up to 128 bits.")


def validate(plan):
    if (not isinstance(plan, dict) or not plan.keys() <= SCHEMA["properties"].keys()
            or not plan.keys() >= set(SCHEMA["required"])):
        raise ValueError("Supply verification_plan address, length_bytes and beat_bytes.")
    for key, low, high in (("length_bytes", 1, _LIMIT), ("beat_bytes", 1, 128),
                           ("frames", 1, _COUNT), ("gap_bytes", -_LIMIT, _LIMIT)):
        if key in plan and not (type(plan[key]) is int and low <= plan[key] <= high):
            raise ValueError(f"Use integer {key} within {low}..{high}.")
    width = plan["beat_bytes"]
    if width & (width - 1):
        raise ValueError("beat_bytes must be a power of two.")
    start = _word(plan["address"])
    size = plan["length_bytes"]
    end_start = start + (plan.get("frames", 1) - 1) * (size + plan.get("gap_bytes", 0))
    if min(start, end_start) < 0 or max(start, end_start) + size > 1 << 64:
        raise ValueError("Each frame must fit in the unsigned 64-bit address space.")
    for key in ("awaddr", "wstrb"):
        if key in plan:
            values = plan[key]
            if not isinstance(values, list) or not 1 <= len(values) <= _BEATS:
                raise ValueError(f"Use 1..{_BEATS} values for {key}.")
            for value in values:
                _word(value)


def _frames(plan):
    """Summarize inclusive byte endpoints in O(frames), even for huge transfers."""
    width, size = plan["beat_bytes"], plan["length_bytes"]
    step = size + plan.get("gap_bytes", 0)
    start = _word(plan["address"])
    full = (1 << width) - 1
    for i in range(plan.get("frames", 1)):
        last = start + size - 1
        first_word, lo = divmod(start, width)
        last_word, hi = divmod(last, width)
        count = last_word - first_word + 1
        head = full ^ ((1 << lo) - 1)
        tail = (1 << (hi + 1)) - 1
        if count == 1:
            head = tail = head & tail
        yield dict(frame=i, address=hex(start), last_byte=hex(last),
                   awaddr=hex(first_word * width), last_word=hex(last_word * width),
                   beats=count, first_wstrb=hex(head), last_wstrb=hex(tail),
                   requires_split=count > 256 or start // 4096 != last // 4096)
        start += step


def _compute(plan, line):
    rows = list(_frames(plan))
    beats = sum(row["beats"] for row in rows)
    report = dict(scope=_SCOPE, partial=True, checked=0, conflicts=0, unchecked=0, issues=[],
                  frames=len(rows), beats=beats if beats <= _LIMIT else str(beats),
                  requires_split=any(row["requires_split"] for row in rows),
                  items=rows if len(rows) <= 4 else rows[:3] + rows[-1:],
                  omitted_frames=max(0, len(rows) - 4))

    def compare(key, pos, claimed, actual):
        report["checked"] += 1
        if claimed != actual:
            report["conflicts"] += 1
            if len(report["issues"]) < 4:
                issue = dict(kind=key, index=pos, claimed=hex(claimed), actual=hex(actual))
                if line:
                    issue["line"] = line
                report["issues"].append(issue)

    for name, count in (("awaddr", len(rows)), ("wstrb", beats)):
        if name not in plan:
            continue
        claims = plan[name]
        if len(claims) != count:
            compare(name + "_count", 0, len(claims), count)
        if name == "awaddr":
            for i, (claim, row) in enumerate(zip(claims, rows)):
                compare(name, i, _word(claim), int(row["awaddr"], 16))
        else:
            j = 0
            for row in rows:
                for i in range(min(row["beats"], len(claims) - j)):
                    expected = (int(row["first_wstrb"], 16) if i == 0 else
                                int(row["last_wstrb"], 16) if i == row["beats"] - 1 else
                                (1 << plan["beat_bytes"]) - 1)
                    compare(name, j, _word(claims[j]), expected)
                    j += 1
    report["omitted_issues"] = report["conflicts"] - len(report["issues"])
    report["status"] = ("contradicted" if report["conflicts"] else
                        "matched" if report["checked"] else "computed")
    return report


# A strict one-line notation lets an offline answer file carry exactly the same
# assumptions as a structured request. Never interpret plain log assignments.
_PLAN = re.compile(r"^[ \t]*(?:verification_plan|验证方案)[ \t:：]+(?=[a-z_]+=)", re.I | re.ASCII)
_ASSIGN = re.compile(r"([a-z_]+)=(-?[\da-fxA-FX]+|\[[0-9a-fxA-FX, \t]+\])(?=[ \t]|$)", re.ASCII)
_FENCE = re.compile(r"^ {0,3}(\x60{3,}|~{3,})")
_EXAMPLE = re.compile(r"示例|反例|错例|误写|错误写法|不要使用|example|incorrect|wrong", re.I)


def _declarations(lines):
    """Suppress example plans, preserving actual SVA and physical line numbers."""
    mark = None
    example = False
    for n, s in enumerate(lines, 1):
        if mark:
            close = s.strip()
            if close.startswith(mark) and not close.strip(mark[0]):
                mark = None
                continue
        else:
            fence = _FENCE.match(s)
            if fence:
                mark, example = fence[1], False
                continue
        m = _PLAN.match(s)
        if m:
            if not mark and not example and not s.startswith(("    ", "\t")):
                yield n, s[m.end():].rstrip()
            # Neither examples nor declarations are prose about a WSTRB table.
            lines[n - 1] = ""
        elif not mark and s.strip():
            example = bool(_EXAMPLE.search(s))


def _inline(text):
    if not 1 <= len(text) <= 2048:
        raise ValueError
    plan = {}
    at = 0
    while at < len(text):
        m = _ASSIGN.match(text, at)
        if not m or m[1] in plan:
            raise ValueError
        key, value = m.groups()
        if key in ("awaddr", "wstrb") and value.startswith("["):
            plan[key] = [x.strip() for x in value[1:-1].split(",")]
        elif key == "address":
            plan[key] = value
        elif re.fullmatch(r"-?[0-9]{1,16}", value):
            plan[key] = int(value)
        else:
            raise ValueError
        at = m.end()
        while at < len(text) and text[at] in " \t":
            at += 1
    validate(plan)
    return plan


_FORECAST = re.compile(
    r"修(?:正|复|改)后|改后|验证方案|修复预测|post[- ]fix|after (?:the )?fix", re.I | re.ASCII)
_MASK = re.compile(r"wstrb|字节选通", re.I | re.ASCII)
_ADDRESSES = re.compile(r"aw(?:/w)?\s*(?:addr|地址)|地址|address", re.I | re.ASCII)
_CONSTANT = re.compile(r"每拍|均为|全为|相同|every beat|all beats", re.I | re.ASCII)
_PREDICTED = re.compile(r"0x[0-9a-f]|[0-9]+'h[0-9a-f]|[=:：|]\s*[0-9]", re.I | re.ASCII)
_UNSURE = re.compile(r"待核|不确定|未知|未确认|无法确认|unknown|unverified", re.I | re.ASCII)
_NARROW = re.compile(r"(?:<=|>=|==|<|>)\s*[a-z_]\w*(?:_bytes|_length|_size)\s*\[\s*[0-9]{1,2}\s*:\s*0\s*\]",
                     re.I | re.ASCII)


def _risks(lines, masks, assertions):
    """Flag missing premises only. Logical addresses can be valid test targets."""
    if masks:
        until = address = 0
        for n, s in enumerate(lines, 1):
            if _FORECAST.search(s):
                until = n + 16
            if n > until:
                continue
            if _ADDRESSES.search(s):
                address = n
            if (_MASK.search(s) and not _UNSURE.search(s)
                    and (_CONSTANT.search(s) or (address and n - address <= 3))
                    and any(_PREDICTED.search(t) for t in lines[n - 1:n + 3])):
                yield dict(kind="check_alignment", line=n)
                break
    if not assertions:
        return
    for n, s in enumerate(lines, 1):
        if _NARROW.search(s) and any(
                "|->" in t or "|=>" in t for t in lines[max(0, n - 4):n]):
            yield dict(kind="check_truncated_bound", line=n)
            break


def review(draft="", plan=None):
    """Return conditional predictions and distinguish static risks from errors."""
    if plan is not None:
        validate(plan)
    if not isinstance(draft, str) or len(draft) > 32768:
        draft = ""
    lower = draft.lower()
    inline = "verification_plan" in lower or "验证方案" in lower
    masks = "wstrb" in lower or "字节选通" in lower
    assertions = "|->" in draft or "|=>" in draft
    if not (inline or masks or assertions or plan is not None):
        return {}
    lines = draft.splitlines()
    line, skipped = None, 0
    for n, text in _declarations(lines if inline else ()):
        if plan is not None:
            skipped += 1
            continue
        try:
            plan = _inline(text)
            line = n
        except ValueError:
            skipped += 1
    leads = list(_risks(lines, masks and plan is None, assertions))
    if plan is None:
        if not (leads or skipped):
            return {}
        out = dict(status="inconclusive", partial=True, checked=0, conflicts=0,
                   items=[], issues=[], unchecked=0,
                   scope="Check prediction assumptions and guards in RTL before accepting the test.")
    else:
        out = _compute(plan, line)
    if leads:
        out.update(unresolved=leads, unchecked=len(leads))
    if skipped:
        out.update(limited=True, skipped=skipped, unchecked=out["unchecked"] + skipped)
    if out["unchecked"] and not out["conflicts"]:
        out["status"] = "inconclusive"
    return out


def hint(report):
    """Quote only validated coordinates, never arbitrary user text."""
    if not report:
        return ""
    for item in report.get("issues", []) + report.get("unresolved", []):
        n = item.get("line")
        start = f"答卷 L{n}。" if type(n) is int and 1 <= n <= 32768 else ""
        if item.get("kind") == "check_truncated_bound":
            return start + "断言上界有低位切片。检查满宽时是否回绕为零，以及前件是否允许该长度。"
        if item.get("kind") == "check_alignment":
            return start + "验证修复时分清逻辑首址与 AW 对齐地址。按实际总线宽度和拍内偏移逐拍重算 WSTRB。"
        kind = {"awaddr": "帧首 AWADDR", "wstrb": "WSTRB",
                "awaddr_count": "帧数", "wstrb_count": "W 拍数"}.get(item.get("kind"))
        pos, actual = item.get("index"), item.get("actual")
        if kind and type(pos) is int and 0 <= pos < _BEATS and isinstance(actual, str) and re.fullmatch(
                r"0x[0-9a-f]{1,32}", actual):
            where = "" if item["kind"].endswith("_count") else f"第 {pos + 1} 项"
            return start + f"按各帧独立、全宽对齐写入，{kind}{where}应为 {actual}。核实拆包与总线宽度。"
    if report.get("limited"):
        return "验证方案参数不全或多组条件并存。逐组核对 address、length_bytes 和 beat_bytes。"
    if report.get("requires_split"):
        return "范围跨越 4 KiB 边界或超过 256 拍，核对实际拆包和每段的末拍。"
    return ""
