"""Cross-check complete unsigned packs and explicit slices in one statement.

These are internal arithmetic checks. An equation in a proposed repair is
neither a sampled value nor a declaration of an RTL layout.
"""

from collections import namedtuple
import re

from answer_numbers import _WORD
from sample_check import _number
from table_review import _REPAIR

Check = namedtuple("Check", "actual claimed metadata")
UNRESOLVED = object()
_FLAGS = re.ASCII | re.I
_NAME = r"(?:[A-Za-z_][0-9A-Za-z_]{0,63}|记录|报文|打包值|寄存器)"
_SIZED = re.compile(r"([1-9][0-9]{0,2})'([dhob])([0-9a-f](?:_?[0-9a-f])*)", _FLAGS)
_DIGITS = re.compile(_WORD, _FLAGS)
_JOIN = re.compile(r" *(?:==?|为|是|等于|即|变为|应为) *")
_SLICE = re.compile(rf"({_NAME})? *\[ *([0-9]{{1,3}}) *(?:: *([0-9]{{1,3}}) *)?\]")
_FORECAST = rf"{_REPAIR}|预测|预计|预期|假设|\bexpected\b"
_PREDICT = re.compile(_FORECAST + r"|应为", _FLAGS)
_PREFIX = re.compile(
    rf"^(?:{_FORECAST}|打包结果|打包后|拼接后|计算结果) *[:：,]? *", _FLAGS
)
_GROUPED = re.compile(r"\b0x[0-9a-f]+(?:_[0-9a-f]+){2,}\b", _FLAGS)


def _unsigned(value):
    if type(value) is int and 0 <= value < 1 << 53:
        return value
    if type(value) is str and len(value) <= 258 and _DIGITS.fullmatch(value):
        n = _number(value.replace("_", ""))
        if n is not None:
            return n
    raise ValueError("Use unsigned literals up to 256 bits. Send integers above 2^53-1 as strings.")


def _part(width, value):
    if type(width) is not int or not 1 <= width <= 256 or value.bit_length() > width:
        raise ValueError("Each unsigned part must fit its explicit width of 1..256 bits.")
    return width, value


def _pack(parts, claimed, basis):
    """Parts in most significant first order. Neither truncate nor infer padding."""
    if not 2 <= len(parts) <= 16:
        raise ValueError("Use 2..16 packed parts.")
    width = sum(size for size, _ in parts)
    if width > 256:
        raise ValueError("Total packed width exceeds 256 bits.")
    rebuilt = lo = 0
    mismatches = []
    for size, value in reversed(parts):
        rebuilt |= value << lo
        if (claimed >> lo) & ((1 << size) - 1) != value:
            mismatches.append([lo + size - 1, lo])
        lo += size
    meta = dict(width=width, basis=basis, mismatched_parts=mismatches[::-1])
    if claimed.bit_length() > width:
        meta["excess_bits"] = True
    return Check(rebuilt, claimed, meta)


def structured(item):
    """Validate fields[].parts at the MCP boundary before any arithmetic."""
    parts = item.get("parts")
    if (item.keys() != {"parts", "value"} or not isinstance(parts, list)
            or not 2 <= len(parts) <= 16):
        raise ValueError("Supply a value and 2..16 parts in high-to-low order.")
    fields = []
    for entry in parts:
        if not isinstance(entry, dict) or entry.keys() != {"width", "value"}:
            raise ValueError("Each packed part needs width and value.")
        fields.append(_part(entry["width"], _unsigned(entry["value"])))
    return _pack(fields, _unsigned(item["value"]), "arithmetic")


def _sized(text):
    m = _SIZED.fullmatch(text.strip())
    if not m or len(m[3]) > 511:
        raise ValueError
    base = {"b": 2, "o": 8, "d": 10, "h": 16}[m[2].lower()]
    return _part(int(m[1]), int(m[3].replace("_", ""), base))


def _concat(text, basis):
    pieces = _JOIN.split(text)
    if len(pieces) == 3 and re.fullmatch(_NAME, pieces[0]):
        pieces = pieces[1:]
    if len(pieces) != 2:
        raise ValueError
    left, right = pieces
    if right.startswith("{"):
        left, right = right, left
    if not (left.startswith("{") and left.endswith("}")):
        raise ValueError
    parts = [_sized(item) for item in left[1:-1].split(",")]
    if "'" in right:
        width, value = _sized(right)
        if width != sum(size for size, _ in parts):
            raise ValueError
    else:
        value = _unsigned(right)
    return _pack(parts, value, basis)


def _slices(text, basis):
    pairs = text.split(",")
    if not 2 <= len(pairs) <= 17:
        raise ValueError
    target = None
    slices = []
    for pair in pairs:
        key, raw = _JOIN.split(pair.strip())
        value = _unsigned(raw)
        field = _SLICE.fullmatch(key)
        if field:
            hi, lo = int(field[2]), int(field[3] or field[2])
            if hi > 255:
                raise ValueError
            _part(hi - lo + 1, value)
            slices.append((lo, hi, value, field[1]))
        elif not target and re.fullmatch(_NAME, key):
            target, claimed = key, value
        else:
            raise ValueError
    if not target or not slices:
        raise ValueError
    # A plain "A=value, A[7:0]=x" already belongs to draft_bits.
    if len(slices) == 1 and basis != "prediction" and not text.startswith("["):
        return None
    if any(name and name != target for _, _, _, name in slices):
        # Adjacency does not establish field ownership, even for "payload" or
        # "record". A suggested layout cannot contradict an independent signal.
        return UNRESOLVED if basis == "prediction" and _GROUPED.search(text) else None
    previous = -1
    complete = True
    mismatch = None
    parts = []
    for lo, hi, value, _ in sorted(slices, key=lambda item: item[0]):
        if lo <= previous:
            raise ValueError
        complete &= lo == previous + 1
        previous = hi
        size = hi - lo + 1
        parts.append((size, value))
        observed = (claimed >> lo) & ((1 << size) - 1)
        if observed != value:
            mismatch = Check(value, observed, dict(hi=hi, lo=lo, basis=basis, partial=True))
    if complete and len(parts) > 1 and claimed.bit_length() <= previous + 1:
        result = _pack(parts[::-1], claimed, basis)
    elif mismatch:
        result = mismatch
    else:
        # No whole-record success from a subset of the bits.
        return UNRESOLVED
    return result


def statement(sentence):
    """Return a comparison, an unresolved pack or None for other draft checks."""
    prediction = _PREDICT.search(sentence)
    basis = "prediction" if prediction else "arithmetic"
    text = " ".join(sentence.replace("，", ",").replace("＝", "=").split())
    text = _PREFIX.sub("", text, count=1)
    try:
        if "{" in text and "'" in text and _JOIN.search(text):
            return _concat(text, basis)
        if "[" in text and "," in text and ":" in text:
            return _slices(text, basis)
    except ValueError:
        pass
    if prediction and _GROUPED.search(text):
        return UNRESOLVED
    return None


def hint(issue):
    """Build a Stop hint from fixed prose and validated numeric fields only."""
    if not isinstance(issue, dict) or issue.get("kind") != "packed_value":
        return ""
    actual = _number(issue.get("actual"))
    if actual is None or type(issue.get("actual")) is not str:
        return ""
    prefix = "修复预测" if issue.get("basis") == "prediction" else "打包计算"
    if issue.get("partial"):
        hi, lo = issue.get("hi"), issue.get("lo")
        if (type(hi) is type(lo) is int and 0 <= lo <= hi <= 255
                and actual.bit_length() <= hi - lo + 1):
            return f"{prefix}[{hi}:{lo}] 应为 {hex(actual)}，其余位待核。"
    else:
        width = issue.get("width")
        if type(width) is int and 1 <= width <= 256 and actual.bit_length() <= width:
            return f"{prefix}按给定位宽重算为 {width} 位 {hex(actual)}，下划线不补零。"
    return ""
