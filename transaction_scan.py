"""One bounded, process-local transaction scan per attached capture."""

from array import array
from bisect import bisect_right
from copy import deepcopy
from secrets import token_hex

from evidence import on_final_edge
from ownership import Ledger

# Keep a prefix for normal drill-down and one extra block for deep pages.
_RETAIN = 1024
_MAX_SEGMENTS = 1 << 20


def stale(capture):
    capture.transaction_scan = None
    capture.focus_search = None
    return dict(
        status="stale",
        partial=True,
        counts={},
        examples={},
        warnings=["Capture changed or is unavailable. Reopen the service."],
    )


class Scan:
    """The live ledger is the checkpoint. Uncommitted events stay on their edge."""

    def __init__(self, fmt, rules, source, slot, view):
        from transaction_trace import _Samples

        category, offset, limit = view
        ledger = Ledger(slot=slot, limit=6, category=category, offset=offset, retain=_RETAIN)
        self.stream = _Samples(ledger, fmt, rules)
        self.source = source
        self.view = view
        self.unit = None
        self.byte = 0
        self.line = 1
        self.complete = False
        self.failed = False
        self.warnings = []
        self.confidence = {}
        self.provisional_failures = {}
        self.previous = None
        self.views = {}
        # Sparse absolute positions. At most 16 MiB for both arrays combined.
        self.lines = array("Q")
        self.offsets = array("Q")
        self.ranges = []
        self.bank = None
        self.snapshot = None
        self.focus_cache = {}
        self.chain_cache = {}

    def accepts(self, slot, source, rules, view):
        return (
            self.stream.ledger.slot == slot
            and self.source == source
            and self.stream.rules == rules
            and self.stream.ledger.covers(*view, growing=self.resumable)
        )

    @property
    def resumable(self):
        return not (self.complete or self.failed)

    def cursor_for(self, view):
        # A prefix may be inspected with several different page sizes and
        # categories before choosing which one to carry to the next window.
        for token, saved in self.views.items():
            if saved == view:
                return token
        if len(self.views) >= 16:
            del self.views[next(iter(self.views))]
        token = token_hex(16)
        self.views[token] = view
        return token

    def anchor(self, line):
        if not 1 <= line < self.line:
            raise ValueError("from_line must be in the scanned transaction prefix")
        pos = bisect_right(self.lines, line) - 1
        return self.offsets[pos], self.lines[pos]

    def advance(self, capture, segments):
        from time_bank import TimeBank

        stream = self.stream
        if self.bank is None:
            self.bank = TimeBank()
        self.views.clear()
        self.focus_cache.clear()
        self.chain_cache.clear()
        capture.focus_search = None
        for _ in range(segments):
            stream.work = 0
            stream.first = None
            stream.rows = 0
            stream.mark = lambda row: self.bank.add(self, row)
            try:
                raw = capture.segment(self.byte, self.line, stream.visit, self.unit)
            finally:
                stream.mark = None
            if raw["status"] == "stale":
                return False
            self.lines.append(self.line)
            self.offsets.append(self.byte)
            self.ranges.append((stream.first, stream.time if stream.first is not None else None))
            before = self.byte
            self.byte, self.line, self.unit = raw["byte"], raw["line"], raw["unit"]
            self.warnings.extend(raw["warnings"])
            quality = raw.get("confidence", {})
            if "weak_time_fields" in quality:
                fields = self.confidence.setdefault("weak_time_fields", [])
                fields.extend(k for k in quality["weak_time_fields"] if k not in fields)
            if "unterminated" in quality and raw["eof"]:
                tail = quality["unterminated"]
                # The unparseable fragment can be the only row in this segment.
                # Retain uncertainty across a cold resume without inventing a time.
                if "time" not in tail and stream.last_timed:
                    tail["possible_time"] = stream.last_timed
                self.confidence["unterminated"] = tail
            if raw["partial"] or stream.errors or stream.ledger.stopped:
                self.failed = True
                break
            if raw["eof"]:
                # A late RETURN can make an earlier trigger the new first failure.
                # Preserve the verified counts independently of that ordering.
                tail = self.confidence.get("unterminated")
                audit = stream.ledger.checks
                baseline = audit.failures.copy() if on_final_edge(tail, None, stream.time) else None
                stream.commit()
                if baseline is not None:
                    self.provisional_failures = {
                        rule: n - baseline[rule]
                        for rule, n in audit.failures.items()
                        if n > baseline[rule]
                    }
                self.failed = stream.ledger.stopped
                self.complete = not self.failed
                break
            if self.byte <= before or len(self.lines) >= _MAX_SEGMENTS:
                self.failed = True
                self.warnings.append("Scan stopped at the segment limit or a non-advancing window.")
                break
        return True

    def progress(self, capture, cache_hit):
        info = dict(
            complete=self.complete,
            resumable=self.resumable,
            cache_hit=cache_hit,
            segments=len(self.lines),
            lines=self.line - 1,
            bytes=self.byte,
            total_bytes=capture.summary()["bytes"],
            buffered_time=self.stream.time if self.resumable and self.stream.events else None,
        )
        if self.snapshot is not None:
            info["snapshot"] = self.snapshot.copy()
        if self.confidence:
            info["confidence"] = deepcopy(self.confidence)
        return info


def resume(capture, cursor, segments, slot, rules, source, view):
    """Return (checkpoint, requested view, cache hit) or None after a stale read."""
    current = getattr(capture, "transaction_scan", None)
    if current is not None and not capture.fresh():
        return None
    if cursor is not None:
        if (
            not isinstance(cursor, str)
            or current is None
            or (cursor not in current.views and cursor != current.previous)
        ):
            raise ValueError("Expired or unknown cursor. Retry without cursor on this connection.")
        if cursor == current.previous:
            return current, current.view, True
        current.previous = cursor
        current.view = view = current.views[cursor]
    elif current is not None and current.accepts(slot, source, rules, view):
        return current, view, True
    else:
        store = getattr(capture, "store", None)
        if store and slot is None and source != "inline":
            saved = store.load(capture)
            if saved and saved.accepts(slot, source, rules, view):
                if not capture.fresh():
                    return None
                capture.transaction_scan = saved
                return saved, view, True
        current = Scan(capture.summary()["format"], rules, source, slot, view)

    # An exception during translation must never publish a half-advanced state.
    capture.transaction_scan = None
    if not current.advance(capture, segments):
        return None
    store = getattr(capture, "store", None)
    if store:
        store.save(current)
        if not capture.fresh():
            return None
    capture.transaction_scan = current
    return current, view, False


def events(capture, from_line, assertion=False, **options):
    scan = getattr(capture, "transaction_scan", None)
    if scan is None and getattr(capture, "store", None):
        scan = capture.store.load(capture)
        capture.transaction_scan = scan
    if scan is None or options.get("tail"):
        raise ValueError(
            "from_line requires a previous transaction_trace on this connection and no tail"
        )
    try:
        anchor = capture.locate(scan.anchor(from_line), from_line)
    except OSError:
        stale(capture)
        if assertion:
            return dict(
                status="stale",
                partial=True,
                counterexamples=[],
                warnings=["Capture changed. Reopen the service."],
            )
        return dict(
            capture.summary(),
            status="stale",
            rows=[],
            matched=0,
            partial=True,
            truncated=False,
            time_unit="",
            warnings=["Capture changed. Reopen the service."],
        )
    if assertion:
        from sample_check import check

        out = check(capture, anchor=anchor, **options)
    else:
        out = capture.query(anchor=anchor, **options)
    out["from_line"] = from_line
    if out["status"] == "stale":
        capture.transaction_scan = None
    return out
