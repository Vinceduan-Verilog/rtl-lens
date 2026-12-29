"""Attach small, complete primary-source windows to a diagnostic lookup."""

import json

import source_windows
from source_search import _check, _path_stat


def _targets(result):
    signals = result.get("signals", ())
    if signals:
        yield "lead", signals[0], 6
        # When the symptom points to a buffer write, show a related allocation
        # from the same disclosed instance definition, within the original budget.
        lead = signals[0]
        if ("ordering" in result.get("categories", ()) and lead.get("tier") == "full"
                and lead.get("kind") == "driver" and lead.get("module")):
            from debug_clues import fields
            if fields(lead.get("signal", "")) & {"reorder", "buffer", "ram", "mem", "storage"}:
                for other in signals[1:]:
                    if (other.get("kind") == "driver" and other.get("tier") == "full"
                            and other.get("module") == lead["module"] and other.get("file") == lead.get("file")
                            and fields(other.get("signal", "")) & {"available", "free", "eligible", "reserved"}):
                        yield "ownership", other, 3
                        break
    checks = result.get("final_checks") or {}
    if checks.get("needs_refresh") or not checks.get("sites"):
        return
    primary = checks["sites"][0]
    callers = primary.get("callers", ())
    if callers:
        yield "caller", callers[0], 4
        if len(callers) > 1:
            yield "other_caller", callers[1], 3
    else:
        yield "checker", primary, 4


def collect(reader, result):
    """Select only already disclosed sites. Do not expand a stale or over-wide line."""
    if (result.get("freshness", {}).get("status") not in ("verified", "partial")
            or result.get("coverage", {}).get("needs_refresh")):
        return []
    packets = []
    entries = {}
    for role, item, radius in _targets(result):
        file, line = item.get("file"), item.get("line")
        if not file or type(line) is not int or line <= 0:
            continue
        try:
            if file not in entries:
                entries[file] = (*source_windows.source_info(reader, file), [])
            row, stamp, requests = entries[file]
            if row["size"] <= 4 << 20 and row["lang"] == "sv" and line <= row["lines"]:
                requests.append((role, line, max(1, line - radius), min(row["lines"], line + radius)))
        except (ValueError, OSError):
            continue
    for file, (row, stamp, requests) in entries.items():
        if not requests:
            continue
        try:
            intervals = sorted((a, b) for _, _, a, b in requests)
            rows = source_windows.read_rows(reader, row, stamp, source_windows._merge(intervals))
            _check(_path_stat(reader.root / file, reader.root), row, stamp)
        except (ValueError, OSError):
            continue
        for role, line, start, end in requests:
            if rows[line][2]:
                continue
            # Keep complete physical lines. Cut off context at a clipped line.
            start = max([start] + [n + 1 for n in range(start, line) if rows[n][2]])
            end = min([end] + [n - 1 for n in range(line + 1, end + 1) if rows[n][2]])
            packets.append((role, file, line, rows, start, end))
    return packets


def attach(result, packets, capacity):
    """Only use spare bytes. Preserve existing capture evidence, cursors and hints."""
    if not packets or result.get("truncated") or result.get("freshness", {}).get("status") == "stale":
        return
    windows = []
    taken = set()
    room = min(2200, capacity - 40)
    for role, path, line, rows, start, end in packets:
        if (path, line) in taken:
            continue
        for width in (6, 4, 2):
            span = range(max(start, line - width), min(end, line + width) + 1)
            keep = [n for n in span if (path, n) not in taken]
            text = "\n".join(rows[n][0] for n in keep)
            trial = windows + [dict(role=role, file=path, line=line, text=text)]
            if len(json.dumps(trial, ensure_ascii=False, separators=(",", ":")).encode("utf8")) <= room:
                windows = trial
                taken.update((path, n) for n in keep)
                break
    if windows:
        result["excerpts"] = windows
