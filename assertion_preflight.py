"""Advisory checks on self-contained SV candidates. Never infer a sampling edge."""

from assertion_candidates import _sections
from lex_sv import IDENT, tokenize


# Leave procedural clocks and indirection to the compiler. An unrelated
# clocked assertion, on the other hand, cannot clock an adjacent assertion.
_INDIRECT = frozenset("""
    always always_ff always_comb always_latch initial final clocking
    endproperty endsequence import task function checker
""".split())
_PAIRS = {")": "(", "]": "[", "}": "{"}


def _delimiters(tokens):
    """Reject fragments and preprocessing. Leave begin/end to the local check."""
    stack, pairs = [], {}
    for i, word in enumerate(tokens):
        if word.startswith("`") or word in ('"', "…") or (
                word == "." and tokens[i:i + 3] == ["."] * 3):
            return None
        if word in ("(", "[", "{"):
            stack.append(i)
        elif word in _PAIRS:
            if not stack or tokens[stack[-1]] != _PAIRS[word]:
                return None
            pairs[stack.pop()] = i
    return None if stack else pairs


def _action_statement(words, pairs):
    """Require a whole check with an explicit failure action, not a pasted expression."""
    start = 2 if IDENT.fullmatch(words[0]) and words[1] == ":" else 0
    if words[start:start + 3] != ["assert", "property", "("] or words[-1] != ";":
        return False
    i = pairs[start + 2] + 1
    return (i + 2 < len(words) and words[i] == "else"
            and words[i + 1] in ("$fatal", "$error", "$warning", "$info")
            and (i + 2 == len(words) - 1 or pairs.get(i + 2) == len(words) - 2))


def _inspect(raw, first, fenced):
    words, lines = tokenize(raw)
    if "assert" not in words or len(words) < 7 or len(words) > 4096:
        return []
    pairs = _delimiters(words)
    if pairs is None:
        return []
    module = words[0] == "module"
    statement = fenced and _action_statement(words, pairs)
    if module:
        if (words.count("module") != 1 or words.count("endmodule") != 1
                or not IDENT.fullmatch(words[1]) or ";" not in words[:words.index("assert")]
                or (words[-1] != "endmodule" and words[-3:] != ["endmodule", ":", words[1]])):
            return []
    elif not statement and (words[0] != "generate" or words[-1] != "endgenerate" or "module" in words):
        return []
    check_clock = (module or statement) and _INDIRECT.isdisjoint(words)
    issues, blocks = [], []
    region = None
    last_assert = -1
    for i, word in enumerate(words):
        if word == "generate":
            if region is not None or blocks:
                return []
            region = i
        elif word == "begin":
            blocks.append(i)
        elif word == "end":
            if not blocks:
                return []
            blocks.pop()
        elif word == "endgenerate":
            if region is None:
                return []
            if blocks and blocks[0] < last_assert:
                issues.append(dict(kind="generate_end", line=first + lines[i] - 1,
                                   generate_line=first + lines[region] - 1, unmatched=len(blocks)))
            blocks.clear()
            region = None
        elif word == "assert" and words[i + 1:i + 3] == ["property", "("]:
            end = pairs[i + 2]
            if end + 1 >= len(words) or words[end + 1] not in (";", "else"):
                continue
            last_assert = i
            if not check_clock or end - i > 256:
                continue
            body = words[i + 3:end]
            # lex_sv splits |-> as | -> and |=> as |= >. A named property
            # reference alone may already supply its own clock.
            if "@" not in body and "::" not in body and any(
                    pair in (("|", "->"), ("|=", ">")) for pair in zip(body, body[1:])):
                issues.append(dict(kind="clock_unverified", line=first + lines[i] - 1))
    return [] if region is not None or blocks else issues


def review(draft):
    if (not draft or len(draft) > 32768 or "assert" not in draft or "property" not in draft
            or not any(marker in draft for marker in ("endmodule", "endgenerate", "else"))):
        return {}
    examples = {}
    total = 0
    plain = draft.strip()
    for first, raw, reason, fenced in _sections(draft):
        if reason or "assert" not in raw or (not fenced and raw.strip() != plain):
            continue
        for item in _inspect(raw, first, fenced):
            total += 1
            examples.setdefault(item["kind"], item)
    if not total:
        return {}
    # Every assertion was checked. Collapsing identical advice is independent
    # of truncating conflict checks during a revision comparison.
    return dict(status="review_required", conflicts=0, risks=total, issues=list(examples.values()),
                repeated=total - len(examples))


def hint(report):
    tips = []
    for item in report.get("issues", ())[:2]:
        line = item.get("line")
        if type(line) is not int or not 1 <= line <= 32768:
            continue
        if item.get("kind") == "clock_unverified":
            tips.append(f"答卷 L{line} 的并发断言未见采样事件。核实默认时钟，或按真实采样沿补写 @(...)。")
        elif item.get("kind") == "generate_end":
            tips.append(f"答卷 L{line} 的 endgenerate 前有 begin 未配对。逐层核对 end 并编译候选。")
    return "".join(tips)
