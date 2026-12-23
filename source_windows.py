"""Byte-limited source windows grouped by exact indexed file and physical line."""

import json
import os
from pathlib import Path, PureWindowsPath

from source_search import _check, _path_stat

MAX_RADIUS = 24
CONTEXT_SCHEMA = {
    "type": "integer",
    "minimum": 0,
    "maximum": 512,
    "description": "Lines per side. With windows use 0..24 unless cap_context=true.",
}
WINDOWS_SCHEMA = {
    "type": "array",
    "description": "Other locations. Inherit primary file/context if omitted. Use 0..24. No also.",
    "minItems": 1,
    "maxItems": 7,
    "items": {
        "type": "object",
        "properties": {
            "file": {"type": "string", "minLength": 1, "maxLength": 512},
            "line": {"type": "integer", "minimum": 1, "maximum": 200000000},
            "context": CONTEXT_SCHEMA,
        },
        "required": ["line"],
        "additionalProperties": False,
    },
}


def _invalid_path(file):
    return any(p.anchor or ".." in p.parts for p in (Path(file), PureWindowsPath(file)))


def validate_windows(args, hint=None):
    """Validate the entire request before any source read or argument repair."""
    if "also" in args:
        raise ValueError("Choose windows or also. Use {\"line\":n} inside windows for this file.")
    if set(args) - {"file", "line", "context", "windows", "cap_context"}:
        raise ValueError("Use file, line, windows and optional context and cap_context only.")
    if type(args.get("cap_context", False)) is not bool:
        raise ValueError("Expected a boolean for cap_context.")
    windows = args.get("windows")
    if type(windows) is not list or not 1 <= len(windows) <= 7:
        raise ValueError("Expected windows with 1..7 additional locations. Split larger requests.")
    locations = []
    exceeded = []
    for i, item in enumerate([args, *windows]):
        if type(item) is not dict or (i and set(item) - {"file", "line", "context"}):
            raise ValueError("Each window needs line and optional file and context only.")
        file = item.get("file", args.get("file"))
        line, context = item.get("line"), item.get("context", args.get("context", 3))
        if (
            type(file) is not str
            or not file.strip()
            or len(file) > 512
            or "\0" in file
            or any(0xD800 <= ord(c) <= 0xDFFF for c in file)
        ):
            raise ValueError("Use exact indexed file paths of 1..512 characters in windows.")
        if _invalid_path(file):
            raise ValueError("Path is not in the source index")
        if type(line) is not int or not 1 <= line <= 200000000:
            raise ValueError("Expected a line number in 1..200000000 for each location.")
        field = f"windows[{i - 1}].context" if i else "context"
        if type(context) is not int or not 0 <= context <= CONTEXT_SCHEMA["maximum"]:
            raise ValueError(f"Expected integer {field} in 0..24 (0..512 with cap_context=true).")
        if context > MAX_RADIUS and "context" in item:
            exceeded.append(f"{field}={context}")
        locations.append((file, line, context, field, "context" not in item))
    if exceeded and not args.get("cap_context"):
        message = (
            "Use context in 0..24 for all locations with windows. Got " + ", ".join(exceeded)
            + ". Retry with these set to 24 or set cap_context=true. "
            "Use separate single locations to keep larger radii."
        )
        if hint is None:
            raise ValueError(message)

        def capped(item):
            fixed = dict(item)
            if fixed.get("context", 0) > MAX_RADIUS:
                fixed["context"] = MAX_RADIUS
            return fixed

        retry = capped(args)
        retry["windows"] = [capped(item) for item in windows]
        raise hint(message, retry)
    return locations


def source_info(reader, file):
    """Record identity for the duration of the entire multi-file query."""
    row = reader.db.execute("SELECT * FROM src WHERE path=?", (file,)).fetchone()
    if not row or _invalid_path(file):
        raise ValueError("Path is not in the source index")
    path = reader.root / file
    before = _path_stat(path, reader.root)
    _check(before, row)
    return row, before


def _discard_tail(source):
    while True:
        tail = source.readline(64 * 1024)
        if not tail or tail.endswith(b"\n"):
            return


def read_rows(reader, row, before, intervals):
    """Read disjoint ranges in order. Open once and never rescan a common sparse block."""
    if not intervals:
        return {}
    rows = {}
    path = reader.root / row["path"]
    with path.open("rb") as source:
        _check(os.fstat(source.fileno()), row, before)
        next_line = 0
        more = False
        for low, high in intervals:
            start = reader.db.execute(
                "SELECT line,pos FROM loc WHERE fid=? AND line<=? ORDER BY line DESC LIMIT 1",
                (row["id"], low),
            ).fetchone()
            first, pos = start if start else (1, 0)
            if not (1 <= first <= low and 0 <= pos < row["size"]):
                raise ValueError("Invalid source offset. Refresh the index.")
            if first < next_line:
                # A clipped final row leaves us in the middle of a physical
                # line. Discard its tail only when we cannot seek past it.
                if more:
                    _discard_tail(source)
                first = next_line
            else:
                source.seek(pos)
            offsets = dict(
                reader.db.execute(
                    "SELECT line,pos FROM loc WHERE fid=? AND line BETWEEN ? AND ?",
                    (row["id"], low, high),
                )
            )
            for number in range(first, high + 1):
                prefix = source.readline(1800)
                if not prefix:
                    raise ValueError("Unexpected EOF. Refresh the index.")
                more = not prefix.endswith(b"\n") and source.tell() < row["size"]
                if number >= low:
                    encoding = "utf-8-sig" if number == 1 else "utf-8"
                    raw = prefix.decode(encoding, "replace").rstrip()
                    rendered = "%d  %s" % (number, raw[:400])
                    rows[number] = rendered, _cost(rendered), more or len(raw) > 400
                if more and number < high:
                    # Skip the physical line using a known offset or bounded chunks.
                    if number + 1 in offsets:
                        source.seek(offsets[number + 1])
                    else:
                        _discard_tail(source)
            next_line = high + 1
        _check(os.fstat(source.fileno()), row, before)
    return rows


def _merge(intervals):
    """Merge adjacent or overlapping intervals, supplied in source order."""
    merged = []
    for low, high in intervals:
        if merged and low <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], high))
        else:
            merged.append((low, high))
    return merged


def _collect(reader, file, anchors, context, total):
    intervals = _merge((max(n - context, 1), min(n + context, total)) for n in anchors)
    rows = {}
    for low, high in intervals:
        # Only 6 * 49 lines can be requested. Reuse snippet's sparse seeks,
        # bounded decoding and opened-file checks once per disjoint interval.
        center = (low + high + 1) // 2
        captured = {}
        reader.snippet(file, center, center - low, _capture=captured)
        # Extra context on the right preserves the seek point at low.
        rows.update((n, captured[n]) for n in range(low, high + 1))
    return rows


def _cost(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _fit(row, allowance):
    """Clip only when a line would crowd out other anchors. Keep whole code points."""
    text, size, _ = row
    if size <= allowance:
        return row
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if _cost(text[:mid] + "…") <= allowance:
            lo = mid
        else:
            hi = mid - 1
    clipped = text[:lo] + "…"
    return clipped, _cost(clipped), True


def _select(rows, windows, budget):
    """Budget across files, first for every present anchor, then for close neighbors."""
    selected = {file: {} for file in rows}
    anchors = [
        (file, line, radius)
        for file, wanted in windows.items()
        for line, radius in sorted(wanted.items())
        if line in rows[file]
    ]
    # Give short anchors their full cost before splitting the rest equally.
    by_size = sorted(anchors, key=lambda item: rows[item[0]][item[1]][1])
    for i, (file, line, _) in enumerate(by_size):
        row = _fit(rows[file][line], budget // (len(anchors) - i))
        selected[file][line] = row
        budget -= row[1]
    # Never jump an unaffordable gap to include disconnected rows. An overlapping
    # window can still reach them from the other end, within its own radius.
    for distance in range(1, MAX_RADIUS + 1):
        for side in (-1, 1):
            for file, line, radius in anchors:
                if distance > radius:
                    continue
                n = line + side * distance
                shown = selected[file]
                if n in shown or n not in rows[file] or n - side not in shown:
                    continue
                if rows[file][n][1] <= budget:
                    shown[n] = rows[file][n]
                    budget -= rows[file][n][1]
    return selected


def add_width_hint(result, rows, visible):
    """Only analyze complete SV lines included in the returned text."""
    # Remove the rendered line number without re-parsing embedded newlines.
    source = {n: rows[n][0].partition("  ")[2] for n in visible if not rows[n][2]}
    if not any(">>" in text for text in source.values()):
        return
    from width_hints import analyze

    hint = analyze(source)
    if hint:
        result["width_hint"] = hint


def _ranges(numbers):
    return [list(pair) for pair in _merge((n, n) for n in sorted(numbers))]


def _render(file, anchors, rows, selected, detail=False):
    ranges = []
    parts = []
    for low, high in _ranges(selected):
        ranges.append(dict(start_line=low, end_line=high))
        parts.append(f"--- lines {low}-{high} ---")
        parts.extend(selected[n][0] for n in range(low, high + 1))
    missing = [n for n in anchors if n not in rows]
    clipped = [n for n in selected if selected[n][2]]
    omitted = len(rows) - len(selected)
    result = dict(
        file=file,
        text="\n".join(parts),
        anchors=anchors,
        ranges=ranges,
        missing_lines=missing,
        clipped_lines=len(clipped),
        clipped_anchors=[n for n in anchors if n in selected and selected[n][2]],
        omitted_lines=omitted,
        truncated=bool(missing or clipped or omitted),
    )
    if detail and omitted:
        result["omitted_ranges"] = _ranges(rows.keys() - selected.keys())
    if detail and clipped:
        result["clipped_ranges"] = _ranges(clipped)
    return result


def combine(reader, file, line, context, also, total, lang):
    if (
        type(also) is not list
        or not 1 <= len(also) <= 5
        or any(type(n) is not int or not 1 <= n <= 200000000 for n in [line, *also])
        or not 0 <= context <= 24
    ):
        raise ValueError("Use also with 1..5 positive line numbers and context in 0..24")
    anchors = sorted({line, *also})
    present = [n for n in anchors if n <= total]
    rows = _collect(reader, file, present, context, total)
    selected = _select({file: rows}, {file: dict.fromkeys(present, context)}, 9600 - _cost(file))
    shown = selected[file]
    result = _render(file, anchors, rows, shown)
    if lang == "sv":
        add_width_hint(result, shown, sorted(shown))
    return result


# Leave bytes for freshness, caution and a budget notice. Optional source hints
# must never evict excerpts or range metadata from the 14,500-byte MCP reply.
_PACKET = 13600


def _package(groups, rows, selected, adjustments):
    pieces = [
        _render(file, sorted(wanted), rows[file], selected[file], detail=True)
        for file, wanted in groups.items()
    ]
    for piece in pieces:
        if piece["file"] in adjustments:
            piece["context_adjustments"] = adjustments[piece["file"]]
            piece["truncated"] = True
    result = pieces[0]
    if len(pieces) > 1:
        result["sources"] = pieces[1:]
    if any(piece["truncated"] for piece in pieces):
        result["truncated"] = True
        hints = []
        if adjustments:
            hints.append(
                "See each file's context_adjustments. Read wider locations separately. "
                "omitted_ranges cover only the applied windows."
            )
        if any(piece["missing_lines"] for piece in pieces):
            hints.append("Check missing_lines against the file length.")
        if any(piece["omitted_lines"] for piece in pieces):
            hints.append("Read omitted_ranges separately if needed.")
        if any(piece["clipped_lines"] for piece in pieces):
            hints.append(
                "Retry clipped_ranges separately with context=0. "
                "Use search_file for literals past the 400-character line cap."
            )
        result["hint"] = " ".join(hints)
    return result


def _bounded(groups, rows, adjustments):
    # Avoid encoding the complete packet when the numbered lines alone exceed the cap.
    cost = sum(row[1] for lines in rows.values() for row in lines.values())
    if cost <= _PACKET:
        result = _package(groups, rows, rows, adjustments)
        if _cost(result) <= _PACKET:
            return result, rows
    count = sum(map(len, groups.values()))
    minimum = 24 * count  # Always reserve the maximum line number, separator and ellipsis.
    anchor_cost = sum(
        rows[f][n][1] for f, wanted in groups.items() for n in wanted if n in rows[f]
    )
    estimate = _PACKET - sum(_cost(f) + 200 for f in groups) - 90 * count - 100
    budget = max(minimum, min(anchor_cost, _PACKET), estimate)
    # Clipping can split ranges and grow the metadata as the source text shrinks.
    # Re-measure exact JSON bytes after every selection, leaving a growing margin.
    margin = 64
    while True:
        selected = _select(rows, groups, budget)
        result = _package(groups, rows, selected, adjustments)
        over = _cost(result) - _PACKET
        if over <= 0:
            return result, selected
        if budget == minimum:
            raise ValueError("Paths and metadata exceed the reply budget. Split windows by file.")
        smaller = max(minimum, budget - over - margin)
        # Check the exact anchor-only packet before clipping any anchor.
        budget = anchor_cost if smaller < anchor_cost < budget else smaller
        margin *= 2


def bundle(reader, file, line, context, windows, cap_context=False):
    """Union up to eight independent requests. Never assign other files to the primary."""
    locations = validate_windows(
        dict(file=file, line=line, context=context, windows=windows, cap_context=cap_context)
    )
    groups, adjustments = {}, {}
    for path, n, radius, field, inherited in locations:
        if radius > MAX_RADIUS:
            change = dict(path=field, line=n, requested=radius, applied=MAX_RADIUS)
            if inherited:
                change["inherited"] = True
            adjustments.setdefault(path, []).append(change)
        wanted = groups.setdefault(path, {})
        wanted[n] = max(wanted.get(n, 0), min(radius, MAX_RADIUS))

    # Validate the full set before opening any file, even for out-of-range anchors.
    info = {path: source_info(reader, path) for path in groups}
    rows = {}
    for path, wanted in groups.items():
        row, before = info[path]
        # Different radii can reverse the order of interval starts.
        total = row["lines"]
        intervals = sorted(
            (max(1, n - radius), min(total, n + radius))
            for n, radius in wanted.items()
            if n <= total
        )
        rows[path] = read_rows(reader, row, before, _merge(intervals))
    result, selected = _bounded(groups, rows, adjustments)
    for piece in [result, *result.get("sources", ())]:
        path = piece["file"]
        if info[path][0]["lang"] == "sv":
            add_width_hint(piece, selected[path], sorted(selected[path]))
            if "width_hint" in piece and _cost(result) > _PACKET:
                del piece["width_hint"]
    for path, (row, before) in info.items():
        _check(_path_stat(reader.root / path, reader.root), row, before)
    return result
