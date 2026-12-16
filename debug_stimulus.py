"""Find likely reproducing tasks inside the existing file-prefix budget."""

import re
from debug_clues import fields

_TASK = re.compile(
    rb"(?<![A-Za-z0-9_$])(?:task\s+(?:(?:automatic|static)\s+)?"
    rb"([A-Za-z_][A-Za-z0-9_$]{0,127})\s*(?=[(;])|endtask\b)"
)
# Preserve byte offsets and newlines. Strings (including formatted checker
# messages) must not invent a task, address, or list of test values.
_NO_CODE = re.compile(rb'//[^\n]*|/\*.*?(?:\*/|\Z)|"(?:[^"\\]|\\.)*(?:"|\Z)', re.S)
_SMALL = re.compile(rb"(?<![a-zA-Z0-9_'$])([1-9][0-9]?)(?![a-zA-Z0-9_'$])")
_OBSERVED = re.compile(r"(?<![a-zA-Z0-9_'$])([1-9][0-9]?)(?![a-zA-Z0-9_'$])")
_CHECK = re.compile(rb"(?<![\w$])(?:assert\b|\$(?:fatal|error)\s*\(|\x60uvm_(?:fatal|error)\s*\()")


def clean(raw):
    return _NO_CODE.sub(lambda m: re.sub(rb"[^\n]+", lambda s: b" " * len(s[0]), m[0]), raw)


def observations(symptom):
    # A small index in isolation is nearly useless, even in a testbench.
    values = list(dict.fromkeys(t.encode("ascii") for t in _OBSERVED.findall(symptom) if t != "1"))[
        :12
    ]
    return set(values) if len(values) >= 3 else set()


def _cluster(raw, observed, start, end):
    if not observed:
        return []
    window = []
    best = []
    for m in _SMALL.finditer(raw, start, end):
        if m[1] not in observed:
            continue
        window = [(pos, v) for pos, v in window if m.start() - pos <= 300 and v != m[1]]
        window.append((m.start(), m[1]))
        if len(window) > len(best):
            best = window
    return [v.decode("ascii") for _, v in best[:6]] if len(best) >= 3 else []


def tasks(raw, path, topics, observed, literal_sites):
    if not topics or b"task" not in raw:
        return []
    result = []
    # Bound task-local work on generated testbenches. Check only the visible
    # portion of each task. An open task at EOF is still a candidate.
    locations = []
    for m in _TASK.finditer(raw):
        locations.append(m)
        if len(locations) == 256:
            break
    for i, m in enumerate(locations):
        if not m[1]:
            continue
        start = m.start()
        name = m[1].decode("ascii")
        stop = locations[i + 1].start() if i + 1 < len(locations) else len(raw)
        if i + 1 == len(locations) and len(locations) == 256:
            break
        keywords = sorted(fields(name).intersection(topics))
        literals = {
            tag
            for terms in literal_sites.values()
            for tag, pos in terms.items()
            if start <= pos < stop
        }
        if not keywords and not literals:
            continue
        nearby = _cluster(raw, observed, start, stop)
        if not keywords and not nearby and len(literals) < 2:
            continue
        score = 10 * len(keywords) + 8 * min(len(literals), 3) + 5 * len(nearby)
        info = {
            "kind": "test_task",
            "file": path,
            "line": raw.count(b"\n", 0, start) + 1,
            "name": name,
            "terms": keywords[:4],
            "literals": sorted(literals)[:4],
            "nearby_small_values": nearby,
            "basis": "Sampled task declaration and local text. Confirm that the test ran.",
        }
        checks = [c.start() for c in _CHECK.finditer(raw, start, stop)]
        if checks:
            samples = sorted({checks[0], checks[len(checks) // 2], checks[-1]})
            info["checker_lines"] = list(
                dict.fromkeys(raw.count(b"\n", 0, pos) + 1 for pos in samples)
            )
        result.append((score, info))
    result.sort(key=lambda pair: -pair[0])
    return result[:2]
