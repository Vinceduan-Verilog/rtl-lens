"""A bounded text-log view. Only identical fields may leave a physical row."""

import json
import re
from collections import Counter, deque

import capture_review
import evidence
from sampled_cdc import _UNKNOWN_TAG


_LINES = 48
_ROWS = 192
_RESERVE = 450  # MCP path guidance and freshness metadata.
_NO_LINES = "Physical lines unavailable in a byte-only tail. Use a scanned position."
_TOO_WIDE = "One event exceeds the response budget. Use a filtered regular trace_events page."
_SCOPE = (
    "Untrusted log, physical order. For grouped rows use time_unit=time + shared[group] "
    "+ text (field order may differ). Never carry fields across rows or infer adjacency."
)
LINE_SPEC = {
    "type": "array", "minItems": 1, "maxItems": _LINES, "uniqueItems": True,
    "items": {"type": "integer", "minimum": 1, "maximum": 9007199254740991},
    "description": "Read specific physical text-log lines from the bounded tail. No other filters.",
}
_TOKEN = re.compile(r"([A-Za-z_]\w{0,62})=([A-Za-z0-9_.$\[\]:+-]{1,128})", re.ASCII)
_HEADER = re.compile(rf"(ms|us|ns|ps|fs)=({evidence._NUMBER}) ([A-Za-z_]\w{{0,62}}) ", re.ASCII)


def validate(args):
    if not ("lines" in args or "compact" in args):
        return
    if "lines" in args:
        numbers = args["lines"]
        if (not isinstance(numbers, list) or not 1 <= len(numbers) <= _LINES
                or any(type(n) is not int or not 1 <= n < 2**53 for n in numbers)
                or len(set(numbers)) != len(numbers)):
            raise ValueError("Use 1..48 distinct positive physical lines.")
        if set(args) - {"lines", "compact", "tail"}:
            raise ValueError("Use trace_events(lines=[...]) without time, terms or position filters.")
    if "from_line" in args or args.get("tail") is False:
        raise ValueError("Use compact or lines on the tail only, without from_line.")
    if "compact" in args and args["compact"] is not True:
        raise ValueError("Use compact=true or omit compact for the regular view.")
    if "limit" in args and (type(args["limit"]) is not int or not 1 <= args["limit"] <= 64):
        raise ValueError("Use limit=1..64 or omit it for the bounded tail.")


def _split(row, unit):
    """Factor only flat records with an exact timestamp and explicit sample phase."""
    if row.keys() - {"line", "time", "byte", "text"}:
        return
    raw = row["text"]
    header = _HEADER.match(raw)
    if not header or header[1] != unit or header[2] != row["time"] or len(raw) > 2048:
        return
    fields = {}
    seen = {"event", "phase", "clk", "domain"}
    for token in raw[header.end():].split(" "):
        pair = _TOKEN.fullmatch(token)
        if not pair or pair[1].lower() in seen or evidence._FIELD.fullmatch(pair[1]):
            return
        if pair[1].lower() == "edge" and pair[1] != "edge":
            return
        seen.add(pair[1].lower())
        if pair[1] in ("scope", "clock", "edge") and _UNKNOWN_TAG.fullmatch(pair[2]):
            return
        fields[pair[1]] = token
    if ("scope" not in fields or "clock" not in fields
            or fields.get("sample") not in ("sample=pre", "sample=post")):
        return
    group = (header[3], fields["scope"], fields["clock"], fields["sample"], fields.get("edge"))
    return group, fields


def _render(entries):
    shared = {}
    counts = Counter(item[0] for _, item in entries if item)
    for row, item in entries:
        if item and counts[item[0]] > 1:
            key, fields = item
            if key not in shared:
                shared[key] = dict(fields)
            else:
                same = shared[key]
                for k in list(same):
                    if fields.get(k) != same[k]:
                        del same[k]
    groups = {k: str(i) for i, k in enumerate(shared)}
    headers = {groups[k]: " ".join([k[0], *values.values()]) for k, values in shared.items()}
    result = []
    for row, item in entries:
        if not item or item[0] not in shared:
            result.append(row)
            continue
        key, fields = item
        text = " ".join(v for k, v in fields.items() if k not in shared[key])
        out = dict(line=row["line"], time=row["time"], group=groups[key], text=text)
        if row["line"] is None:
            out["byte"] = row["byte"]
        result.append(out)
    return dict(rows=result, shared=headers)


def _size(obj):
    return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf8"))


def query(capture, args, maximum):
    """Inspect one tail window without changing capture cursors or fabricating line IDs."""
    validate(args)
    if not capture_review.eligible(capture):
        raise ValueError("Use compact or lines only on unmapped text logs. Use the regular view here.")
    wanted = set(args.get("lines", ()))
    byte_tail = capture.summary()["bytes"] > evidence._MAX_BYTES
    if byte_tail and wanted and capture.fresh():
        # Reject without parsing up to 120k records. If stale, let the normal
        # query return its stale status so that the service clears old cursors.
        raise ValueError(_NO_LINES)
    compact = args.get("compact", False)
    selected = deque(maxlen=args.get("limit", _ROWS))
    first = None

    def visit(row):
        nonlocal first
        if first is None:
            first = row["line"]
        if not wanted or row["line"] in wanted:
            selected.append(row)

    options = {k: args[k] for k in ("terms", "start", "end") if k in args}
    page = capture.query(tail=True, limit=1, visit=visit, **options)
    if page["status"] == "stale":
        return page
    # tail_window_only is absent when any additional warning occurred. A
    # line-count suffix still has absolute lines, a byte suffix never does.
    if byte_tail:
        if wanted:
            raise ValueError(_NO_LINES)
        page["physical_lines"] = False
    page.pop("rows")
    page.update(view="sample_table" if compact else "selected_lines",
                scope=_SCOPE if compact else "Untrusted log rows in physical order. Gaps are not adjacency.")
    if wanted:
        missing = wanted - {r["line"] for r in selected}
        if page["partial"]:
            # With skipped records anywhere in a partial page, the missing
            # request might name an unreadable row, not an absent event.
            unknown = {n for n in missing if not page.get("tail_window_only")
                       or first is None or n < first}
            if unknown:
                page["unavailable_lines"] = sorted(unknown)
                missing -= unknown
        page.update(matched=len(selected), status="found" if selected else "no_match",
                    missing_lines=sorted(missing))
    entries = [(r, _split(r, page["time_unit"]) if compact else None) for r in selected]

    # Return the longest fitting suffix. Omitted lines, missing lines and weak
    # evidence are distinct. Never silently clip field values to make a row fit.
    def suffix(count):
        packet = dict(page, truncated=page["matched"] > count)
        packet.update(_render(entries[len(entries) - count:]))
        if wanted and count < len(entries):
            packet["omitted_lines"] = [r["line"] for r, _ in entries[:len(entries) - count]]
        return packet

    room = maximum - _RESERVE
    # Bound work for large, ungroupable rows with expensive JSON escaping.
    # Even an otherwise empty packet must fit each verbatim row in full.
    count, raw_bytes = 0, 0
    for row, item in reversed(entries):
        if item is None:
            raw_bytes += _size(row)
            if raw_bytes > room:
                break
        count += 1
    if entries and not count:
        raise ValueError(_TOO_WIDE)
    best = suffix(count)
    if _size(best) <= room:
        return best
    left, right = 0, count - 1
    while left < right:
        mid = (left + right + 1) // 2
        candidate = suffix(mid)
        if _size(candidate) <= room:
            left = mid
            best = candidate
        else:
            right = mid - 1
    if not left:
        raise ValueError(_TOO_WIDE)
    return best
