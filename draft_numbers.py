"""Review explicit mathematical claims and evaluation times in proposed prose."""

import json
import re

from answer_numbers import _convert, _POWERS, _WORD
from sample_check import _COMPARE, _number
from table_review import _cells

_FLAGS = re.ASCII | re.I
_MATH = re.compile(_WORD + r"|[()+*-]", _FLAGS)
_SIGN = re.compile(r"==|!=|>=|<=|[=<>≥≤≠]")
_NORMAL = {"=": "==", "≥": ">=", "≤": "<=", "≠": "!="}
_PREFIX = re.compile(
    r"^(?:和值?|合计|计算结果|结果|故|因此|正确值应为|即|sum|result|thus|therefore) *[：:]? *",
    _FLAGS,
)
_DECORATION = str.maketrans({"（": "(", "）": ")", "−": "-", "×": "*", "＝": "="})
_AMBIGUOUS = re.compile(
    r"[?？≈]|不是|并非|不成立|不应|不在|未[在能]|[未不]满足|不对|误写|有误|写错|反例|错误|"
    r"若|如果|假(如|设|定)|可能|大约|约为|或许|例如|是否|示例|推测|不正确|错例|"
    r"为假|尚未|当且仅当|回绕|取模|截断|补码|溢出|有符号|无符号|"
    r"\b(?:signed|unsigned|overflow|wrap\w*|mod\w*|truncat\w*|[0-9]+[- ]bits?)\b|"
    r"\b(?:if|not|unless|never|false|wrong|incorrect|maybe|assum\w*|approx\w*|"
    r"could|might|example)\b",
    _FLAGS,
)
_UNIT = "|".join(_POWERS)
_NUM = r"(?:[0-9]{1,3}(?:,[0-9]{3}){1,10}|[0-9]{1,40})(?:\.[0-9]{1,18})?"
_STAMP = re.compile(rf"(?:({_NUM}) *({_UNIT})|({_UNIT}) *= *({_NUM}))")
_SUBJECT = r"(?:该|本|此)?(?:断言|后件|SVA)?"
_TIME_LABEL = re.compile(
    rf"(?:{_SUBJECT} *(?:求值|检查沿|检查时刻)|(?:该|本|此)?断言(?:失败|报错))"
    r"(?:沿|时间|时刻)? *(?:在|于|为|是|[=:：@])? *"
    r"|(?:the )?(?:(?:assertion )?evaluation(?: time| edge)?|"
    r"(?:assertion|consequent) (?:evaluates|fails|check time|failure time)) *(?:at|is|[=:@])? *",
    _FLAGS,
)
_TIME_PROSE = re.compile(
    rf"(?:故障时|故障场景下|{_SUBJECT}) *(?:应|会|将)? *(?:在|于|@)? *"
    r"T *(?:时|处)? *(?:断言|后件)? *(?:求值|检查|报错|失败)"
    r"|(?:the )?assertion at T (?:fails|is evaluated)", _FLAGS
)


def _integer(text):
    """Parse a small integer expression with conventional multiplication precedence."""
    tokens = []
    offset = 0
    while offset < len(text):
        if text[offset] == " ":
            offset += 1
            continue
        match = _MATH.match(text, offset)
        if not match or len(tokens) >= 32:
            raise ValueError
        tokens.append(match[0])
        offset = match.end()
    tokens.reverse()

    def pop():
        if not tokens:
            raise ValueError
        return tokens.pop()

    def atom():
        token = pop()
        negative = token == "-"
        if negative:
            token = pop()
        if token == "(":
            value = total()
            if pop() != ")":
                raise ValueError
        else:
            if re.fullmatch(r"[01]{4}(?:_[01]{4})+", token):
                # Unprefixed grouped bits may also be decimal. Require a radix.
                raise ValueError
            value = _number(token.replace("_", ""))
            if value is None:
                raise ValueError
        return -value if negative else value

    def product():
        value = atom()
        while tokens and tokens[-1] == "*":
            pop()
            value *= atom()
        return value

    def total():
        value = product()
        while tokens and tokens[-1] in ("+", "-"):
            sign = pop()
            term = product()
            value += term if sign == "+" else -term
        return value

    value = total()
    if tokens or value.bit_length() > 256:
        raise ValueError
    return value


def _math(text):
    """A comparison must consume the whole clause, including both operands."""
    text = _PREFIX.sub("", text.translate(_DECORATION))
    # "count = 3 + 1 = 4" labels a computation. "count = 3 < 1" may
    # instead assign the result of a Boolean test; do not evaluate that.
    if text.count("=") == 2 and not re.search("[!<>≥≤≠]", text):
        text = re.sub(r"^[A-Za-z_]\w* *=(?!=) *", "", text, flags=re.ASCII)
    text = re.sub(r" *(?:成立|触发[\u4e00-\u9fff]{1,10}|holds)$", "", text)
    relation = _SIGN.search(text)
    if not relation:
        return None
    try:
        left = _integer(text[:relation.start()])
        right = _integer(text[relation.end():])
    except ValueError:
        return None
    op = _NORMAL.get(relation[0], relation[0])
    # A signed value and its two's-complement spelling may describe the
    # very same bits. Their width cannot be established from prose alone.
    low, high = sorted((left, right))
    delta = high - low
    if (low < 0 <= high and high >= -low and delta & (delta - 1) == 0
            and re.search(r"0[xb]", text, _FLAGS)):
        return None
    if _COMPARE[op](left, right):
        return {}
    return dict(kind="arithmetic", left=str(left), operator=op, right=str(right))


def _time(text, timing):
    """Match only a time carrying its own physical unit and an evaluation label."""
    if not isinstance(timing, dict):
        return None
    match = _STAMP.search(text)
    if not match:
        return None
    before, after = text[:match.start()], text[match.end():]
    if before.startswith(("下一沿", "下一拍")):
        if timing.get("offset_cycles") != 1:
            return None
        before = before[3:].lstrip()
        if before.startswith("的"):
            before = before[1:].lstrip()
        if (before, after[:1]) in (("（", "）"), ("(", ")")):
            before, after = "", after[1:]
    if not (_TIME_LABEL.fullmatch(before) and not after):
        if not _TIME_PROSE.fullmatch(before + "T" + after):
            return None
        if not re.search("断言|求值|后件|assertion", text, _FLAGS):
            return None
    unit = timing.get("unit")
    target = str(timing.get("evaluation_time", ""))
    if (timing.get("status") not in ("conditional", "contradicted")
            or not isinstance(unit, str) or unit not in _POWERS
            or not re.fullmatch(r"[0-9]{1,64}(?:\.[0-9]{1,32})?", target)):
        return None
    source = match[2] or match[3]
    claimed = (match[1] or match[4]).replace(",", "")
    if _convert(claimed, _POWERS[source] - _POWERS[unit]) == _convert(target, 0):
        return {}
    return dict(kind="evaluation_time", expected=target + " " + unit)


_READ_CONTEXT = re.compile(
    r"轮询|寄存器|读回|读出|读取|读值|总线读|地址|\b(?:apb|mmio|csr|readback|reads?|polling)\b",
    re.I | re.ASCII,
)
_ADDRESS_PAIR = re.compile(r"0x[0-9a-f_]{1,64}\s*=\s*(?:0x[0-9a-f_]{1,64}|[0-9_]{1,64})", re.I)


def _claims(draft):
    fence = None
    for line_no, raw in enumerate(draft.splitlines(), 1):
        line = raw.strip()
        marker = re.match(r"(`{3,}|~{3,})", line)
        if marker:
            if not fence:
                fence = marker[0]
            elif line.startswith(fence) and not line.strip(fence[0]):
                fence = None
            continue
        if fence or line.startswith((">", "//", "/*")) or line.count("`") % 2:
            continue
        if raw.startswith(("    ", "\t")):
            continue
        if re.match(r"^-\s+[0-9]", line):
            continue  # A leading minus and a Markdown bullet are indistinguishable.
        line = re.sub(r"^[-*+]\s+", "", line)
        # Keep adjacent inline spans separate. Never erase arbitrary punctuation
        # from an operand or turn an exponent into multiplication.
        if line.startswith("|") and line.endswith("|"):
            line = "，".join(text for _, text in _cells(line))
        heading = re.match(r"\*\*([^*0-9]{1,32})\*\*\s*[:：]", line)
        if (heading and not _AMBIGUOUS.search(heading[1])
                and not _READ_CONTEXT.search(heading[1])
                and not _TIME_LABEL.fullmatch(heading[1])):
            line = line[heading.end():]
        line = re.sub(r"\*\*([^*]+)\*\*", r" \1 ", line).replace("`", " ")
        for sentence in re.split(r"[。;；]|\.(?=\s|$)", line):
            if _AMBIGUOUS.search(sentence):
                continue
            # Keep the context of a readback list across comma-separated columns.
            readback = _READ_CONTEXT.search(sentence)
            for part in re.split(r"[，→]|,(?![0-9])", sentence):
                text = " ".join(part.split())
                if not re.search("[0-9]", text) or len(text) > 768:
                    continue
                if readback and _ADDRESS_PAIR.fullmatch(text):
                    continue
                yield line_no, text


def review(draft, timing=None):
    """Check mathematical statements, never HDL semantics or signal identity."""
    if type(draft) is not str or not 1 <= len(draft) <= 4096 or not draft.strip():
        raise ValueError("Expected a non-empty answer draft of at most 4096 characters")
    checked = unchecked = matched = 0
    issues = []
    for line, text in _claims(draft):
        issue = _math(text)
        if issue is None:
            issue = _time(text, timing)
        if issue is None:
            unchecked += 1
            continue
        checked += 1
        if not issue:
            matched += 1
        elif len(issues) < 6 or not any(item["kind"] == issue["kind"] for item in issues):
            quote = text if len(text) <= 100 else text[:47] + "..." + text[-47:]
            # Preserve the first disagreement of each kind even in a dense draft.
            new = dict(line=line, quote=quote, **issue)
            index = 1 if issues and all(x["kind"] != issue["kind"] for x in issues) else len(issues)
            issues.insert(index, new)
            del issues[6:]
    status = "consistent_on_checked_claims" if checked else "inconclusive"
    result = dict(
        status="contradicted" if issues else status, checked=checked, matched=matched,
        unchecked=unchecked, issues=issues, omitted_issues=checked - matched - len(issues),
        scope="Selected integer + - * comparisons and explicit times vs conditional evaluation. "
              "No HDL width, signal, or actual failure check.",
    )
    while issues and len(json.dumps(result)) > 1800:
        issues.pop()
        result["omitted_issues"] += 1
    return result
