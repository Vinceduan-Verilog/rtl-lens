"""Bounded, unsigned bit arithmetic on explicit draft claims, independent of HDL."""

import json
import operator
import re

import packed_recompute
from answer_numbers import _WORD
from draft_numbers import _AMBIGUOUS, _DECORATION
from sample_check import _number
from table_review import _cells

_LIMIT = (1 << 53) - 1
_INDEX = {"type": "integer", "minimum": 0, "maximum": 255}
_VALUE = {"type": ["integer", "string"], "minimum": 0, "maximum": _LIMIT, "maxLength": 258,
          "description": "Unsigned decimal, 0x or 0b. Use strings above 2^53-1, up to 256 bits."}
FIELDS_SCHEMA = {
    "type": "array", "minItems": 1, "maxItems": 8,
    "description": "Check value[hi:lo] vs expected, or recompute a whole value from parts "
                   "in MSB-first order. Maximum 256 bits. No log binding.",
    "items": {
        "type": "object", "additionalProperties": False,
        "required": ["value"],
        "anyOf": [{"required": ["hi", "lo", "expected"], "maxProperties": 4},
                  {"required": ["parts"], "maxProperties": 2}],
        "properties": {
            "value": _VALUE, "hi": _INDEX, "lo": _INDEX, "expected": _VALUE,
            "parts": {
                "type": "array", "minItems": 2, "maxItems": 16,
                "items": {
                    "type": "object", "additionalProperties": False,
                    "required": ["width", "value"],
                    "properties": {
                        "width": {"type": "integer", "minimum": 1, "maximum": 256},
                        "value": _VALUE,
                    },
                },
            },
        },
    },
}


def validate(fields):
    """Validate transport inputs. A claimed result wider than the slice is a disagreement."""
    if not isinstance(fields, list) or not 1 <= len(fields) <= 8:
        raise ValueError("Supply 1..8 register field checks.")
    for item in fields:
        if isinstance(item, dict) and "parts" in item:
            packed_recompute.structured(item)
            continue
        if (not isinstance(item, dict) or item.keys() != {"value", "hi", "lo", "expected"}
                or type(item["hi"]) is not int or type(item["lo"]) is not int
                or not 0 <= item["lo"] <= item["hi"] <= 255):
            raise ValueError("Supply value, expected and integer indices 0 <= lo <= hi <= 255.")
        for n in (item["value"], item["expected"]):
            if not (type(n) is int and 0 <= n <= _LIMIT
                    or type(n) is str and _number(n) is not None):
                raise ValueError("Use unsigned integers, with strings for values above 2^53-1.")


_FLAGS = re.ASCII | re.I
_PREC = {"|": 1, "^": 2, "&": 3, "<<": 4, ">>": 4, "+": 5, "-": 5, "*": 6}
_OPS = {"|": operator.or_, "^": operator.xor, "&": operator.and_, "<<": operator.lshift,
        ">>": operator.rshift, "+": operator.add, "-": operator.sub, "*": operator.mul}
_TOKEN = re.compile(
    _WORD + r"|<<|>>|[()+*&^|-]|\[ *[0-9]{1,3}(?: *: *[0-9]{1,3})? *\]", _FLAGS
)
_CANDIDATE = re.compile(r"<<|>>|[&^|\[]")
_NAME = r"[A-Za-z_][A-Za-z0-9_]{0,63}"
_PREFIX = re.compile(r"^(?:因此|故|所以|即|正确值应为|(?:thus|therefore)\b) *[:：]? *", _FLAGS)
_LABEL = re.compile(
    rf"^(?:{_NAME} *(?:=|:|：)|(?:寄存器值?|错误位图|位图|掩码|字段|读值|结果|计算(?:式|结果)?)"
    r" *(?:=|应为|为|是|:|：)?) *"
)
_SLICE_LABEL = re.compile(r" *(?:的 *)?(?:字段| bits?) *(?=\[)| *的 *(?=\[)", _FLAGS)
_BIND = re.compile(rf"(?:寄存器 *)?({_NAME}) *(?:=|为|是) *({_WORD})", _FLAGS)
_CLAIM = re.compile(rf"(.+?) *(==|=|等于|为|是|即) *({_WORD})", _FLAGS)
_DOUBT = re.compile(r"错的|有错|不确定|不能|并不|未确认|无法确认|不一定|存疑|不对|不可信")


def _extract(value, hi, lo):
    if not 0 <= lo <= hi <= 255:
        raise ValueError
    return (value >> lo) & ((1 << (hi - lo + 1)) - 1)


def _literal(token):
    n = _number(token.replace("_", ""))
    if n is None:
        raise ValueError
    return n


def _compute(text, equality):
    """Consume every token. Bound both shifts and intermediate values before reuse."""
    tokens = []
    pos = 0
    while pos < len(text):
        if text[pos] == " ":
            pos += 1
            continue
        m = _TOKEN.match(text, pos)
        if not m or len(tokens) == 64:
            raise ValueError
        tokens.append(m[0])
        pos = m.end()
    tokens.reverse()

    def parse(level, outer=False):
        if not tokens:
            raise ValueError
        tok = tokens.pop()
        if tok == "(":
            value = parse(1)
            if not tokens or tokens.pop() != ")":
                raise ValueError
        else:
            value = _literal(tok)
        if tokens and tokens[-1].startswith("["):
            bounds = tokens.pop()[1:-1].split(":")
            value = _extract(value, int(bounds[0]), int(bounds[-1]))
        while tokens and _PREC.get(tokens[-1], 0) >= level:
            op = tokens.pop()
            # C/HDL == can bind more tightly than an unparenthesized bitwise operation.
            if outer and equality == "==" and op in ("&", "|", "^"):
                raise ValueError
            rhs = parse(_PREC[op] + 1)
            if op in ("<<", ">>") and rhs > 255:
                raise ValueError
            value = _OPS[op](value, rhs)
            if value < 0 or value.bit_length() > 256:
                raise ValueError
        return value

    result = parse(1, outer=True)
    if tokens:
        raise ValueError
    return result


def _check(text, binding):
    text = text.translate(_DECORATION)
    if binding:
        name, value = binding.groups()
        text = value + text[len(name):]
    else:
        text = _PREFIX.sub("", text)
    text = _LABEL.sub("", text)
    text = _SLICE_LABEL.sub("", text)
    m = _CLAIM.fullmatch(text)
    if not m or not _CANDIDATE.search(m[1]):
        raise ValueError
    expr, sign, rhs = m.groups()
    kind = "register_field" if "[" in expr else "bitwise"
    return kind, _compute(expr, sign), _literal(rhs)


def _lines(draft):
    """Only closed, explicitly plain-text blocks are eligible for fenced arithmetic."""
    fence = None
    plain = False
    pending = []
    for n, raw in enumerate(draft.splitlines(), 1):
        line = raw.strip()
        if fence:
            if line.startswith(fence) and not line.strip(fence[0]):
                yield from pending
                pending = []
                fence = None
            elif plain:
                pending.append((n, line))
            continue
        marker = re.match(r"(`{3,}|~{3,})(.*)", line)
        if marker:
            fence = marker[1]
            plain = marker[2].strip().lower() in ("text", "plaintext", "txt")
        elif not raw.startswith(("    ", "\t")) and not line.startswith((">", "//", "/*")):
            yield n, line


def _claims(draft):
    for n, line in _lines(draft):
        if line.count("`") % 2 or not (_CANDIDATE.search(line) or "{" in line or line.count("_") >= 2):
            continue
        if line.startswith("|") and line.endswith("|"):
            if _AMBIGUOUS.search(line.replace("错误位图", "位图")) or _DOUBT.search(line):
                continue
            line = "；".join(cell.replace(r"\|", "|") for _, cell in _cells(line))
        if re.match(r"^-\s+[0-9(（]", line):
            continue
        line = re.sub(r"^[-*+]\s+", "", line)
        line = re.sub(r"\*\*([^*]+)\*\*", r" \1 ", line).replace("`", " ")
        for sentence in re.split(r"[。;；]|\.(?=\s|$)", line):
            body = sentence.replace("错误位图", "位图")
            if _DOUBT.search(body):
                continue
            if _AMBIGUOUS.search(body):
                # Preserve only an uncertainty marker for conditional repair prose.
                if ("若根因正确" in body and not _AMBIGUOUS.search(body.replace("若根因正确", ""))
                        and packed_recompute.statement(body) is packed_recompute.UNRESOLVED):
                    yield n, packed_recompute.UNRESOLVED, None
                continue
            if "{" in sentence or "[" in sentence or sentence.count("_") >= 2:
                packed = packed_recompute.statement(sentence)
                if packed is not None:
                    yield n, packed, None
                    if packed is not packed_recompute.UNRESOLVED:
                        continue
            parts = re.split(r"[，→]|,(?![0-9])", sentence)
            for i, part in enumerate(parts):
                text = " ".join(part.split())
                if _CANDIDATE.search(text) and re.search("[=＝是为即等]", text):
                    # Only the exact pair "REG=literal, REG[hi:lo]=..." carries a
                    # value. Avoid arbitrary choices across assignments or time arrows.
                    binding = None
                    if i == 1 and len(parts) == 2 and "→" not in sentence:
                        source = _BIND.fullmatch(" ".join(parts[0].split()))
                        if source and re.match(re.escape(source[1]) + r" *(?:的 *)?\[", text):
                            binding = source
                    yield n, text, binding


def review(draft="", fields=None):
    """Review only selected nonnegative math and literal register claims."""
    if type(draft) is not str or len(draft) > 4096 or (not draft.strip() and fields is None):
        raise ValueError("Provide fields or an answer draft of at most 4096 characters.")
    if fields is not None:
        validate(fields)
    checked = matched = unchecked = 0
    issues = []
    unresolved = []

    def compare(kind, actual, claimed, **where):
        nonlocal checked, matched
        checked += 1
        if actual == claimed:
            matched += 1
        elif len(issues) < 6 or all(item["kind"] != kind for item in issues):
            item = dict(kind=kind, actual=hex(actual), claimed=hex(claimed), **where)
            issues.insert(1 if len(issues) == 6 else len(issues), item)
            del issues[6:]

    for i, item in enumerate(fields or [], 1):
        if "parts" in item:
            pack = packed_recompute.structured(item)
            compare("packed_value", pack.actual, pack.claimed, field_index=i, **pack.metadata)
            continue
        actual = _extract(_number(item["value"]), item["hi"], item["lo"])
        compare("register_field", actual, _number(item["expected"]), field_index=i,
                hi=item["hi"], lo=item["lo"])
    for n, text, binding in _claims(draft):
        if text is packed_recompute.UNRESOLVED:
            unchecked += 1
            if n not in unresolved and len(unresolved) < 4:
                unresolved.append(n)
            continue
        if isinstance(text, packed_recompute.Check):
            compare("packed_value", text.actual, text.claimed, line=n, **text.metadata)
            continue
        try:
            kind, actual, claimed = _check(text, binding)
        except ValueError:
            unchecked += 1
            continue
        if binding:
            text = binding[0] + "，" + text
        quote = text if len(text) <= 100 else text[:47] + "..." + text[-47:]
        compare(kind, actual, claimed, line=n, quote=quote)
    status = "consistent_on_checked_claims" if checked else "inconclusive"
    result = dict(
        status="contradicted" if issues else status, checked=checked, matched=matched,
        unchecked=unchecked, issues=issues, omitted_issues=checked - matched - len(issues),
        scope="Unsigned math, shifts, masks, ^ as XOR, inclusive [hi:lo], explicit packed widths. "
              "field_index is 1-based. No RTL layout, register identity or log verification.",
    )
    if unresolved:
        result["packed_unresolved"] = unresolved
    while issues and len(json.dumps(result)) > 1800:
        issues.pop()
        result["omitted_issues"] += 1
    return result
