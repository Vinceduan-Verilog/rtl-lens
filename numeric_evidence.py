"""Explain differences between known unsigned observations without inferring RTL widths."""

import re

from sample_check import _number

# Shared by raw sample comparison and optional report checks.
FIELD_NAME = r"[A-Za-z_][A-Za-z_0-9]{0,63}"
UNSIGNED_WORD = r"(?:0x[0-9a-f](?:_?[0-9a-f])*|0b[01](?:_?[01])*|[0-9](?:_?[0-9])*)"


def unsigned_text(text):
    if isinstance(text, str) and len(text) <= 513 and re.fullmatch(UNSIGNED_WORD, text, re.I | re.ASCII):
        return _number(text.replace("_", ""))
    return None


def _positions(mask):
    """Give low and high examples on dense vectors, never truncate the XOR."""
    bits = []
    while mask:
        low = mask & -mask
        bits.append(low.bit_length() - 1)
        mask ^= low
    return bits


def numeric_diff(expected, observed):
    """Return exact, JSON-portable evidence only for unequal known values."""
    a, b = _number(expected), _number(observed)
    if a is None or b is None or a == b:
        return None
    result = {
        "expected": {"decimal": str(a), "hex": hex(a)},
        "observed": {"decimal": str(b), "hex": hex(b)},
        "xor_hex": hex(a ^ b),
    }
    for name, mask in (("expected", a & ~b), ("observed", b & ~a)):
        positions = _positions(mask)
        if len(positions) > 8:
            result[name + "_omitted_bits"] = len(positions) - 8
            positions = positions[:4] + positions[-4:]
        result[name + "_only_bits"] = positions
    return result
