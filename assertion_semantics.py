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
_KEY = r"[A-Za-z_][A-Za-z0-9_]{0,63}(?:\[(?:0|[1-9][0-9]{0,8})\]){0,2}"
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
        "exact SV vector literals such as 8'shff. Use bus[2] or buf[1][2] for an "
        "array element on the edge where it is read. Supply indices separately."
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
_CONTEXTUAL = set(_ARITH) | {"neg", "?:"}
_MIXED = (
    "An unsigned operand can zero-extend a narrower signed operand. "
    "Sign-extend to the full width before mixing, then test a negative value."
)
_WIDTH = (
    "A value may wrap or truncate. Check the sized literal, cast and arithmetic width."
)
_CAST_ORDER = (
    "The unsigned operand was widened before $signed. Check its original sign bit "
    "and cast to signed before widening if negative offsets are legal."
)
_UNSIGNED_ORDER = "A mixed-sign comparison orders negative operands as unsigned values."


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
    widths, ranks, shapes, frames = {}, {}, {}, []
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
                root, depth = k.split("[", 1)[0], k.count("[")
                if ranks.setdefault(root, depth) != depth:
                    raise ValueError  # No mixture of rows, elements and arrays.
                if depth and word.width and shapes.setdefault(root, word[:2]) != word[:2]:
                    raise ValueError
        frames.append(frame)
    return frames


def validate(healthy):
    """Reject invalid examples at the schema boundary, including unknown bits."""
    try:
        _frames(healthy)
    except ValueError:
        raise ValueError(
            "Supply healthy pre and optional next/past maps with 1..32 fields each. "
            "Use consistent, known values up to 256 bits, e.g. 8'shff. "
            "For arrays use element keys such as buf[1][2], not nested lists."
        ) from None


def _join(a, b):
    """Natural common type for a binary arithmetic operation or comparison."""
    width = max(a.width, b.width) if a.width and b.width else None
    signed = False if False in (a.signed, b.signed) else a.signed and b.signed
    return _Word(width, signed, minimum=max(a.lower_bound, b.lower_bound))


def _context_sign(operands, shape, op, notes):
    """Check after sizing, before conversion. A natural-width sum may look negative
    even when the wider comparison preserved a positive carry.
    """
    if shape.signed is not False:
        return
    for operand in operands:
        if not operand.signed:
            continue
        if operand.width and operand.bits is not None and operand.number(True) >= 0:
            continue
        if not operand.width or shape.lower_bound > operand.width:
            notes.add(_MIXED)
        elif op in ("<", "<=", ">", ">=") and operand.bits is not None:
            notes.add(_UNSIGNED_ORDER)


def _bool(bits):
    return _Word(1, False, int(bits) if bits is not None else None)


class _Replay:
    def __init__(self, frames):
        self.frames = frames
        self.notes = set()
        self._cache = {}

    def select(self, node, at):
        name, indices, part = assertion_syntax.selection(node)
        key = name
        for depth, expr in enumerate(indices, 1):
            idx = self.word(expr, at)
            value = idx.number(idx.signed)
            if value is None:
                return _Word()
            if not 0 <= value <= 999999999:
                raise ValueError
            # An explicit key is a whole element. Only an observed parent
            # vector may supply a final bit, never another edge or sibling.
            element = f"{key}[{value}]"
            if (key in self.frames[at] and depth == len(indices) and not part
                    and element not in self.frames[at]):
                part = (value, value)
                break
            key = element
        data = self.frames[at].get(key, _Word())
        if part:
            high, low = part
            width = _checked(high - low + 1)
        else:
            return data
        if not 0 <= low <= high < (data.width or 256):
            raise ValueError
        if "[" in key and data.width is None and high >= data.lower_bound:
            return _Word(width, False)  # An unsized element cannot establish this bit exists.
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

    def choice(self, node, at, context):
        """The selector is self-determined. Both arms contribute to the result type."""
        test = self.word(node[1], at).bits
        arms = [self.word(expr, at) for expr in node[2:]]
        shape = context or _join(*arms)
        if (test is None or shape.width is None or shape.signed is None
                or any(w.width is None or w.signed is None or w.bits is None for w in arms)):
            return shape._replace(bits=None)
        expr = node[2] if test else node[3]
        value = self.word(expr, at, shape if expr[0] in _CONTEXTUAL else None)
        _context_sign((value,), shape, "?:", self.notes)
        number = value.number(shape.signed)
        return shape._replace(bits=None if number is None else number % (1 << shape.width))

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
        if op == "?:":
            return self.choice(node, at, context)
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
            _context_sign((a,), shape, op, self.notes)
            n = a.number(shape.signed)
            value = (-n) % (1 << shape.width) if shape.width and n is not None else None
            return shape._replace(bits=value)
        b = self.word(node[2], at)
        if op in ("&&", "||"):
            if a.bits is None or b.bits is None:
                return _bool(None)
            return _bool(bool(a.bits and b.bits) if op == "&&" else bool(a.bits or b.bits))
        if op in ("+", "-") and False in (a.signed, b.signed):
            # The same cast can represent a valid widening wire assignment.
            # Warn only for a potential offset in mixed arithmetic.
            for arg, value in ((node[1], a), (node[2], b)):
                if (arg[0] == "$signed" and arg[1][0] == "cast"
                        and arg[1][2][0] not in _CONTEXTUAL):
                    source = self.word(arg[1][2], at)
                    if (source.signed is False and source.width and source.width < value.width
                            and source.bits is not None and source.bits >> (source.width - 1)):
                        self.notes.add(_CAST_ORDER)
        shape = context or _join(a, b)
        # Context propagates through arithmetic but stops at concatenations,
        # comparisons, system functions and explicit casts.
        if node[1][0] in _CONTEXTUAL:
            a = self.word(node[1], at, shape)
        if node[2][0] in _CONTEXTUAL:
            b = self.word(node[2], at, shape)
        _context_sign((a, b), shape, op, self.notes)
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


def _selector(node, at, phases):
    """Keep operations and widths, recording the sample edge of each input."""
    if node[0] == "$past":
        return _selector(node[1], at - 1, phases)
    if node[0] == "name":
        phases.append(at)
        return node
    return tuple(_selector(part, at, phases) if isinstance(part, tuple) else part
                 for part in node)


def _index_reads(replay, trigger, op, check):
    """A choice can itself act as a selector between elements of the same array."""
    choices = {}

    def pick(node, at):
        flag = replay.word(node[1], at).bits
        if flag is None:
            return None
        arm = node[2] if flag else node[3]
        if arm[0] in ("bit", "slice"):
            name, indices, part = assertion_syntax.selection(arm)
            if indices:
                key = (node, name, len(indices), part)
                choices.setdefault(key, {})[at] = indices
        return arm

    for at, name, indices, _ in assertion_syntax.accesses(None, trigger, op, check, select=pick):
        if indices:
            yield at, name, indices, None
    for (node, name, _, _), reads in choices.items():
        if len(reads) > 1:
            for at, indices in reads.items():
                yield at, name, indices, node


def _index_check(replay, trigger, op, check):
    """Check repeated selectors, independently of whether their data compare equal."""
    groups = {}
    result = None
    for at, name, indices, choice in _index_reads(replay, trigger, op, check):
        expressions, phases, values = [], [], []
        for expr in indices:
            word = replay.word(expr, at)
            values.append(word.number(word.signed))
            # $past(buf[i]) reads old data with the old selector. buf[$past(i)]
            # reads new data with the same old selector. Neither advances i.
            expressions.append(_selector(expr, at, phases))
        if choice:
            # Compare the actual subscripts, including literal indices. Do
            # not retype them as two branches of a common arithmetic value.
            expressions, phases = [choice], [at]
        if not phases:
            continue
        group = groups.setdefault((name, tuple(expressions)), {})
        key = _PHASES[at] + "." + name + "".join(f"[{i if i is not None else '?'}]" for i in values)
        times = tuple(phases)
        for (prior, then), (old, previous) in group.items():
            if then == times:
                continue
            if any(a != b for a, b in zip(old, values) if a is not None and b is not None):
                status = "changed"
            elif None in old or None in values:
                status = "unverified"
            else:
                status = "same"
            if not result or result["status"] == "same" or status == "changed":
                # With $past only on a selector, both reads can use today's
                # data. Keep the data-edge labels and order by selector age.
                a, b = (previous, key) if (prior, then) < (at, times) else (key, previous)
                result = {"status": status, "prior": a, "current": b}
            if status == "changed":
                return result
        group[at, times] = values, key
    return result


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
        if result not in ("disabled", "vacuous"):
            index = _index_check(replay, trigger, op, check)
            if index:
                out["index_check"] = index
                if index["status"] != "same":
                    replay.notes.add(
                        "Dynamic selectors can compare different elements even when values match. "
                        "For a same-slot check retain each original index, e.g. with $past."
                    )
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
