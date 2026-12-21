"""Check explicit arithmetic in a draft. Never execute text or infer signal identity."""

import json
import re

from numeric_evidence import _positions
from sample_check import _number

# Match whole statements. Extracting the nearest number to a bit reference
# could silently cross a negation, mask operation, guard or second signal.
_END = re.compile(r"[。；;]|\.(?=\s|$)")
_WORD = r"(?:0x[0-9a-f](?:_?[0-9a-f])*|0b[01](?:_?[01])*|[0-9](?:_?[0-9])*)"
_BIT = r"bit ?(?P<bit>[0-9]{1,3})"
_STATE = (
    r"(?:(?:=|为|是|is ) ?(?P<level>[01])|"
    r"(?:已|已被|is )?(?:置位|置一|置 ?1|set|high|(?P<low>清零|置零|置 ?0|clear|cleared|low)))"
)
_FLAGS = re.I | re.ASCII
_BIT_CLAIMS = [
    re.compile(pattern, _FLAGS)
    for pattern in (
        rf"(?P<word>{_WORD}) ?(?:中|的|,)? ?(?:has )?{_BIT} ?{_STATE}",
        rf"(?P<word>{_WORD}) ?\( ?{_BIT} ?{_STATE} ?\)",
        rf"{_BIT} (?:of|in) (?P<word>{_WORD}) ?{_STATE}",
        rf"(?P<word>{_WORD}) ?(?:中|,)? ?(?:置(?:位)?了?|即|sets |is ) ?{_BIT}",
    )
]
_EQUALS = r" ?(?:=|等于|即|是|换算为| equals | is ) ?"
_BASE = re.compile(rf"({_WORD}){_EQUALS}(?:(十进制|decimal) ?)?({_WORD})", _FLAGS)
_DECIMAL = re.compile(rf"({_WORD}) ?\( ?(十进制|decimal) ?({_WORD}) ?\)", _FLAGS)
_RADIX = {"0x": hex, "0b": bin}
_POWERS = {"fs": -15, "ps": -12, "ns": -9, "us": -6, "µs": -6, "μs": -6, "ms": -3, "s": 0}
_TIME = r"([0-9]{1,32}(?:\.[0-9]{1,18})?) ?(" + "|".join(_POWERS) + r")"
_CONVERSION = re.compile(_TIME + _EQUALS + _TIME)
_LABEL = re.compile(
    r"^(?:(?:[a-z_][a-z_0-9]{0,63}_)?(?:bitmap|mask|value|busy|data)(?=[ :=为是])"
    r"|位图|掩码|数值|读值|实际值|值|数据) ?(?:=|:|为|是)? ?",
    _FLAGS,
)
_PUNCTUATION = str.maketrans("（），：", "(),:")


def _describe(value):
    bits = _positions(value)
    data = {"hex": hex(value), "decimal": str(value), "set_bits": bits}
    if len(bits) > 8:
        data.update(set_bits=bits[:4] + bits[-4:], omitted_bits=len(bits) - 8)
    return data


def _convert(value, places):
    """Move the decimal point exactly, including beyond float/Decimal precision."""
    whole, _, fraction = value.partition(".")
    digits = whole + fraction
    point = len(whole) + places
    if point < 0:
        digits = "0" * -point + digits
        point = 0
    digits = digits.ljust(point, "0")
    integer = digits[:point].lstrip("0") or "0"
    fraction = digits[point:].rstrip("0")
    return integer + ("." + fraction if fraction else "")


def _evaluate(quote):
    """None means unsupported, {} means matched, otherwise return a contradiction."""
    text = re.sub(r"`([^`]+)`", r" \1 ", quote)
    text = " ".join(text.translate(_PUNCTUATION).split())
    text = _LABEL.sub("", text)
    for pattern in _BIT_CLAIMS:
        match = pattern.fullmatch(text)
        if match:
            value = _number(match["word"].replace("_", ""))
            bit = int(match["bit"])
            if value is None or bit > 255:
                return None
            fields = match.groupdict()
            claimed = 0 if fields.get("low") or fields.get("level") == "0" else 1
            actual = (value >> bit) & 1
            if actual == claimed:
                return {}
            return dict(kind="bit", bit=bit, claimed=claimed, actual=actual, **_describe(value))
    match = _BASE.fullmatch(text) or _DECIMAL.fullmatch(text)
    if match:
        if not match[2] and any(re.fullmatch(r"[01]{4}(?:_[01]{4})+", v) for v in match.group(1, 3)):
            return None
        left, right = (token.replace("_", "").lower() for token in match.group(1, 3))
        a, b = _number(left), _number(right)
        convert = _RADIX.get(right[:2], str)
        if match[2] and convert is not str:
            return None
        if a is None or b is None or _RADIX.get(left[:2], str) is convert:
            return None
        if a == b:
            return {}
        return dict(kind="base", correct=convert(a), **_describe(a))
    match = _CONVERSION.fullmatch(text)
    if match:
        left, unit, right, target = match.groups()
        if _POWERS[unit] == _POWERS[target]:
            return None
        correct = _convert(left, _POWERS[unit] - _POWERS[target])
        if correct == _convert(right, 0):
            return {}
        return {"kind": "time", "correct": correct + " " + target}


def check(text):
    """Review one bounded draft. Locations are 1-based Unicode line and column."""
    if type(text) is not str or not 1 <= len(text) <= 4096 or not text.strip():
        raise ValueError("Expected a non-empty answer draft of at most 4096 characters")
    checked = unchecked = 0
    issues = []
    for number, line in enumerate(text.splitlines(), 1):
        start = 0
        for part in _END.split(line):
            quote = part.strip()
            column = start + len(part) - len(part.lstrip()) + 1
            start += len(part) + 1
            if not re.search("[0-9]", quote):
                continue
            issue = _evaluate(quote)
            if issue is None:
                unchecked += 1
                continue
            checked += 1
            if issue:
                if len(quote) > 120:
                    quote = quote[:58] + "..." + quote[-58:]
                issues.append(dict(line=number, column=column, quote=quote, **issue))
    status = "consistent_on_checked_claims" if checked else "inconclusive"
    report = {
        "status": "contradicted" if issues else status,
        "checked": checked,
        "unchecked": unchecked,
        "issues": [],
        "omitted_issues": len(issues),
        "scope": (
            "Only standalone unsigned conversions, bit states (LSB=0, up to 256 bits) "
            "and explicit time conversions. unchecked counts other numeric statements. "
            "No RTL, capture, signal identity or causal verification."
        ),
    }
    for issue in issues:
        report["issues"].append(issue)
        if len(json.dumps(report).encode("utf8")) > 2048:
            report["issues"].pop()
            break
        report["omitted_issues"] -= 1
    return report
