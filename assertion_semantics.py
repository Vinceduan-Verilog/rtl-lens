"""Bounded two-state review of one simple implication and a caller's legal sample.

No declaration inference or event scheduling. Sampled vectors use descending,
zero-based packed indices. Unsized observations are unsigned magnitudes, with
no assumed vector width. A failure is conditional on the supplied legal trace.
"""

import operator
import re
from typing import NamedTuple, Optional

import assertion_syntax

_LIMIT = (1 << 53) - 1
_KEY = r"[A-Za-z_][A-Za-z0-9_]{0,63}(?:\[(?:0|[1-9][0-9]{0,8})\])?"
_PHASES = ("past", "pre", "next")
_FRAME = {
    "type": "object", "minProperties": 1, "maxProperties": 32,
    "propertyNames": {"pattern": "^" + _KEY + "$"},
    "additionalProperties": {
        "type": ["integer", "string"], "minimum": 0, "maximum": _LIMIT,
        "minLength": 1, "maxLength": 258,
    },
}
HEALTHY_SCHEMA = {
    "type": "object",
    "description": (
        "One caller-certified legal example. Use {pre:{...},next:{...},past:{...}} "
        "on consecutive sampling edges, no intervening reset. For arithmetic give "
        "exact SV vector literals such as 8'shff. Use bus[2] for an array element."
    ),
    "anyOf": [
        _FRAME,
        {"type": "object", "required": ["pre"], "additionalProperties": False,
         "properties": {k: _FRAME for k in _PHASES}},
    ],
}
_BASED = re.compile(r"([0-9]*)'([sS]?)([bBoOdDhH])([0-9a-fA-F][0-9a-fA-F_]*)")
_CMP = {
    "==": operator.eq, "!=": operator.ne, "===": operator.eq, "!==": operator.ne,
    "<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge,
}
_ARITH = {"+": operator.add, "-": operator.sub, "^": operator.xor}
_CONTEXTUAL = set(_ARITH) | {"neg"}
_MIXED = (
    "An unsigned operand can zero-extend a narrower signed operand. "
    "Sign-extend to the full width before mixing, then test a negative value."
)
_WIDTH = (
    "A value may wrap or truncate. Check the sized literal, cast and arithmetic width."
)


class _Word(NamedTuple):
    width: Optional[int] = None
    signed: Optional[bool] = None
    bits: Optional[int] = None
    minimum: int = 1

    @property
    def lower_bound(self):
        return self.width or self.minimum

    def number(self, signed):
        """Use signed extension only in an all-signed context."""
        if self.bits is None:
            return None
        if signed and self.signed:
            if not self.width:
                return None
            if self.bits >> (self.width - 1):
                return self.bits - (1 << self.width)
        return self.bits


def _checked(width):
    if not 1 <= width <= 256:
        raise ValueError
    return width


def _literal(text, notes):
    if text == "'0":
        return _Word(1, False, 0)
    m = _BASED.fullmatch(text)
    if m:
        width, signed, base, digits = m.groups()
        radix = {"h": 16, "d": 10, "b": 2, "o": 8}[base.lower()]
        value = int(digits.replace("_", ""), radix)
        n = _checked(int(width)) if width else 32
        if value.bit_length() > n:
            if notes is None or not width:
                raise ValueError
            notes.add(_WIDTH)
        return _Word(n, bool(signed), value % (1 << n))
    value = int(text.replace("_", ""), 10)
    if not 0 <= value < (1 << 31):
        raise ValueError
    return _Word(32, True, value)


def _observation(value):
    if type(value) is int and 0 <= value <= _LIMIT:
        return _Word(None, False, value, max(1, value.bit_length()))
    if type(value) is not str or not 1 <= len(value) <= 258:
        raise ValueError
    if _BASED.fullmatch(value):
        return _literal(value, None)
    if not re.fullmatch(r"(?:0[xX][a-fA-F0-9]+|0[bB][01]+|[0-9]+)", value):
        raise ValueError
    bits = int(value, 10 if value.isdigit() else 0)
    if bits.bit_length() > 256:
        raise ValueError
    return _Word(None, False, bits, max(1, bits.bit_length()))


def _frames(healthy):
    if not isinstance(healthy, dict):
        raise ValueError
    if not isinstance(healthy.get("pre"), dict):
        healthy = {"pre": healthy}
    if healthy.keys() - set(_PHASES):
        raise ValueError
    widths, frames = {}, []
    for phase in _PHASES:
        frame = {}
        if phase in healthy:
            source = healthy[phase]
            if not isinstance(source, dict) or not 1 <= len(source) <= 32:
                raise ValueError
            for k, v in source.items():
                if type(k) is not str or not re.fullmatch(_KEY, k):
                    raise ValueError
                word = frame[k] = _observation(v)
                if widths.setdefault(k, word[:2]) != word[:2]:
                    raise ValueError
        frames.append(frame)
    if any("[" in key and key.split("[")[0] in widths for key in widths):
        raise ValueError
    return frames


def validate(healthy):
    """Reject invalid examples at the schema boundary, including unknown bits."""
    try:
        _frames(healthy)
    except ValueError:
        raise ValueError(
            "Supply healthy pre and optional next/past maps with 1..32 fields each. "
            "Use consistent, known values up to 256 bits, e.g. 8'shff."
        ) from None


def _join(a, b, notes):
    """Natural common type for a binary arithmetic operation or comparison."""
    width = max(a.width, b.width) if a.width and b.width else None
    signed = False if False in (a.signed, b.signed) else a.signed and b.signed
    for x, y in ((a, b), (b, a)):
        if (x.signed and y.signed is False and (not x.width or y.lower_bound > x.width)
                and (not x.width or x.bits is None or x.number(True) < 0)):
            notes.add(_MIXED)
    return _Word(width, signed, minimum=max(a.lower_bound, b.lower_bound))


def _bool(bits):
    return _Word(1, False, int(bits) if bits is not None else None)


class _Replay:
    def __init__(self, frames):
        self.frames = frames
        self.notes = set()
        self._cache = {}

    def select(self, node, at):
        op, source = node[:2]
        if source[0] == "bit" and source[1][0] == "name":
            # In a double select, require an explicit outer array observation.
            i = self.word(source[2], at)
            key = f"{source[1][1]}[{i.number(i.signed)}]"
            data = self.frames[at].get(key, _Word())
        elif source[0] == "name":
            data = self.word(source, at)
        else:
            raise ValueError
        if op == "slice":
            high, low = node[2:]
            width = _checked(high - low + 1)
        else:
            i = self.word(node[2], at)
            low = high = i.number(i.signed)
            if low is None:
                return _Word(1, False)
            if source[0] == "name":
                key = f"{source[1]}[{low}]"
                if key in self.frames[at]:
                    return self.frames[at][key]
            width = 1
        if not 0 <= low <= high < (data.width or 256):
            raise ValueError
        bits = None if data.bits is None else (data.bits >> low) % (1 << width)
        return _Word(width, False, bits)

    def concat(self, node, at):
        total, bits, known_size = 0, 0, True
        for part in node[1:]:
            n = 1
            if part[0] == "repeat":
                n, part = _checked(part[1]), part[2]
            if part[0] == "literal" and not re.match(r"^[0-9]+'", part[1]):
                raise ValueError  # Unsized constants have no legal concat width.
            w = self.word(part, at)
            total = _checked(total + n * w.lower_bound)
            known_size = known_size and w.width is not None
            if w.bits is None or not known_size:
                bits = None
            if bits is not None:
                for _ in range(n):
                    bits = (bits << w.width) | w.bits
        return _Word(total if known_size else None, False, bits, total)

    def word(self, node, at, context=None):
        # Bound repeated sizing passes, including long arithmetic chains.
        key = (node, at, context)
        if key not in self._cache:
            if len(self._cache) >= 1024:
                raise ValueError
            self._cache[key] = self._compute(node, at, context)
        return self._cache[key]

    def _compute(self, node, at, context):
        op = node[0]
        if op == "name":
            return self.frames[at].get(node[1], _Word())
        if op == "literal":
            return _literal(node[1], self.notes)
        if op in ("bit", "slice"):
            return self.select(node, at)
        if op == "concat":
            return self.concat(node, at)
        if op == "cast":
            width = _checked(node[1])
            x = self.word(node[2], at)
            # A widening size cast can preserve an arithmetic carry.
            if node[2][0] in _CONTEXTUAL and x.width and width > x.width:
                x = self.word(node[2], at, _Word(width, x.signed))
            value = x.number(x.signed)
            if x.width and x.width > width:
                self.notes.add(_WIDTH)
            return _Word(width, x.signed, value % (1 << width) if value is not None else None)
        if op in ("$past", "$stable"):
            if at == 0:
                raise ValueError
            prev = self.word(node[1], at - 1)
            if op == "$past":
                return prev
            curr = self.word(node[1], at)
            if prev.bits is None or curr.bits is None:
                return _bool(None)
            return _bool(prev.bits == curr.bits)
        a = self.word(node[1], at)
        if op in ("$signed", "$unsigned"):
            return a._replace(signed=op == "$signed")
        if op == "not":
            return _bool(None if a.bits is None else not a.bits)
        if op == "neg":
            shape = context or a
            # Size nested arithmetic before negation to preserve carries.
            if context is not None and node[1][0] in _CONTEXTUAL:
                a = self.word(node[1], at, shape)
            n = a.number(shape.signed)
            value = (-n) % (1 << shape.width) if shape.width and n is not None else None
            return shape._replace(bits=value)
        b = self.word(node[2], at)
        if op in ("&&", "||"):
            if a.bits is None or b.bits is None:
                return _bool(None)
            return _bool(bool(a.bits and b.bits) if op == "&&" else bool(a.bits or b.bits))
        common = _join(a, b, self.notes)
        shape = context or common
        # Context propagates through arithmetic but stops at concatenations,
        # comparisons, system functions and explicit casts.
        if node[1][0] in _CONTEXTUAL:
            a = self.word(node[1], at, shape)
        if node[2][0] in _CONTEXTUAL:
            b = self.word(node[2], at, shape)
        x, y = a.number(shape.signed), b.number(shape.signed)
        if op in _CMP:
            return _bool(None if None in (x, y) else _CMP[op](x, y))
        if None in (x, y, shape.signed):
            return shape
        value = _ARITH[op](x, y)
        if shape.width:
            return shape._replace(bits=value % (1 << shape.width))
        # Unsized observations do not establish a wrap point. A nonnegative
        # unsigned result fitting even the smallest possible width is exact.
        if not shape.signed and value >= 0 and value.bit_length() <= shape.lower_bound:
            return shape._replace(bits=value)
        return shape


def _conjuncts(node):
    yield node
    if node[0] == "&&":
        yield from _conjuncts(node[1])
        yield from _conjuncts(node[2])


def _same_edge(notes, trigger, check):
    if check in _conjuncts(trigger):
        notes.add("The trigger already requires the check. Verify the actual state update.")
    elif check[0] == "bit" and any(
        part[0] == "bit" and part[2] == check[2] and part[1] != check[1]
        for part in _conjuncts(trigger)
    ):
        notes.add(
            "This compares two masks at one index. "
            "Try a legal trigger with the second bit clear and check the update with |=>."
        )


def _attempt(replay, disable, trigger, op, check):
    target = 1 if op == "|->" else 2
    gate = replay.word(trigger, 1).bits
    result = replay.word(check, target).bits
    if disable:
        begin = replay.word(disable, 1).bits
        end = replay.word(disable, target).bits
        if begin or end:
            return "disabled"
        if begin is None or end is None:
            return "unknown"
    if gate == 0:
        return "vacuous"
    if gate is None or result is None:
        return "unknown"
    return "satisfied" if result else "violated"


def review(property_text, healthy=None):
    """Flag static risks and optionally replay one caller-certified healthy trace."""
    out = dict(status="unknown", warnings=[],
               healthy="not_supplied" if healthy is None else "unknown",
               scope="One two-state attempt. Assumes legal inputs and no reset between edges.")
    try:
        disable, trigger, op, check = assertion_syntax.parse(property_text)
        replay = _Replay(_frames(healthy) if healthy is not None else [{}, {}, {}])
        result = _attempt(replay, disable, trigger, op, check)
        if op == "|->":
            _same_edge(replay.notes, trigger, check)
        out["warnings"] = sorted(replay.notes)
        if replay.notes:
            out["status"] = "risk"
        if healthy is not None:
            out["healthy"] = result
            if result == "violated":
                out["status"] = "counterexample"
            elif result == "satisfied" and not replay.notes:
                out["status"] = "consistent_on_sample"
            elif result == "unknown":
                out["reason"] = "Supply both edges, all fields and sized vectors for arithmetic."
    except ValueError:
        out["reason"] = "Unsupported property or example. Use one simple two-state implication."
    return out
