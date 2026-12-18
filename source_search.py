"""Bounded literal search on one indexed source or a page of HDL files."""

import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import stat


BLOCK = 256 * 1024
BUDGET = 32 * 1024**2
WIDTH = 180
ITEM_BYTES = 9000


class IndexedDirectory(ValueError):
    """The index confirms a path prefix, but no exact file by this name."""

    def __init__(self, prefix):
        super().__init__(
            "Path is not in the source index. For a directory omit file and use contains "
            "to filter indexed HDL paths. Include the trailing slash. This matches anywhere "
            "in the path. Check project_files for exact paths."
        )
        self.prefix = prefix


def _check(st, row, original=None):
    if (
        not stat.S_ISREG(st.st_mode)
        or (st.st_size, st.st_mtime_ns) != (row["size"], row["mtime"])
        or (original is not None and not os.path.samestat(original, st))
    ):
        raise ValueError("File changed since indexing. Refresh the index.")


def _path_stat(path, root):
    try:
        # The index stores canonical, root-relative names, never link aliases.
        resolved = path.resolve(strict=True)
        resolved.relative_to(root)
        if resolved != path:
            raise ValueError("Source path changed")
        return resolved.stat()
    except (OSError, RuntimeError, ValueError) as exc:
        raise ValueError("File missing, redirected or outside root") from exc


def _excerpt(data, hit, end, needle, text, line):
    """Decode bounded context only, even for a multi-megabyte physical line."""
    start = data.rfind(b"\n", 0, hit) + 1
    if line == 1 and data.startswith(b"\xef\xbb\xbf") and hit >= 3:
        start = 3
    if end and data[end - 1] == 13:
        end -= 1
    tail = hit + len(needle)
    left = data[max(start, hit - 4 * WIDTH) : hit].decode("utf-8", "replace")
    right = data[tail : min(end, tail + 4 * WIDTH)].decode("utf-8", "replace")
    room = max(0, WIDTH - len(text))
    n = min(len(left), max(room // 2, room - len(right)))
    m = room - n
    return (
        ("…" if len(left) > n else "")
        + (left[-n:] if n else "")
        + text
        + right[:m]
        + ("…" if len(right) > m else "")
    )


def _size(item):
    return len(json.dumps(item, ensure_ascii=False).encode("utf-8")) + 1


def _neighbors(data, hit, end, number, last, distance):
    """Yield line bounds nearest first. Do not fetch the next block or split a giant line."""
    left = data.rfind(b"\n", 0, hit) + 1
    right = end + 1
    for step in range(1, distance + 1):
        if number > step:
            stop = left - 1
            left = data.rfind(b"\n", 0, stop) + 1 if stop >= 0 else 0
            yield number - step, left, stop
        if number + step <= last:
            stop = -1
            if right < len(data):
                stop = data.find(b"\n", right)
                if stop < 0:
                    stop = len(data)
            yield number + step, right, stop
            if stop >= 0:
                right = stop + 1


def _context(item, data, hit, end, last, distance, shown, item_cap):
    rows, gaps = [], []
    # Even a control character can expand to six bytes in JSON. Reserve a gap
    # for every neighbor so the first hit remains usable under the byte limit.
    room = item_cap - _size(item) - 40
    room -= 2 * distance * (_size({"line": last, "reason": "unavailable"}) + 1)
    if room < 0:
        return
    for number, start, stop in _neighbors(data, hit, end, item["line"], last, distance):
        if number in shown:
            gaps.append({"line": number, "reason": "duplicate"})
            continue
        if stop < 0:
            gaps.append({"line": number, "reason": "unavailable"})
            continue
        if number == 1 and data.startswith(b"\xef\xbb\xbf"):
            start += 3
        if stop > start and data[stop - 1] == 13:
            stop -= 1
        text = data[start : min(stop, start + 4 * (WIDTH + 1))].decode("utf-8", "replace")
        clipped = len(text) > WIDTH
        row = {"line": number, "text": text[:WIDTH] + ("…" if clipped else "")}
        size = _size(row) + 1
        if size > room:
            gaps.append({"line": number, "reason": "budget"})
            continue
        room -= size
        rows.append(row)
        shown.add(number)
        if clipped:
            gaps.append({"line": number, "reason": "clipped"})
    shown.add(item["line"])
    item["context"] = sorted(rows, key=lambda row: row["line"])
    if gaps:
        item["context_gaps"] = sorted(gaps, key=lambda gap: gap["line"])


def _scan(
    source, row, first, pos, text, line, whole_word, limit, budget=None, context=0, overhead=0
):
    budget = BUDGET if budget is None else budget
    terms = text if isinstance(text, list) else [text]
    literals = {term.encode("utf-8"): term for term in terms}
    # Use bytes.find on blocks without a hit. Regex boundary checks across
    # every byte are expensive when searching for a rare instance by name.
    words = (
        {
            t: re.compile(rb"(?<![A-Za-z0-9_$])" + re.escape(t) + rb"(?![A-Za-z0-9_$])")
            for t in literals
        }
        if whole_word
        else {}
    )
    items = []
    shown = set()
    used = 0
    source.seek(pos)
    number = first
    size = row["size"]

    def page(stop, resume=None):
        return {
            "items": items,
            "next_line": resume,
            "stop": stop,
            "scanned_bytes": source.tell() - pos,
        }

    while source.tell() < size and number <= row["lines"]:
        remaining = budget - (source.tell() - pos)
        if remaining <= 0:
            break
        data = source.read(min(BLOCK, remaining))
        if not data:
            raise ValueError("Unexpected EOF. Refresh the index.")
        # Complete the last physical line so a literal, a UTF-8 code point or
        # an identifier boundary cannot disappear between adjacent reads.
        if not data.endswith(b"\n") and source.tell() < size:
            data += source.readline(remaining - len(data))
            if not data.endswith(b"\n") and source.tell() < size:
                # The budget split a line. Replay that whole line on the next page.
                data = data[: data.rfind(b"\n") + 1]
        cursor = 0
        while number < line and cursor < len(data):
            end = data.find(b"\n", cursor)
            cursor = end + 1 if end >= 0 else len(data)
            number += 1
        # Keep each alternative's next hit until its line is consumed.
        hits = dict.fromkeys(literals, -1)
        while cursor < len(data):
            for t, hit in hits.items():
                if hit < cursor:
                    hit = data.find(t, cursor)
                    if hit >= 0 and whole_word:
                        match = words[t].search(data, hit)
                        hit = match.start() if match else -1
                    hits[t] = hit if hit >= 0 else len(data)
            needle = min(hits, key=hits.get)
            hit = hits[needle]
            if hit == len(data):
                number += data.count(b"\n", cursor) + int(not data.endswith(b"\n"))
                break
            number += data.count(b"\n", cursor, hit)
            end = data.find(b"\n", hit)
            if end < 0:
                end = len(data)
            item = {
                "line": number,
                "text": _excerpt(data, hit, end, needle, literals[needle], number),
            }
            if isinstance(text, list):
                item["matched"] = literals[needle]
            if context:
                _context(item, data, hit, end, row["lines"], context, shown, ITEM_BYTES - overhead)
            used += _size(item)
            if items and used > ITEM_BYTES:
                return page("limit", number)
            items.append(item)
            cursor, number = end + 1, number + 1
            if len(items) >= limit:
                return page("limit", number) if number <= row["lines"] else page("eof")
    if source.tell() >= size or number > row["lines"]:
        return page("eof")
    if number <= line:
        raise ValueError("A line or gap from its index offset exceeds the search budget.")
    return page("budget", number)


def search(
    reader, file=None, text="", line=1, whole_word=False, limit=12, contains="", offset=0, context=0,
    search_id=None,
):
    """One excerpt per line. Project cursors count filtered files and source lines."""
    terms = text if isinstance(text, list) else [text]
    if not 1 <= len(terms) <= 8 or any(
        not isinstance(t, str) or not 1 <= len(t) <= 512 or any(c in t for c in "\r\n\0")
        for t in terms
    ):
        raise ValueError("Expected 1..8 nonempty single-line literals of up to 512 characters")
    if (
        type(line) is not int
        or line < 1
        or type(whole_word) is not bool
        or type(limit) is not int
        or not 1 <= limit <= 40
    ):
        raise ValueError("Expected line >= 1, boolean whole_word and limit in 1..40")
    if type(context) is not int or not 0 <= context <= 6:
        raise ValueError("Expected context in 0..6")
    if file is None:
        generation = reader.db.execute(
            "SELECT v FROM meta WHERE k='search_generation'"
        ).fetchone()
        key = None
        if generation:
            # Bind an ordinal to the generation and selection, not to page size or context.
            selection = json.dumps([generation[0], terms, contains, whole_word])
            key = hashlib.sha256(selection.encode("ascii")).hexdigest()[:32]
        if search_id is not None and (key is None or search_id != key):
            raise ValueError(
                "Index or search filters changed. Restart without search_id, offset or line."
            )
        out = _project(reader, text, line, whole_word, limit, contains, offset, context)
        if key:
            out["search_id"] = key
            if (offset or line > 1) and search_id is None:
                out["coverage"] += " No search_id supplied. Cannot verify the previous page."
        else:
            out["coverage"] += " Refresh this legacy index to enable search_id checks."
        return out
    if search_id is not None:
        raise ValueError("search_id applies only to project search. Omit file.")
    if offset or contains:
        raise ValueError("Omit file when using contains or offset")
    return _single(reader, file, text, line, whole_word, limit, BUDGET, context)


def _single(reader, file, text, line, whole_word, limit, budget, context):
    if (
        not isinstance(file, str)
        or not file
        or "\0" in file
        or Path(file).anchor
        or PureWindowsPath(file).anchor
        or ".." in Path(file).parts
        or ".." in PureWindowsPath(file).parts
    ):
        raise ValueError("Expected a relative path from the source index")
    row = reader.db.execute("SELECT id,size,mtime,lines FROM src WHERE path=?", (file,)).fetchone()
    if not row:
        # Confirm a directory with one index seek. Never probe the filesystem
        # or switch to a multi-file search on behalf of the caller.
        prefix = file.rstrip("/") + "/"
        first = reader.db.execute(
            "SELECT path,lang FROM src WHERE path>=? ORDER BY path LIMIT 1", (prefix,)
        ).fetchone()
        if first and first[0].startswith(prefix):
            if first[1] == "sv":
                raise IndexedDirectory(prefix)
            raise ValueError(
                "Path is not in the source index. Choose an exact file with project_files. "
                "Directory searches with contains only scan HDL files."
            )
        raise ValueError(
            "Path is not in the source index. For a directory omit file and use contains "
            "to filter indexed HDL paths. For a file copy its exact relative path from project_files."
        )
    path = reader.root / file
    before = _path_stat(path, reader.root)
    _check(before, row)
    if line > row["lines"]:
        return {"file": file, "items": [], "next_line": None, "stop": "eof", "scanned_bytes": 0}
    loc = reader.db.execute(
        "SELECT line,pos FROM loc WHERE fid=? AND line<=? ORDER BY line DESC LIMIT 1",
        (row["id"], line),
    ).fetchone()
    first, pos = loc if loc else (1, 0)
    if not (1 <= first <= line and 0 <= pos < row["size"]):
        raise ValueError("Invalid source offset. Refresh the index.")
    with path.open("rb") as source:
        _check(os.fstat(source.fileno()), row, before)
        overhead = _size(file) + 48 if context else 0
        result = _scan(
            source, row, first, pos, text, line, whole_word, limit, budget, context, overhead
        )
        _check(os.fstat(source.fileno()), row, before)
    _check(_path_stat(path, reader.root), row, before)
    return {"file": file, **result}


def _project(reader, text, line, whole_word, limit, contains, offset, context):
    if type(offset) is not int or offset < 0 or not isinstance(contains, str):
        raise ValueError("Expected nonnegative file offset and literal path filter")
    cap = 128
    rows = reader.db.execute(
        "SELECT path,size FROM src WHERE lang='sv' AND instr(path,?)>0 "
        "ORDER BY path LIMIT ? OFFSET ?",
        (contains, cap + 1, offset),
    ).fetchall()
    items = []
    skipped = []
    used = 0
    scanned = 0
    item_bytes = 0

    def page(reason, idx=None, resume=None):
        return dict(
            items=items,
            stop=reason,
            next_offset=idx,
            next_line=resume,
            scanned_bytes=used,
            files_scanned=scanned,
            skipped=skipped,
            coverage="Indexed HDL only. Resume with identical filters. Skipped files and unsearched pages remain unknown.",
        )

    for i, (path, size) in enumerate(rows[:cap], offset):
        first = line if i == offset else 1
        if used and size > BUDGET - used:
            return page("budget", i, first)
        try:
            part = _single(
                reader, path, text, first, whole_word, limit - len(items), BUDGET - used, context
            )
        except (OSError, ValueError) as exc:
            skipped.append({"offset": i, "reason": str(exc)[:100]})
            # Stop after a failed read. Bytes consumed before the error are unknown.
            return page("skipped", i + 1, 1)
        scanned += 1
        used += part["scanned_bytes"]
        for hit in part["items"]:
            item = dict(hit, file=path, offset=i)
            if context:
                item_bytes += _size(item)
                if items and item_bytes > ITEM_BYTES:
                    return page("limit", i, hit["line"])
            items.append(item)
        if part["next_line"] is not None:
            return page(part["stop"], i, part["next_line"])
        if len(items) >= limit and i + 1 < offset + len(rows):
            return page("limit", i + 1, 1)
    return page("budget", offset + cap, 1) if len(rows) > cap else page("eof")
