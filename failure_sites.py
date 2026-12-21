"""Bounded testbench stop candidates. Source location alone cannot prove execution."""

import re

from debug_log import parse

_CHECK = re.compile(
    rb"(?<![\w$\x60.\\])(\$(?:fatal|error|stop)|\x60uvm_(?:fatal|error))(?=\s*[(;])"
)
_TERMS = re.compile(r"[a-z][a-z0-9]+", re.ASCII)
_GUARD = re.compile(rb"\b(?:if|assert)\s*\(")
_GENERIC = {
    "test",
    "tests",
    "tb",
    "data",
    "expected",
    "value",
    "got",
    "error",
    "case",
    "cases",
    "svh",
    "fatal",
    "check",
    "assert",
}
# Distinguish the channel sampled by a checker from an end-of-test data comparison.
_CONCEPTS = (
    (r"写地址|写入地址|write (?:burst )?addr|\baw(?:addr|valid|ready)?\b", ("aw", "awaddr")),
    (r"读地址|read (?:burst )?addr|\bar(?:addr|valid|ready)?\b", ("ar", "araddr")),
    (r"字节使能|写掩码|byte enable|strobe|wstrb", ("wstrb", "strb", "strobe")),
    (r"寄存器|回读|register|readback|\bapb\b", ("reg", "register", "prdata")),
    (r"错误记录|故障详情|错误详情|fault detail|error record", ("record", "detail", "info")),
    (r"聚集|聚读|gather", ("gather",)),
    (r"队列|queue", ("queue",)),
    (r"超时|超時|timeout|timed out", ("timeout", "timed")),
    (r"比对|失配|mismatch|miscompare", ("mismatch", "compare")),
)
_RULES = [(re.compile(p, re.IGNORECASE | re.ASCII), words) for p, words in _CONCEPTS]


class Candidates:
    """Use already sampled bytes only. Never open a path found in a log."""

    def __init__(self, symptom, focus, terms=""):
        self.paths = parse(symptom)["locations"]
        self.words = set(_TERMS.findall((focus + " " + terms).lower())) - _GENERIC
        self.concepts = {w for p, ws in _RULES if p.search(focus) for w in ws}
        self.items = []
        self.examined = 0

    @property
    def active(self):
        return self.paths or self.concepts

    @staticmethod
    def possible(raw):
        return any(s in raw for s in (b"$fatal", b"$error", b"$stop", b"\x60uvm_"))

    def collect(self, path, raw, code, literals):
        if self.examined >= 512 or not self.possible(code):
            return
        tags = set(_TERMS.findall(path.lower())) - _GENERIC
        locations = {p["line"] for p in self.paths if path.split("/")[-1] == p["file"]}
        # Limit per-file work even in mechanically generated assertion arrays.
        newlines = 0
        prev = 0
        for i, call in enumerate(_CHECK.finditer(code)):
            if i >= 64 or self.examined >= 512:
                break
            self.examined += 1
            pos = call.start()
            newlines += code.count(b"\n", prev, pos)
            prev = pos
            line = newlines + 1
            # Reject direct and continued macro definitions.
            start = code.rfind(b"\n", 0, pos) + 1
            if b"\x60define" in code[start:pos] or code[max(0, start - 3) : start].endswith(
                (b"\\\n", b"\\\r\n")
            ):
                continue
            # Masked code preserves offsets. A string containing a semicolon cannot end a call.
            stop = code.find(b";", pos, pos + 640)
            if stop < 0 and call[1].startswith(b"$"):
                continue
            end = stop if stop >= 0 else code.find(b"\n", pos)
            msg = raw[pos : min(end if end >= 0 else len(raw), pos + 180)]
            excerpt = " ".join(msg.decode("utf8", "replace").split())[:144]
            before = code[max(0, pos - 640) : pos].rsplit(b";", 1)[-1]
            cond = list(_GUARD.finditer(before))
            guard = before[cond[-1].start() :] if cond else b""
            words = set(_TERMS.findall(excerpt.lower()))
            words.update(_TERMS.findall(guard.decode("ascii", "ignore").lower()))
            common = words & self.words
            topics = words & self.concepts
            score = 3 * min(len(common), 5) + 8 * len(topics)
            score += min(4, len(tags & (self.words | self.concepts))) * 2
            if "awaddr" in topics or "araddr" in topics:
                score += 8
            if literals:
                score += 3
            if line in locations:
                score += 100
            if not score or not (common or topics or line in locations or literals):
                continue
            item = {"file": path, "line": line, "call": call[1].decode("ascii"), "text": excerpt}
            if guard:
                item["condition_line"] = line - guard.count(b"\n")
            if line in locations:
                item["reported_basename_line"] = True
            self.items.append((score, item))

    def result(self):
        if not self.items:
            return None
        ranked = sorted(self.items, key=lambda x: (-x[0], x[1]["file"], x[1]["line"]))
        return {
            "status": "static_candidates",
            "sites": [row for _, row in ranked[:3]],
            "verify": (
                "Use snippet around each guard. Check the first enabled comparison at the "
                "accepted transfer before later data checks. Source order is not execution "
                "order. Without a matching runtime report keep the stopping site inferred."
            ),
        }
