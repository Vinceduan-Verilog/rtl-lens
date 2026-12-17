"""Bounded queries on a single, explicitly selected simulation capture."""

import json
import os
import re
import stat
from collections import deque
from decimal import Decimal
from pathlib import Path

from evidence_vcd import changes

_MAX_BYTES = 8 * 1024 * 1024
_MAX_LINES = 120000
_MAX_LINE = 8192
_MAX_OUTPUT = 10500
_NUMBER = r"[0-9]{1,32}(?:\.[0-9]{1,18})?"
_UNITS = ("ns", "ps", "us", "fs", "ms", "s")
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
            m = _JSON_TIME.fullmatch(value) if isinstance(value, str) else None
            yield field.lower(), m[1] if m else None, (m[2] or "").lower() if m else ""


def _timestamp(text, is_json):
    # Single-letter s and short t/ts are also common signal names. Prefer
    # explicit markers regardless of field order in logs and JSON objects.
    best = 0
    chosen, unit = "", ""
    conflict = False
    for field, value, suffix in _labels(text, is_json):
        rank = 3 if suffix else {"s": 1, "t": 2, "ts": 2}.get(field, 3)
        if rank < best:
            continue
        if rank > best:
            best, chosen, unit, conflict = rank, "", "", False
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
    if conflict:
        raise _AmbiguousTime
    return chosen, unit


def _window(f, size, log_tail, warn, stop_on_gap=False):
    """A partial suffix has exact byte positions but unknown absolute line numbers."""
    offset = max(0, size - _MAX_BYTES) if log_tail else 0
    if offset:
        f.seek(offset - 1)
        boundary = f.read(1) == b"\n"
    else:
        boundary = True
    data = f.read(min(size, _MAX_BYTES))
    if len(data) != min(size, _MAX_BYTES):
        raise OSError("Short read")
    start, end = 0, len(data)
    number = 1
    if offset:
        number = None
        warn("Only the final byte window was scanned. Use byte offsets for positions.")
        if not boundary:
            start = data.find(b"\n") + 1 or end
    elif end < size:
        end = data.rfind(b"\n") + 1
        warn("Only the initial byte window was scanned. Later events may be missing.")
    if log_tail:
        count = data.count(b"\n", start, end) + int(end > start and data[end - 1] != 10)
        if count > _MAX_LINES:
            warn("Only the final line window was scanned.")
            pos = end
            for _ in range(_MAX_LINES):
                pos = data.rfind(b"\n", start, pos - 1) + 1
            start = pos
            if number is not None:
                number += count - _MAX_LINES
    for _ in range(_MAX_LINES):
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
        yield number, offset + start, text
        start = stop + 1
        if number is not None:
            number += 1
    if start < end:
        warn("Line budget exhausted. Later events may be missing.")


def _logs(lines, is_json, warn, unit, stop_on_gap=False):
    for line, byte, text in lines:
        if text is None or not text.strip():
            continue
        try:
            time, suffix = _timestamp(text, is_json)
        except _AmbiguousTime:
            warn("Conflicting or invalid time markers. Affected rows have no timestamp.")
            if stop_on_gap:
                return
            time, suffix = "", ""
        except (ValueError, RecursionError):
            warn("Malformed JSON record skipped.")
            if stop_on_gap:
                return
            continue
        if time:
            unit(suffix)
        yield dict(line=line, byte=byte, time=time, text=text)


def _page(rows, tail, words):
    """Keep a contiguous prefix or suffix, including any clipped-row markers."""
    page = []
    room = _MAX_OUTPUT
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
                self._verify(os.fstat(f.fileno()), opened=True)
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

    def _open(self):
        self._check_path()
        flags = os.O_RDONLY
        for flag in ("O_BINARY", "O_NONBLOCK", "O_NOFOLLOW"):
            flags |= getattr(os, flag, 0)
        fd = os.open(self._path, flags)
        try:
            self._verify(os.fstat(fd), opened=True)
            return os.fdopen(fd, "rb")
        except BaseException:
            os.close(fd)
            raise

    def summary(self):
        return dict(format=self._format, bytes=self._stat.st_size)

    def configuration(self, maximum):
        """Read a small operator-selected mapping once at startup, never by an RPC path."""
        try:
            with self._open() as f:
                data = f.read(maximum + 1)
                self._verify(os.fstat(f.fileno()), opened=True)
                self._check_path()
            if len(data) > maximum:
                raise ValueError("Event map exceeds the configuration budget")
            return data.decode("utf-8-sig")
        except (OSError, UnicodeError, RuntimeError) as exc:
            raise ValueError("Expected a stable UTF-8 event map") from exc

    def query(
        self, terms="", start="", end="", limit=24, tail=False, visit=None, stop_on_gap=False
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
        notes = {}
        units = set()
        rows = deque(maxlen=limit)
        matched = 0
        warn = notes.setdefault
        try:
            with self._open() as f:
                lines = _window(f, self._stat.st_size, tail and not vcd, warn, stop_on_gap)
                if vcd:
                    records = changes(lines, warn, units.add)
                else:
                    records = _logs(lines, self._format == "jsonl", warn, units.add, stop_on_gap)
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
                    if tail or len(rows) < limit:
                        rows.append(row)
                    if visit is not None and visit(row) is False:
                        warn("Record visitor stopped before the end.")
                        break
                self._verify(os.fstat(f.fileno()), opened=True)
                self._check_path()
        except (OSError, RuntimeError):
            return dict(
                self.summary(),
                status="stale",
                rows=[],
                time_unit="",
                matched=0,
                partial=True,
                truncated=False,
                warnings=["Capture changed or is unavailable. Reopen the service."],
            )
        time_unit = next(iter(units), "ticks" if vcd else "")
        if len(units) > 1:
            time_unit = "mixed"
            warn("Mixed units. Comparisons use raw numbers without conversion.")
        page = _page(rows, tail, words)
        return dict(
            self.summary(),
            status="found" if matched else "no_match",
            rows=page,
            time_unit=time_unit,
            matched=matched,
            partial=bool(notes),
            truncated=matched > len(page) or any(row.get("clipped") for row in page),
            warnings=list(notes),
        )
