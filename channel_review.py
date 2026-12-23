"""Bind an explicit monitor channel to gates in one physical record."""

import re

from sample_check import _number

CHANNEL_PATTERN = r"[A-Za-z][A-Za-z0-9_]{0,63}"
_NAMED = re.compile(rf"({CHANNEL_PATTERN})_(valid|ready|pop|empty|fire|paired)")
_COMPACT = re.compile(r"(aw|ar|b|r|w)(valid|ready|pop|empty|fire)")
_BARE = {"valid", "ready", "pop", "empty", "fire"}
_SUFFIXES = ("valid", "ready", "pop", "empty", "fire", "paired")


def normalize(channel):
    if isinstance(channel, str) and re.fullmatch(CHANNEL_PATTERN, channel):
        return channel.lower()


def groups(fields):
    """Never pair aliases across styles, prefixes, or records.

    None represents an ambiguous or unknown bit, including alias collisions.
    The reserved selector 'default' refers only to unprefixed controls.
    """
    result = {}
    pair_styles = {}
    for key, value in fields.items():
        name = key.lower()
        if name in _BARE:
            channel, gate, style = "default", name, "bare"
        else:
            if not name.endswith(_SUFFIXES):
                continue
            match = _NAMED.fullmatch(name) or _COMPACT.fullmatch(name)
            if not match or match[1] == "default":
                continue
            channel, gate = match.groups()
            style = match.re
        bits = result.setdefault(channel, {})
        pair = (channel, gate in ("pop", "empty"))
        if gate in bits or (
            gate not in ("fire", "paired") and pair_styles.setdefault(pair, style) != style
        ):
            bits[gate] = None
        else:
            bits[gate] = _number(value)
    return result


def suggestions(channels):
    """Keep hints small even when a row has dozens of long prefixes."""
    names = []
    for name in sorted(channels, key=lambda k: (len(k), k)):
        if len(names) == 8 or sum(map(len, names)) + len(name) > 128:
            break
        names.append(name)
    return names
