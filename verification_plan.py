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
_PER_FRAME = {"awaddr": "帧首 AWADDR", "frame_address": "逻辑首址", "last_byte": "末字节地址",
              "last_word": "末拍对齐地址", "first_wstrb": "首拍 WSTRB", "last_wstrb": "末拍 WSTRB"}
_LISTS = (*_PER_FRAME, "wstrb", "guard_bytes")
SCHEMA = {
    "type": "object", "required": ["address", "length_bytes", "beat_bytes"],
    "additionalProperties": False,
    "description": (
        "Predict independent dense frames using aligned full-width INCR writes. "
        "address is the logical start. Supply per-frame length_bytes and bus beat_bytes. "
        "Signed gap_bytes is added to each length for the next start. "
        "Per-frame claims: frame_address and last_byte are inclusive logical bounds, "
        "awaddr and last_word are aligned first AW and last beat bases, "
        "first_wstrb and last_wstrb are endpoint masks. wstrb lists every W beat in order. "
        "guard_bytes lists byte addresses no frame should write. adjacent_overlap_bytes "
        "claims shared bytes per adjacent pair (frames >= 2). "
        "Use 0x strings for wide values. This checks the proposed test only."
    ),
    "properties": {
        "address": _WORD,
        "length_bytes": {"type": "integer", "minimum": 1, "maximum": _LIMIT},
        "beat_bytes": {"type": "integer", "enum": [1, 2, 4, 8, 16, 32, 64, 128]},
        "frames": {"type": "integer", "minimum": 1, "maximum": _COUNT},
        "gap_bytes": {"type": "integer", "minimum": -_LIMIT, "maximum": _LIMIT},
        "adjacent_overlap_bytes": {"type": "integer", "minimum": 0, "maximum": _LIMIT},
        **dict.fromkeys(_LISTS, _ARRAY),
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


def _stride(plan):
    return plan["length_bytes"] + plan.get("gap_bytes", 0)


def validate(plan):
    if (not isinstance(plan, dict) or not plan.keys() <= SCHEMA["properties"].keys()
            or not plan.keys() >= set(SCHEMA["required"])):
        raise ValueError("Supply verification_plan address, length_bytes and beat_bytes.")
    for key, low, high in (("length_bytes", 1, _LIMIT), ("beat_bytes", 1, 128),
                           ("frames", 1, _COUNT), ("gap_bytes", -_LIMIT, _LIMIT),
                           ("adjacent_overlap_bytes", 0, _LIMIT)):
        if key in plan and not (type(plan[key]) is int and low <= plan[key] <= high):
            raise ValueError(f"Use integer {key} within {low}..{high}.")
    width = plan["beat_bytes"]
    if width & (width - 1):
        raise ValueError("beat_bytes must be a power of two.")
    start = _word(plan["address"])
    size = plan["length_bytes"]
    end_start = start + (plan.get("frames", 1) - 1) * _stride(plan)
    if min(start, end_start) < 0 or max(start, end_start) + size > 1 << 64:
        raise ValueError("Each frame must fit in the unsigned 64-bit address space.")
    if "adjacent_overlap_bytes" in plan and plan.get("frames", 1) < 2:
        raise ValueError("Use adjacent_overlap_bytes with at least two frames.")
    for key in _LISTS:
        if key in plan:
            values = plan[key]
            if not isinstance(values, list) or not 1 <= len(values) <= _BEATS:
                raise ValueError(f"Use 1..{_BEATS} values for {key}.")
            for value in values:
                number = _word(value)
                if key == "guard_bytes" and number >= 1 << 64:
                    raise ValueError("Use unsigned 64-bit byte addresses for guard_bytes.")


def _frames(plan):
    """Summarize inclusive byte endpoints in O(frames), even for huge transfers."""
    width, size = plan["beat_bytes"], plan["length_bytes"]
    step = _stride(plan)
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

    def compare(key, pos, claimed, actual, **detail):
        report["checked"] += 1
        if claimed != actual:
            report["conflicts"] += 1
            if len(report["issues"]) < 4:
                issue = dict(kind=key, index=pos, claimed=hex(claimed), actual=hex(actual), **detail)
                if line:
                    issue["line"] = line
                report["issues"].append(issue)

    if len(rows) > 1:
        step = _stride(plan)
        overlap = max(0, plan["length_bytes"] - abs(step))
        report.update(stride_bytes=step if abs(step) <= _LIMIT else str(step),
                      adjacent_overlap_bytes=overlap)
        if overlap:
            lo = _word(plan["address"]) + max(0, step)
            report["first_pair_overlap"] = [hex(lo), hex(lo + overlap - 1)]
        if "adjacent_overlap_bytes" in plan:
            compare("adjacent_overlap_bytes", 0, plan["adjacent_overlap_bytes"], overlap)

    for name in (*_PER_FRAME, "wstrb"):
        if name not in plan:
            continue
        count = beats if name == "wstrb" else len(rows)
        claims = plan[name]
        if len(claims) != count:
            compare(name + "_count", 0, len(claims), count)
        if name in _PER_FRAME:
            field = "address" if name == "frame_address" else name
            for i, (claim, row) in enumerate(zip(claims, rows)):
                compare(name, i, _word(claim), int(row[field], 16))
        else:
            j = 0
            for row in rows:
                for i in range(min(row["beats"], len(claims) - j)):
                    expected = (int(row["first_wstrb"], 16) if i == 0 else
                                int(row["last_wstrb"], 16) if i == row["beats"] - 1 else
                                (1 << plan["beat_bytes"]) - 1)
                    compare(name, j, _word(claims[j]), expected)
                    j += 1
    if "guard_bytes" in plan:
        # Use active lanes, including omitted frames. Frame indices do not imply commit order.
        bounds = [(int(r["address"], 16), int(r["last_byte"], 16)) for r in rows]
        for pos, guard in enumerate(plan["guard_bytes"]):
            byte = _word(guard)
            writers = [i for i, (lo, hi) in enumerate(bounds) if lo <= byte <= hi]
            compare("guard_bytes", pos, 0, len(writers), address=hex(byte), writer_frames=writers)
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
        if key in _LISTS and value.startswith("["):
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


def _one_plan(text):
    if not text or ("verification_plan" not in text.lower() and "验证方案" not in text):
        return
    entries = _declarations(text.splitlines())
    first = next(entries, None)
    if first and not next(entries, None):
        try:
            return _inline(first[1])
        except ValueError:
            return


def changed_test(previous, current):
    """Changing to a different passing experiment is not confirming the original test."""
    old = _one_plan(previous)
    if not old or _compute(old, None)["status"] != "matched":
        return
    new = _one_plan(current)
    if not new:
        return "not_compared"

    def setup(plan):
        frames = plan.get("frames", 1)
        return (_word(plan["address"]), plan["beat_bytes"], plan["length_bytes"],
                frames, plan.get("gap_bytes", 0) if frames > 1 else 0)

    if setup(old) != setup(new):
        return "setup"
    if any(key in old and key not in new for key in (*_PER_FRAME, "wstrb", "adjacent_overlap_bytes")):
        return "coverage"
    if set(map(_word, old.get("guard_bytes", ()))) - set(map(_word, new.get("guard_bytes", ()))):
        return "guards"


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
        key = item.get("kind")
        if not isinstance(key, str):
            continue
        if key == "check_truncated_bound":
            return start + "断言上界有低位切片。检查满宽时是否回绕为零，以及前件是否允许该长度。"
        if key == "check_alignment":
            return start + "验证修复时分清逻辑首址与 AW 对齐地址。按实际总线宽度和拍内偏移逐拍重算 WSTRB。"
        if key == "guard_bytes":
            address = item.get("address")
            if isinstance(address, str) and re.fullmatch(r"0x[0-9a-f]{1,16}", address):
                return start + f"保护字节 {address} 落在计划写入范围内。按所有帧的有效字节核对保护区。"
        pos, actual = item.get("index"), item.get("actual")
        if not (type(pos) is int and 0 <= pos < _BEATS and isinstance(actual, str)
                and re.fullmatch(r"0x[0-9a-f]{1,32}", actual)):
            continue
        if key == "adjacent_overlap_bytes":
            return start + f"相邻帧重叠 {int(actual, 16)} 字节。按帧长加有符号间隔重算步距，注意反向移动。"
        count = key.endswith("_count")
        field = key[:-6] if count else key
        kind = "WSTRB" if field == "wstrb" else _PER_FRAME.get(field)
        if key == "wstrb_count" and int(actual, 16) > _BEATS:
            return start + (f"共 {int(actual, 16)} 个 W 拍，超过 wstrb 的 {_BEATS} 项上限。"
                            "用 first_wstrb、last_wstrb 逐帧核对首末拍，中间拍另验。")
        if kind and count:
            return start + f"按各帧独立、全宽对齐写入，{kind} 应列 {int(actual, 16)} 项。"
        if kind:
            return start + f"按各帧独立、全宽对齐写入，{kind} 第 {pos + 1} 项应为 {actual}。核实拆包与总线宽度。"
    if report.get("limited"):
        return "验证方案参数不全或多组条件并存。逐组核对 address、length_bytes 和 beat_bytes。"
    notes = ""
    if report.get("requires_split"):
        notes += "范围跨越 4 KiB 边界或超过 256 拍，核对实际拆包和每段的末拍。"
    if report.get("adjacent_overlap_bytes"):
        notes += "相邻帧写入范围重叠。逐帧核对掩码，再按实际提交顺序检查重叠字节的最终值。"
    return notes
