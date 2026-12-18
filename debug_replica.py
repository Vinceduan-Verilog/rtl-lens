"""Use a single explicit replica number as a search hint, never an array index."""

import re

_KINDS = {
    "page": ("page", "pg"),
    "页码": ("page", "pg"),
    "lane": ("lane",),
    "channel": ("channel", "chan", "ch"),
    "通道": ("ch", "channel", "lane", "chan"),
    "bank": ("bank",),
    "port": ("port",),
    "端口": ("port",),
    "queue": ("queue", "q"),
    "队列": ("queue", "q"),
    "slot": ("slot",),
    "槽位": ("slot",),
}
_HINT = re.compile(
    r"(?<![a-z0-9_])(lane|channel|bank|port|slot|queue|通道|端口|槽位|队列|page|页码)"
    r"\s*(?:#|号|编号|id\s*[:=]?)?\s*(\d{1,6})(?![a-z0-9_]|\.\d|['’])",
    re.I | re.ASCII,
)
_GROUP = re.compile(
    r"\s*(?:[/,、~&，至到和与–—-]|(?:and|or|to|through|thru)\b)\s*#?\s*\d", re.I
)
_CAMEL = re.compile(r"([a-z0-9])([A-Z])")


_CASE = re.compile(r"([a-zA-Z_][a-zA-Z0-9_$]*)\s*:\s*(?:(\d{0,4})'[dD]0*)?([0-9]{1,9})")


def parse(text):
    hints = {}
    for m in _HINT.finditer(text):
        stems = _KINDS[m[1].lower()]
        values = hints.setdefault(stems, set())
        values.add(int(m[2]))
        if _GROUP.match(text, m.end()):
            values.add(None)
    choices = {k: next(iter(v)) for k, v in hints.items() if len(v) == 1}
    return Replica(choices) if choices else None


class Replica:
    def __init__(self, choices):
        stems = [s for s in choices if s[0] != "page"]
        self.terms = []
        self.pattern = None
        self.selectors = {s: n for aliases, n in choices.items() for s in aliases}
        # An ambiguous multi-axis request cannot safely select one name.
        if len(stems) == 1:
            number = choices[stems[0]]
            self.terms = [f"{s}{sep}{number}" for s in stems[0] for sep in ("", "_")]
            self.pattern = re.compile(
                r"(?:^|_)(?:" + "|".join(stems[0]) + r")_?0*" + str(number) + r"(?![0-9])"
            )

    def case(self, controls):
        """Only plain decimal equality on a named case selector."""
        for kind, text in controls:
            if kind != "case":
                continue
            m = _CASE.fullmatch(text)
            if not m:
                continue
            value = int(m[3])
            if m[2] and (not int(m[2]) or value.bit_length() > int(m[2])):
                continue
            parts = _CAMEL.sub(r"\1_\2", m[1]).lower().split("_")
            if any(self.selectors.get(p) == value for p in parts):
                return True
        return False

    def matches(self, name):
        if self.pattern is None:
            return False
        text = name if name.islower() else _CAMEL.sub(r"\1_\2", name).lower()
        return bool(self.pattern.search(text))
