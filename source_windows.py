"""Fair, byte-limited excerpts around a handful of anchors in one indexed file."""

import json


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
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))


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


def _select(rows, anchors, context, budget):
    selected = {}
    # Give short anchors their full cost before splitting the rest equally.
    for n in sorted(anchors, key=lambda line: rows[line][1]):
        row = _fit(rows[n], budget // (len(anchors) - len(selected)))
        selected[n] = row
        budget -= row[1]
    # One ring at a time, one neighbor per anchor before trying the other
    # side. Never jump a gap to include a cheaper but disconnected line.
    for distance in range(1, context + 1):
        for side in (-1, 1):
            for anchor in anchors:
                n = anchor + side * distance
                if n in selected or n not in rows or n - side not in selected:
                    continue
                if rows[n][1] <= budget:
                    selected[n] = rows[n]
                    budget -= rows[n][1]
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
    missing = [n for n in anchors if n > total]
    rows = _collect(reader, file, present, context, total)
    # Each quoted row already includes the cost of an escaped newline. Leave
    # room for at most six headings, range metadata, freshness and caution.
    selected = _select(rows, present, context, 9600 - _cost(file))
    ranges = []
    parts = []
    for low, high in _merge((n, n) for n in sorted(selected)):
        ranges.append(dict(start_line=low, end_line=high))
        parts.append(f"--- lines {low}-{high} ---")
        parts.extend(selected[n][0] for n in range(low, high + 1))
    clipped = sum(row[2] for row in selected.values())
    omitted = len(rows) - len(selected)
    result = dict(
        file=file,
        text="\n".join(parts),
        anchors=anchors,
        ranges=ranges,
        missing_lines=missing,
        clipped_lines=clipped,
        clipped_anchors=[n for n in present if selected[n][2]],
        omitted_lines=omitted,
        truncated=bool(missing or clipped or omitted),
    )
    if lang == "sv":
        add_width_hint(result, selected, sorted(selected))
    return result
