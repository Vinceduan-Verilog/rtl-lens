"""Restricted, three-valued checks on a single sampled log record at a time."""

import json
import operator
import re

_NAME = r"[a-zA-Z_][a-zA-Z_0-9]*"
_NUMBER = r"(?:0[xX][0-9a-fA-F]+|0[bB][01]+|[0-9]+)"
_TOKEN = re.compile(rf"\s*({_NUMBER}|{_NAME}|&&|\|\||!=|==|>=|<=|[!<>()\[\]])")
# Unparenthesized chains are ambiguous to readers of different HDLs.
_LEVEL = {"||": 1, "&&": 2, "==": 3, "!=": 3, "<": 3, ">": 3, "<=": 3, ">=": 3}
_COMPARE = {
    "==": operator.eq,
    "!=": operator.ne,
    "<": operator.lt,
    ">": operator.gt,
    "<=": operator.le,
    ">=": operator.ge,
}


def _number(value):
    # IDs and single-bit enables dominate sampled transaction logs.
    if type(value) is str and len(value) <= 16 and value.isascii() and value.isdecimal():
        return int(value)
    if type(value) in (int, bool):
        return int(value) if 0 <= value < (1 << 256) else None
    if type(value) != str or len(value) > 258 or not re.fullmatch(_NUMBER, value):
        return None
    result = int(value, 0 if value[:2].lower() in ("0x", "0b") else 10)
    return result if result.bit_length() <= 256 else None


class _Expression:
    """Parse a small expression grammar without compiling or running user code."""

    def __init__(self, text):
        text = text.strip()
        self.tokens = []
        pos = 0
        while pos < len(text):
            m = _TOKEN.match(text, pos)
            if not m or len(self.tokens) >= 80:
                raise ValueError("Unsupported expression syntax or more than 80 tokens")
            self.tokens.append(m[1])
            pos = m.end()
        self.pos = 0
        self.tree = self.parse()
        if self.pos != len(self.tokens):
            raise ValueError("Unexpected tokens in sample expression")

    def peek(self):
        return self.tokens[self.pos] if self.pos < len(self.tokens) else ""

    def take(self, token):
        if self.peek() == token:
            self.pos += 1
            return True
        return False

    def parse(self, level=1, depth=0):
        if depth > 16:
            raise ValueError("Sample expression nesting exceeds 16")
        token = self.peek()
        self.pos += 1
        if token == "!":
            node = ("!", self.parse(5, depth + 1))
        elif token == "(":
            node = self.parse(1, depth + 1)
            if not self.take(")"):
                raise ValueError("Missing closing parenthesis")
        elif re.fullmatch(_NAME, token):
            node = ("field", token)
            if self.take("["):
                node = ("bit", node, self.parse(1, depth + 1))
                if not self.take("]"):
                    raise ValueError("Missing closing bracket")
        elif _number(token) is not None:
            node = ("constant", _number(token))
        else:
            raise ValueError("Expected a field, unsigned constant, ! or parenthesis")
        comparison = False
        while _LEVEL.get(self.peek(), 0) >= level:
            op = self.peek()
            if op in _COMPARE:
                if comparison:
                    raise ValueError("Split chained comparisons with &&")
                comparison = True
            else:
                comparison = False
            self.pos += 1
            node = (op, node, self.parse(_LEVEL[op] + 1, depth + 1))
        return node


def _compute(node, fields):
    op = node[0]
    if op == "field":
        return _number(fields.get(node[1]))
    if op == "constant":
        return node[1]
    a = _compute(node[1], fields)
    if op == "!":
        return None if a is None else int(not a)
    if op == "&&" and a == 0:
        return 0
    if op == "||" and a:
        return 1
    b = _compute(node[2], fields)
    if op == "&&":
        return 0 if b == 0 else (None if a is None or b is None else 1)
    if op == "||":
        return 1 if b else (None if a is None or b is None else 0)
    if a is None or b is None:
        return None
    if op == "bit":
        return (a >> b) & 1 if b < 256 else None
    return int(_COMPARE[op](a, b))


def _unique(pairs):
    fields = {}
    for key, value in pairs:
        fields[key] = None if key in fields else value
    return fields


def _fields(text, event, fmt):
    if fmt == "jsonl":
        pairs = json.loads(text, object_pairs_hook=_unique)
        if not isinstance(pairs, dict) or not isinstance(pairs.get("event"), str):
            raise ValueError("Missing or ambiguous event label")
        return pairs if pairs["event"] == event else None
    words = text.split()
    pairs = _unique(w.split("=", 1) for w in words if "=" in w)
    if "event" in pairs:
        if pairs["event"] is None:
            raise ValueError("Ambiguous event label")
        return pairs if pairs["event"] == event else None
    return pairs if event in words else None


def check(capture, event, predicate, when="1", start="", end="", limit=3, anchor=None):
    fmt = capture.summary()["format"]
    if fmt not in ("log", "jsonl"):
        raise ValueError("Select a sampled event log. VCD changes are not clock samples.")
    if not re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9.:-]{0,79}", event):
        raise ValueError("Use a single literal event label, up to 80 characters.")
    guard = _Expression(when)
    test = _Expression(predicate)
    bad = []
    unknown = []
    counts = {"events": 0, "skipped": 0, "unknown": 0, "passed": 0, "failed": 0, "invalid_rows": 0}
    cost = 0
    provisional = False

    def visit(row):
        nonlocal cost, provisional
        cost += 1
        if cost > 1500000:
            return False
        try:
            fields = _fields(row["text"], event, fmt)
        except (ValueError, RecursionError):
            counts["invalid_rows"] += 1
            return
        if fields is None:
            return
        cost += len(guard.tokens) + len(test.tokens)
        counts["events"] += 1
        if row.get("unterminated"):
            # A truncated guard can look exactly like a legitimate inactive guard.
            provisional = True
            active = None
        else:
            active = _compute(guard.tree, fields)
        if active == 0:
            counts["skipped"] += 1
            return
        result = None if active is None else _compute(test.tree, fields)
        if result is None:
            counts["unknown"] += 1
            examples = unknown
        elif result == 0:
            counts["failed"] += 1
            examples = bad
        else:
            counts["passed"] += 1
            return
        if len(examples) < limit:
            examples.append(
                dict(
                    line=row["line"],
                    time=row["time"],
                    byte=row["byte"],
                    text=row["text"][:320],
                    clipped=len(row["text"]) > 320,
                )
            )

    raw = capture.query(
        terms=event if fmt == "log" else "",
        start=start,
        end=end,
        limit=1,
        visit=visit,
        anchor=anchor,
    )
    if raw["status"] == "stale":
        return dict(status="stale", partial=True, counterexamples=[], warnings=raw["warnings"])
    partial = bool(raw["partial"] or counts["invalid_rows"] or provisional)
    if counts["failed"]:
        status = "violated"
    elif partial or counts["unknown"]:
        status = "inconclusive"
    elif not counts["passed"]:
        status = "vacuous"
    else:
        status = "holds_on_samples"
    out = dict(
        status=status,
        partial=partial,
        event=event,
        when=when,
        predicate=predicate,
        counts=counts,
        counterexamples=bad,
        unknown_examples=unknown,
        warnings=raw["warnings"],
        time_unit=raw.get("time_unit", ""),
        scope="Only logged rows in this window. Unsigned 256-bit zero-extended fields. "
        "Missing, ambiguous or X/Z values are unknown. Check sampling and completeness separately.",
    )
    if "confidence" in raw:
        out["confidence"] = raw["confidence"]
    return out
