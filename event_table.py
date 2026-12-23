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
    if not args.keys() & {"lines", "compact", "timeline", "beats", "before_line"}:
        return
    if "beats" in args and (args["beats"] is not True or args.keys() & {"timeline", "compact"}):
        raise ValueError("Use beats=true instead of timeline or compact.")
    if "before_line" in args and (args.get("beats") is not True
                                  or type(args["before_line"]) is not int
                                  or not 1 <= args["before_line"] < 2**53):
        raise ValueError("Use a positive physical before_line with beats=true.")
    if "lines" in args:
        numbers = args["lines"]
        if (not isinstance(numbers, list) or not 1 <= len(numbers) <= _LINES
                or any(type(n) is not int or not 1 <= n < 2**53 for n in numbers)
                or len(set(numbers)) != len(numbers)):
            raise ValueError("Use 1..48 distinct positive physical lines.")
        if set(args) - {"lines", "compact", "timeline", "beats", "tail"}:
            raise ValueError("Use trace_events(lines=[...]) without time, terms or position filters.")
    if "from_line" in args or args.get("tail") is False:
        raise ValueError("Use these views on the tail only, without from_line.")
    if "timeline" in args and args["timeline"] is not True:
        raise ValueError("Use timeline=true or omit timeline for the regular view.")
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


_TIMELINE_ROWS = 512
_TIMELINE_SCOPE = (
    "Untrusted data. Sort by physical L. Each stream has fixed fields plus columns in order. "
    "Each 'L@time ... | values' lists ALL samples sharing those values, in time_unit. "
    "No inferred adjacency, continuity or values between samples. Other rows are verbatim."
)


def _stream(key, samples):
    """No delta coding. Every value belongs to an explicit list of samples."""
    first = samples[0][1]
    others = samples[1:]
    fixed = {k: v for k, v in first.items()
             if all(fields[k] == v for _, fields in others)}
    varying = [k for k in first if k not in fixed]
    runs = []
    previous = None
    for row, fields in samples:
        values = " ".join(fields[k].split("=", 1)[1] for k in varying)
        if values != previous:
            runs.append(([], values))
            previous = values
        runs[-1][0].append("L" + str(row["line"]) + "@" + row["time"])
    return dict(fixed=" ".join([key[0], *fixed.values()]), columns=" ".join(varying),
                samples=[" ".join(refs) + " | " + values for refs, values in runs])


def _timeline(entries):
    groups = {}
    raw = []
    for row, item in entries:
        if not item or row["line"] is None:
            raw.append(row)
            continue
        key, fields = item
        groups.setdefault((key, tuple(fields)), []).append((row, fields))
    streams = [_stream(key, records) for (key, _), records in groups.items()]
    return dict(rows=streams + raw, returned=len(entries))


def _size(obj):
    return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf8"))


def query(capture, args, maximum):
    """Inspect one tail window without changing capture cursors or fabricating line IDs."""
    validate(args)
    if not capture_review.eligible(capture):
        raise ValueError("Use compact, timeline, beats or lines only on unmapped text logs.")
    wanted = set(args.get("lines", ()))
    byte_tail = capture.summary()["bytes"] > evidence._MAX_BYTES
    if byte_tail and (wanted or args.get("beats")) and capture.fresh():
        # Reject without parsing up to 120k records. If stale, let the normal
        # query return its stale status so that the service clears old cursors.
        raise ValueError(_NO_LINES)
    if args.get("beats"):
        import event_beats_page

        return event_beats_page.query(capture, args, maximum, _split)
    timeline = args.get("timeline", False)
    compact = timeline or args.get("compact", False)
    selected = deque(maxlen=args.get("limit", _TIMELINE_ROWS if timeline else _ROWS))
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
    if timeline:
        page.update(view="timeline", scope=_TIMELINE_SCOPE)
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
        tail = entries[len(entries) - count:]
        packet.update(_timeline(tail) if timeline else _render(tail))
        if wanted and count < len(entries):
            packet["omitted_lines"] = [r["line"] for r, _ in entries[:len(entries) - count]]
        return packet

    # For a dense page prefer measured samples to optional guidance. The
    # protocol adds a path hint only if it fits, and always adds freshness.
    room = maximum - (128 if timeline else _RESERVE)
    # Bound work for large, ungroupable rows with expensive JSON escaping.
    # Even an otherwise empty packet must fit each verbatim row in full.
    count, raw_bytes = 0, 0
    for row, item in reversed(entries):
        if item is None or (timeline and row["line"] is None):
            raw_bytes += _size(row)
            if raw_bytes > room:
                break
        count += 1
    if entries and not count:
        raise ValueError(_TOO_WIDE)
    best = suffix(count)
    used = _size(best)
    if used <= room:
        # A lead must never displace an observation. Do not connect rows across
        # a filter, a skipped sample, an incomplete edge or a partial window.
        if (timeline and set(args) <= {"timeline", "tail"} and not byte_tail
                and not best["partial"] and not best["truncated"] and entries
                and room - used >= 200 and not best.get("confidence", {}).get("unterminated")):
            import event_landmarks

            capacity = room - used - len(',"landmarks":')
            invalid = {row["line"]: "raw" for row, item in entries if not item}
            leads = event_landmarks.locate([row for row, _ in entries], capacity=capacity,
                                           invalid=invalid)
            if leads and used + _size({"landmarks": leads}) <= room:
                best["landmarks"] = leads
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
