"""Bounded queries on a single, explicitly selected simulation capture."""

import json
import os
import re
import stat
from collections import deque
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path

from evidence_vcd import changes

_MAX_BYTES = 8 * 1024 * 1024
_MAX_LINES = 120000
_MAX_LINE = 8192
_MAX_OUTPUT = 10500
# Keep room for the first anomaly and its owner history on mapped tail pages.
_MAPPED_TAIL_OUTPUT = 7700
_STALE = "Capture changed or is unavailable. Reopen the service."
_NUMBER = r"[0-9]{1,32}(?:\.[0-9]{1,18})?"
_UNITS = ("ns", "ps", "us", "fs", "ms", "s")
_WEAK_TIME_RANK = {"s": 1, "t": 2, "ts": 2}
_KEY = r"(?:time_)?[munpf]?s|\$?time|t|ts|timestamp"
_FIELD = re.compile(_KEY, re.IGNORECASE)
# Start the search at a plausible first character. A case-insensitive
# lookbehind plus all alternatives at each byte is costly in padded logs.
# Include the Unicode long s matched by re.IGNORECASE.
_START = re.compile(r"[TtNnMmUuPpFfSs\u017f$@](?<![\w$.].)")
# A separate field such as 's=1' following 't=42' is not a unit suffix.
_VALUE = rf"({_NUMBER})(?:[ \t]*([munpf]?s)(?!\s*=|\s*:\s*[0-9]))?(?![\w.])"
_LOG_TIME = re.compile(
    rf"(?<![\w$.])(?:({_KEY})\s*[:=]|@(?=\s*[0-9]))\s*(?:{_VALUE})?", re.IGNORECASE
)
_JSON_TIME = re.compile(_VALUE, re.IGNORECASE)
_JSON_EXP_TIME = re.compile(
    rf"({_NUMBER}[eE][+-]?[0-9]{{1,2}})(?:[ \t]*([munpf]?s))?", re.IGNORECASE
)


class _AmbiguousTime(ValueError):
    """A row with conflicting time labels can still be shown unfiltered."""


def _instant(value):
    if not isinstance(value, str) or (value and not re.fullmatch(_NUMBER, value)):
        raise ValueError("Use non-negative decimal time strings in the capture's own units.")
    return Decimal(value) if value else None


def _unique(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Ambiguous JSON key")
    return fields


def _json_time(value):
    """Normalize bounded scientific time literals without rounding or changing signal values."""
    if isinstance(value, str):
        match = _JSON_TIME.fullmatch(value)
        if match:
            return match[1], (match[2] or "").lower()
        # Cap the exponent *before* fixed-point expansion. Do not use normalize(),
        # which can round a 32+18 digit timestamp at the current context precision.
        match = _JSON_EXP_TIME.fullmatch(value)
        if match:
            timestamp = format(Decimal(match[1]), "f")
            if "." in timestamp:
                timestamp = timestamp.rstrip("0").rstrip(".")
            if re.fullmatch(_NUMBER, timestamp):
                return timestamp, (match[2] or "").lower()
    return None, ""


def _labels(text, is_json):
    if not is_json:
        pos = 0
        while True:
            lead = _START.search(text, pos)
            if not lead:
                break
            m = _LOG_TIME.match(text, lead.start())
            if m:
                yield (m[1] or "@").lower(), m[2], (m[3] or "").lower()
                pos = m.end()
            else:
                pos = lead.end()
        return
    obj = json.loads(text, parse_float=str, parse_int=str, object_pairs_hook=_unique)
    if not isinstance(obj, dict):
        raise ValueError("Expected a JSON object")
    for field, value in obj.items():
        if _FIELD.fullmatch(field):
            value, unit = _json_time(value)
            yield field.lower(), value, unit


def _timestamp(text, is_json):
    # Single-letter s and short t/ts are also common signal names. Prefer
    # explicit markers regardless of field order in logs and JSON objects.
    best = 0
    chosen, unit, weak = "", "", ""
    conflict = False
    for field, value, suffix in _labels(text, is_json):
        rank = 3 if suffix else _WEAK_TIME_RANK.get(field, 3)
        if rank < best:
            continue
        if rank > best:
            best, chosen, unit, weak, conflict = rank, "", "", "", False
        named = field[5:] if field.startswith("time_") else field
        named = named if named in _UNITS else ""
        if named and suffix and named != suffix:
            conflict = True
        current = named or suffix
        if not value:
            if rank == 3:
                conflict = True
            continue
        if chosen and (Decimal(value) != Decimal(chosen) or (unit and current and unit != current)):
            conflict = True
        chosen, unit = value, current or unit
        weak = field if rank < 3 else ""
    if conflict:
        raise _AmbiguousTime
    return chosen, unit, weak


def on_final_edge(tail, line, time):
    """An untimed fragment can still belong to the preceding timestamp group."""
    if not tail:
        return False
    edge = tail.get("time") or tail.get("possible_time")
    return bool(
        (line is not None and line == tail["line"])
        or (edge and time and Decimal(time) == Decimal(edge))
    )


def confidence_notes(confidence, *, include_weak=True):
    """Record quality is independent of byte coverage and resumability."""
    notes = []
    if "unterminated" in confidence:
        tail = confidence["unterminated"]
        notes.append(
            f"Final log record at byte {tail['byte']} has no newline. It may be truncated. "
            "Treat this record and results depending on it as provisional."
        )
        if "possible_time" in tail:
            notes[-1] += " No timestamp. The preceding edge may be incomplete."
    if include_weak and "weak_time_fields" in confidence:
        keys = ", ".join(confidence["weak_time_fields"])
        notes.append(
            f"Time inferred from bare {keys} fields. Check for signal names and verify the time base."
        )
    return notes


def _window(
    f, size, log_tail, warn, stop_on_gap=False, anchor=None, cursor=None, *,
    skip=0, confidence=None, suffix_warn=None,
):
    """A partial suffix has exact byte positions but unknown absolute line numbers."""
    suffix_warn = suffix_warn or warn
    offset, number = anchor or (0, 1)
    if log_tail and size > _MAX_BYTES:
        offset, number = size - _MAX_BYTES, None
        f.seek(offset - 1)
        boundary = f.read(1) == b"\n"
    elif offset:
        f.seek(offset)
    length = min(size - offset, _MAX_BYTES)
    data = f.read(length)
    if len(data) != length:
        raise OSError("Short read")
    start, end = 0, len(data)
    if number is None:
        suffix_warn("Only the final byte window was scanned. Use byte offsets for positions.")
        if not boundary:
            start = data.find(b"\n") + 1 or end
    elif offset + end < size:
        end = data.rfind(b"\n") + 1
        if cursor is None:
            warn("Only the initial byte window was scanned. Later events may be missing.")
        elif not end:
            warn("Oversize line exceeds the byte window.")
    if log_tail:
        count = data.count(b"\n", start, end) + int(end > start and data[end - 1] != 10)
        if count > _MAX_LINES:
            suffix_warn("Only the final line window was scanned.")
            pos = end
            for _ in range(_MAX_LINES):
                pos = data.rfind(b"\n", start, pos - 1) + 1
            start = pos
            if number is not None:
                number += count - _MAX_LINES
    # A previously validated prefix needs only a newline search to seek a record.
    if skip:
        for _ in range(skip):
            start = data.find(b"\n", start, end) + 1
            if not start:
                return
        number += skip
    for _ in range(_MAX_LINES - skip):
        if start >= end:
            return
        stop = data.find(b"\n", start, end)
        if stop == -1:
            stop = end
        if stop - start > _MAX_LINE:
            warn("Oversize line skipped.")
            text = None
        else:
            raw = data[start:stop].rstrip(b"\r")
            if number == 1:
                raw = raw[3:] if raw.startswith(b"\xef\xbb\xbf") else raw
            try:
                text = raw.decode("utf8") if b"\0" not in raw else None
            except UnicodeDecodeError:
                text = None
            if text is None:
                warn("Invalid UTF-8 or binary line skipped.")
        if stop_on_gap and text is None:
            return
        # Only the real EOF can lack a newline. Never flag a bounded prefix.
        if (
            stop == end
            and offset + stop == size
            and confidence is not None
            and text
            and text.strip()
        ):
            confidence["unterminated"] = dict(line=number, byte=offset + start)
        yield number, offset + start, text
        start = min(stop + 1, end)
        if number is not None:
            number += 1
        # Advance only after the consumer accepts a complete line, including blanks.
        if cursor is not None:
            cursor["byte"], cursor["line"] = offset + start, number
    if start < end and cursor is None:
        warn("Line budget exhausted. Later events may be missing.")


def _logs(lines, is_json, warn, unit, confidence, stop_on_gap=False):
    fields = []
    previous = None
    for line, byte, text in lines:
        if text is None or not text.strip():
            continue
        try:
            time, suffix, weak = _timestamp(text, is_json)
        except _AmbiguousTime:
            warn("Conflicting or invalid time markers. Affected rows have no timestamp.")
            if stop_on_gap:
                return
            time, suffix, weak = "", "", ""
        except (ValueError, RecursionError):
            warn("Malformed JSON record skipped.")
            if stop_on_gap:
                return
            continue
        if time:
            unit(suffix)
            previous = time
        row = dict(line=line, byte=byte, time=time, text=text)
        if weak:
            row["weak_time_field"] = weak
            if weak not in fields:
                fields.append(weak)
                confidence["weak_time_fields"] = fields
        if "unterminated" in confidence:
            row["unterminated"] = True
            if time:
                confidence["unterminated"]["time"] = time
            elif previous:
                confidence["unterminated"]["possible_time"] = previous
        yield row


def _page(rows, tail, words, *, reserve_path=False):
    """Keep a contiguous prefix or suffix, including any clipped-row markers."""
    page = []
    room = min(_MAPPED_TAIL_OUTPUT, _MAX_OUTPUT) if reserve_path else _MAX_OUTPUT
    for item in reversed(rows) if tail else rows:
        text = item.get("text", "")
        if len(text) > 1024:
            offset = 0
            if words:
                folded = text.casefold()
                hit = min(folded.index(w) for w in words if w in folded)
                if len(folded) != len(text):
                    # A single source character can expand into several folded ones.
                    for index, char in enumerate(text):
                        hit -= len(char.casefold())
                        if hit < 0:
                            hit = index
                            break
                offset = min(len(text) - 1024, max(0, hit - 256))
            item = dict(item, text=text[offset : offset + 1024], clipped=True, char_offset=offset)
        n = len(json.dumps(item, ensure_ascii=False).encode("utf8")) + 1
        if room < n:
            break
        page.append(item)
        room -= n
    return page[::-1] if tail else page


class Source:
    """The caller selects one ordinary file. Query parameters never select paths."""

    def __init__(self, path):
        try:
            given = Path(path)
            if given.is_symlink() or (os.name == "nt" and ":" in given.name):
                raise ValueError
            self._path = given.resolve(strict=True)
            self._stat = self._path.stat()
            if not stat.S_ISREG(self._stat.st_mode):
                raise ValueError
            self._fd_ctime = None
            ext = given.suffix.lower()
            self._format = {".vcd": "vcd", ".jsonl": "jsonl", ".ndjson": "jsonl"}.get(ext, "log")
            with self._open() as f:
                sample = f.read(min(4096, self._stat.st_size))
                if b"\0" in sample:
                    raise ValueError
        except (OSError, ValueError, RuntimeError, TypeError) as exc:
            raise ValueError("Select a regular UTF-8 log, JSONL or VCD file.") from exc

    def _verify(self, current, opened=False):
        initial = self._stat
        # Windows may report creation time for stat() and change time for fstat().
        # Compare each to its own prior reading, while checking identity across both.
        if opened and self._fd_ctime is None:
            self._fd_ctime = current.st_ctime_ns
        if (
            not stat.S_ISREG(current.st_mode)
            or not os.path.samestat(initial, current)
            or current.st_size != initial.st_size
            or current.st_mtime_ns != initial.st_mtime_ns
            or current.st_ctime_ns != (self._fd_ctime if opened else initial.st_ctime_ns)
        ):
            raise OSError("Capture changed")

    def _check_path(self):
        if self._path.resolve(strict=True) != self._path:
            raise OSError("Capture moved")
        self._verify(self._path.lstat())

    @contextmanager
    def _open(self):
        self._check_path()
        flags = os.O_RDONLY
        for flag in ("O_BINARY", "O_NONBLOCK", "O_NOFOLLOW"):
            flags |= getattr(os, flag, 0)
        fd = os.open(self._path, flags)
        try:
            self._verify(os.fstat(fd), opened=True)
            stream = os.fdopen(fd, "rb")
        except BaseException:
            os.close(fd)
            raise
        with stream:
            yield stream
            self._verify(os.fstat(stream.fileno()), opened=True)
            self._check_path()

    def fresh(self):
        """Check both the path and the open descriptor before reusing cached results."""
        try:
            with self._open():
                pass
        except (OSError, RuntimeError):
            return False
        return True

    def summary(self):
        return dict(format=self._format, bytes=self._stat.st_size)

    def configuration(self, maximum):
        """Read a small operator-selected mapping once at startup, never by an RPC path."""
        try:
            with self._open() as f:
                data = f.read(maximum + 1)
            if len(data) > maximum:
                raise ValueError("Event map exceeds the configuration budget")
            return data.decode("utf-8-sig")
        except (OSError, UnicodeError, RuntimeError) as exc:
            raise ValueError("Expected a stable UTF-8 event map") from exc

    def _validate_anchor(self, anchor):
        if (
            self._format == "vcd"
            or not isinstance(anchor, tuple)
            or len(anchor) != 2
            or any(type(x) is not int for x in anchor)
            or not 0 <= anchor[0] <= self._stat.st_size
            or not 1 <= anchor[1] <= anchor[0] + 1
            or (anchor[0] > 0 and anchor[1] == 1)
        ):
            raise ValueError("Expected an internal log or JSONL row position.")

    def segment(self, byte, line, visit, unit=None):
        """Consume one bounded window from a trusted row boundary, starting at (0, 1).

        Pass byte, line and unit forward on success. A gap stops at the rejected
        row. Discard visitor results if the capture becomes stale during a read.
        """
        anchor = byte, line
        self._validate_anchor(anchor)
        if not callable(visit) or (unit is not None and not isinstance(unit, str)):
            raise ValueError("Expected a row visitor and an optional time unit.")
        cursor = {"byte": byte, "line": line, "unit": unit}
        units = set() if unit is None else {unit}
        notes = []
        confidence = {}
        try:
            with self._open() as f:
                # A successfully parsed JSON object already has an explicit closing delimiter.
                lines = _window(
                    f,
                    self._stat.st_size,
                    False,
                    notes.append,
                    True,
                    anchor,
                    cursor,
                    confidence=confidence if self._format == "log" else None,
                )
                for row in _logs(
                    lines, self._format == "jsonl", notes.append, units.add, confidence, True
                ):
                    if len(units) > 1:
                        notes.append("Mixed units. Stopped before the first conflicting row.")
                        break
                    if visit(row) is False:
                        notes.append("Record visitor stopped before the end.")
                        break
                    if cursor["unit"] is None and units:
                        cursor["unit"] = next(iter(units))
        except (OSError, RuntimeError):
            return {
                "status": "stale",
                "partial": True,
                "warnings": [_STALE],
                "byte": byte,
                "line": line,
                "eof": False,
                "unit": unit,
            }
        if confidence:
            cursor["confidence"] = confidence
        return dict(
            cursor,
            status="partial" if notes else "ok",
            partial=bool(notes),
            warnings=notes,
            eof=cursor["byte"] == self._stat.st_size,
        )

    def locate(self, anchor, target_line):
        """Resolve a previously scanned record within one trusted segment."""
        self._validate_anchor(anchor)
        if type(target_line) is not int or not 0 <= target_line - anchor[1] < _MAX_LINES:
            raise ValueError("Line outside the selected segment.")
        try:
            with self._open() as f:
                lines = _window(
                    f,
                    self._stat.st_size,
                    False,
                    lambda _: None,
                    True,
                    anchor,
                    skip=target_line - anchor[1],
                )
                found = next(lines, None)
        except (OSError, RuntimeError) as exc:
            raise OSError(_STALE) from exc
        if found is None or not found[2].strip():
            raise ValueError("No such record in the selected segment.")
        return found[1], target_line

    def query(
        self,
        terms="",
        start="",
        end="",
        limit=24,
        tail=False,
        visit=None,
        stop_on_gap=False,
        anchor=None,
        *,
        reserve_chain=True,
    ):
        """OR-match literal tokens. Bounds are inclusive. The callback gets complete log rows."""
        lo, hi = _instant(start), _instant(end)
        if lo is not None and hi is not None and hi < lo:
            raise ValueError("end precedes start")
        if type(limit) is not int or not 1 <= limit <= 64 or type(tail) is not bool:
            raise ValueError("Expected limit=1..64 and a boolean tail.")
        if not isinstance(terms, str) or len(terms) > 512 or len(terms.split()) > 16:
            raise ValueError("Use up to 16 space-separated literals and 512 characters.")
        words = terms.casefold().split()
        vcd = self._format == "vcd"
        if visit is not None and (vcd or not callable(visit)):
            raise ValueError("A row visitor requires a log or JSONL capture.")
        if anchor is not None:
            self._validate_anchor(anchor)
            if tail:
                raise ValueError("Cannot combine a row position and tail.")
        notes = {}
        units = set()
        rows = deque(maxlen=limit)
        matched = 0
        warn = notes.setdefault
        suffix_notes = []
        confidence = {}
        try:
            with self._open() as f:
                lines = _window(
                    f,
                    self._stat.st_size,
                    tail and not vcd,
                    warn,
                    stop_on_gap,
                    anchor,
                    confidence=confidence if self._format == "log" else None,
                    suffix_warn=suffix_notes.append,
                )
                if vcd:
                    records = changes(lines, warn, units.add)
                else:
                    records = _logs(
                        lines, self._format == "jsonl", warn, units.add, confidence, stop_on_gap
                    )
                for row in records:
                    if stop_on_gap and len(units) > 1:
                        break
                    if words:
                        data = row["signal"] if vcd else row["text"]
                        data = data.casefold()
                        if not any(w in data for w in words):
                            continue
                    if lo is not None or hi is not None:
                        if not row["time"]:
                            warn("Untimed records omitted from the time window.")
                            continue
                        tick = Decimal(row["time"])
                        if (lo is not None and tick < lo) or (hi is not None and tick > hi):
                            continue
                    matched += 1
                    if anchor is not None and visit is None and matched > limit:
                        # A targeted context read should not parse another 120k
                        # rows just to count matches. Predicates still visit all.
                        warn("Context page full. The match count is a lower bound.")
                        break
                    if tail or len(rows) < limit:
                        rows.append(row)
                    if visit is not None and visit(row) is False:
                        warn("Record visitor stopped before the end.")
                        break
        except (OSError, RuntimeError):
            return dict(
                self.summary(),
                status="stale",
                rows=[],
                time_unit="",
                matched=0,
                partial=True,
                truncated=False,
                warnings=[_STALE],
            )
        time_unit = next(iter(units), "ticks" if vcd else "")
        if len(units) > 1:
            time_unit = "mixed"
            warn("Mixed units. Comparisons use raw numbers without conversion.")
        reserve_path = (
            reserve_chain
            and tail
            and not vcd
            and not (terms or start or end or visit or stop_on_gap)
            and hasattr(self, "chain_rules")
        )
        page = _page(rows, tail, words, reserve_path=reserve_path)
        out = dict(
            self.summary(),
            status="found" if matched else "no_match",
            rows=page,
            time_unit=time_unit,
            matched=matched,
            partial=bool(notes or suffix_notes),
            truncated=matched > len(page) or any(row.get("clipped") for row in page),
            warnings=suffix_notes + list(notes),
        )
        if suffix_notes and not notes:
            out["tail_window_only"] = True
        if confidence:
            out["confidence"] = confidence
            out["warnings"] += confidence_notes(confidence)
        return out
