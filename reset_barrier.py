"""Recognize reset/flush boundaries in sampled logs without inventing ledger events."""

import re
from decimal import Decimal

from sample_check import _number

# Limit matching to complete signal names. "first", "burst", "reset_count"
# and similar data fields must not inhibit transfers.
_RESET = re.compile(
    r"(?:(?!n_)[a-z]\w*?_)?(?P<neg>n_?)?(?:[a-z]?(?:rst|reset)|por)"
    r"(?:_a?sync)?(?P<low>_?[nb])?(?:_a?sync)?(?:_?i)?",
    re.IGNORECASE | re.ASCII,
)
_FLUSH = re.compile(r"(?:\w+_)?flush(?:_?i)?", re.IGNORECASE | re.ASCII)
_SCOPE = re.compile(r"[A-Za-z0-9_.:/\[\]-]{1,128}")
_UNKNOWN = re.compile(
    r"[xz_-]+|0x[0-9a-f_]*[xz][0-9a-fxz_]*|0b[01_]*[xz][01xz_]*|unknown|none|null",
    re.IGNORECASE,
)
_HINT = re.compile("rst|reset|por|flush", re.IGNORECASE)
_TIME = re.compile(r"[0-9]{1,32}(?:\.[0-9]{1,18})?")


def affects(scope, target):
    """An unnamed or ambiguous reset cannot rule out any domain."""
    for name in (scope, target):
        if not isinstance(name, str) or not _SCOPE.fullmatch(name) or _UNKNOWN.fullmatch(name):
            return True
    parent, child = sorted((scope, target), key=len)
    return child == parent or (child.startswith(parent) and child[len(parent)] in "./[:")


def marker(event):
    return isinstance(event, str) and (_RESET.fullmatch(event) or _FLUSH.fullmatch(event))


def plausible(text):
    """Keep the common ledger path free of extra tokenization."""
    low = text.lower()
    return "rst" in low or "reset" in low or "por" in low or "flush" in low


def inhibited(event, fields, *, mapped=None):
    if (event != mapped and marker(event)) or (
        fields.get("event") != mapped and marker(fields.get("event"))
    ):
        return "Reset or flush may inhibit acceptance."
    for name, value in fields.items():
        if not _HINT.search(name):
            continue
        reset = _RESET.fullmatch(name)
        if reset and _number(value) != int(bool(reset["neg"] or reset["low"])):
            return "Active or unknown reset."
        if _FLUSH.fullmatch(name) and _number(value) != 0:
            return "Active or unknown flush."


def text_barrier(text, *, mapped=None):
    """Find barriers in a plain log, including duplicate or unlabelled fields."""
    if plausible(text):
        for word in text.split():
            name, sep, value = word.partition("=")
            if (not sep and name != mapped and marker(name)) or (
                sep and inhibited("", {name: value}, mapped=mapped)
            ):
                return True
    return False


def mapped_label(label, rules):
    """An explicitly mapped marker obeys its enable. Other reset pins still count."""
    if any(rule[0] in ("reset", "flush") for rule in rules.get(label, ())):
        return label


def provisional_ticks(rows):
    """A truncated timestamp could still name the last sampled edge."""
    previous = None
    for row in rows:
        stamp = row.get("time")
        tick = Decimal(stamp) if isinstance(stamp, str) and _TIME.fullmatch(stamp) else None
        if tick is not None:
            previous = tick
        if row.get("unterminated") and previous is not None:
            yield previous
        elif (row.get("clipped") or row.get("truncated")) and tick is not None:
            yield tick
