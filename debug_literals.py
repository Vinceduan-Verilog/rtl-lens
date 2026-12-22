"""Bounded source anchors for numeric observations in a symptom report."""

import os
import re
from collections import Counter
import debug_stimulus

from source_search import _path_stat, _check

MAX_FILES = 48
PREFIX = 192 * 1024
SCAN_BYTES = 2 * 1024**2
NUMBER = re.compile(
    r"(?<![a-zA-Z0-9_$])(?:0[xX]|(?:\d{1,4})?'[sS]?[hH])([a-fA-F0-9][a-fA-F0-9_]{0,31})(?![a-zA-Z0-9_$])"
)
# Match an entire literal, never the low bits of a different address.
LITERAL = re.compile(
    rb"(?<![a-zA-Z0-9_$])(?:0[xX]|(?:\d{1,4})?'[sS]?[hH])([a-fA-F0-9][a-fA-F0-9_]{0,31})(?![a-zA-Z0-9_$])"
)
DECIMAL = re.compile(r"(?<![a-zA-Z0-9_$'])\d{3,10}(?![a-zA-Z0-9_$'])")
BASENAME = re.compile(r"[a-z][a-z0-9]*")
COMMON = set(
    "module sv svh rtl tb uvm io top mode cfg test dut data bit byte bytes read write bus width status count".split()
)


def values(symptom):
    nums = []
    for hit in NUMBER.finditer(symptom):
        n = int(hit[1].replace("_", ""), 16)
        if n >= 256 and n not in nums:
            nums.append(n)
        if len(nums) == 6:
            break
    return nums


def _read(reader, row, n):
    path = reader.root / row["path"]
    before = _path_stat(path, reader.root)
    _check(before, row)
    with path.open("rb") as f:
        _check(os.fstat(f.fileno()), row, before)
        data = f.read(n)
        _check(os.fstat(f.fileno()), row, before)
    _check(_path_stat(path, reader.root), row, before)
    if len(data) < row["size"]:
        data = data[: data.rfind(b"\n") + 1]
    return data


def prefixes(reader, hints, file, topics, checkers, limit):
    """Prioritize reported names and likely benches within the bounded path sample."""
    tags = {h.lower() for h in hints if len(h) > 1} - COMMON
    active = checkers and checkers.active
    reported = {p["file"] for p in checkers.paths} if active else set()

    def priority(r):
        path = r["path"].lower()
        names = set(BASENAME.findall(path))
        bench = names & {"tb", "test", "tests", "sim", "uvm", "cases", "seq", "sequences",
                         "checker", "checkers", "model", "scoreboard", "monitor", "scoreboards"}
        return (r["path"].split("/")[-1] not in reported, bool(active) and not bench,
                -len(names & tags), bool(topics) and not bench, r["size"] > PREFIX, path)

    query = "SELECT path,mtime,size,lang FROM src"
    if file:
        rows = reader.db.execute(query + " WHERE path=?", (file,)).fetchall()
    elif not active:
        # Keep the existing numeric stimulus sample independent of script count.
        rows = reader.db.execute(query + " WHERE lang='sv' ORDER BY path LIMIT 4096").fetchall()
    else:
        rows = reader.db.execute(query + " ORDER BY path LIMIT 4096").fetchall()
        if len(rows) == 4096:
            # Long generated RTL ranges can hide an entire bench directory.
            # Seek by the unique path key only, with a bounded number of rows.
            rows.extend(reader.db.execute(query + " ORDER BY path DESC LIMIT 128"))
            for prefix in ("tb", "sim", "test", "verif", "uvm"):
                rows.extend(reader.db.execute(
                    query + " WHERE path>=? AND path<? ORDER BY path LIMIT 96",
                    (prefix, prefix + "\uffff"),
                ))
            rows = list({r["path"]: r for r in rows}.values())
    rows = [r for r in rows if r["lang"] == "sv"]
    return [(r, -priority(r)[2]) for r in sorted(rows, key=priority)[:limit]]


def anchors(reader, symptom, hints, file, coverage, topics=(), checkers=None):
    """Prefer exact numeric clues, then test stimuli near the selected literals."""
    nums = values(symptom)
    decimal = list(dict.fromkeys(DECIMAL.findall(symptom)))[:5]
    if not nums and not decimal and not topics and not (checkers and checkers.active):
        return []
    task_hits = []
    small = debug_stimulus.observations(symptom) if topics else set()
    dec = (
        re.compile(
            rb"(?<![a-zA-Z0-9_$'])("
            + b"|".join(s.encode() for s in decimal)
            + rb")(?![a-zA-Z0-9_$'])"
        )
        if decimal
        else None
    )
    hits = []
    spent = 0
    freq = Counter()
    files = 0
    for row, related in prefixes(reader, hints, file, topics, checkers, MAX_FILES):
        n = min(PREFIX, row["size"], SCAN_BYTES - spent)
        if n <= 0:
            if spent >= SCAN_BYTES:
                break
            continue
        spent += n
        try:
            raw = _read(reader, row, n)
        except (OSError, ValueError):
            coverage["skipped"] += 1
            coverage["needs_refresh"] = True
            continue
        files += 1
        if not nums and not decimal and b"task" not in raw:
            if not (checkers and checkers.active):
                continue
            if not checkers.possible(raw):
                checkers.collect(row["path"], raw, None, {})
                continue
        code = debug_stimulus.clean(raw)
        candidates = {}
        for pat in (LITERAL if nums else None, dec):
            if pat is None:
                continue
            for m in pat.finditer(code):
                if pat is LITERAL:
                    val = int(m[1].replace(b"_", b""), 16)
                    if val not in nums:
                        continue
                    tag = hex(val)
                else:
                    tag = m[1].decode()
                if len(candidates) >= 40:
                    break
                offset = raw.rfind(b"\n", 0, m.start()) + 1
                candidates.setdefault(offset, {}).setdefault(tag, m.start())
        if checkers:
            checkers.collect(row["path"], raw, code, candidates)
        task_hits.extend(debug_stimulus.tasks(code, row["path"], topics, small, candidates))
        for offset, tokens in candidates.items():
            pos = next(iter(tokens.values()))
            line = raw.count(b"\n", 0, offset) + 1
            end = raw.find(b"\n", pos)
            if end < 0:
                end = len(raw)
            sample = (
                raw[max(offset, pos - 98) : min(end, pos + 136)].decode("utf-8", "replace").strip()
            )
            if sample.startswith("//"):
                continue
            freq.update(tokens.keys())
            hits.append((row["path"], line, sample, tuple(tokens), related))
    coverage["bytes_read"] += spent
    coverage["literal_prefixes"] = files
    task_hits.sort(key=lambda pair: -pair[0])
    tasks = [item for _, item in task_hits[:2]]
    coverage["sampled_task_matches"] = len(task_hits)
    if not hits:
        return tasks

    def score(hit):
        path, _, text, tokens, related = hit
        weight = sum((30 if t.startswith("0x") else 10) / freq[t] ** 0.5 for t in tokens)
        if nums and hex(nums[0]) in tokens:
            weight += 14
        if re.search(r"\b(?:localparam|parameter|define|assign)\b", text):
            weight += 4
        return weight + min(related, 3) * 5

    out = []
    counts = Counter()
    for path, line, text, tokens, _ in sorted(hits, key=score, reverse=True):
        if counts[path] >= 2:
            continue
        counts[path] += 1
        out.append(
            dict(kind="literal", file=path, line=line, matched=list(tokens)[:6], detail=text[:220])
        )
        if len(out) == 6:
            break
    if not tasks:
        return out
    # Keep an exact numeric anchor even when a task name happens to match.
    if out and not tasks[0]["literals"] and not tasks[0]["nearby_small_values"]:
        return out[:1] + tasks + out[1:]
    return tasks[:1] + out[:2] + tasks[1:] + out[2:]
