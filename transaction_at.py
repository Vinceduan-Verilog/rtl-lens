"""Read a time neighborhood on a disposable ledger. Never seek the live scanner."""

from decimal import Decimal
from copy import deepcopy
from secrets import token_hex

from evidence import confidence_notes
from transaction_focus import Focus
from transaction_scan import Scan, stale
from transaction_trace import flag_witness, mark_candidates, trace


def _stale(capture):
    capture.focus_search = None
    return dict(stale(capture), candidates=[])


def _continuation(args, scan, cursor, phase):
    return dict(
        status=phase,
        partial=True,
        scan=scan,
        candidates=[],
        next_call=dict(name="transaction_at", arguments=dict(args, cursor=cursor)),
    )


class _Search:
    def __init__(self, capture, scan, focus, args):
        self.args = args
        self.cursor = None
        self.focus = focus
        self.source = scan
        self.prefix = scan.line
        checkpoint, self.stop = scan.bank.around(focus.target)
        self.indexed = checkpoint is not None
        if checkpoint is None:
            checkpoint = Scan(
                capture.summary()["format"], scan.stream.rules, scan.source, None, (None, 0, 1)
            )
        if checkpoint.stream.rules != scan.stream.rules or checkpoint.source != scan.source:
            raise ValueError("Incompatible time checkpoint")
        self.stream = checkpoint.stream
        self.stream.ledger.observer = focus
        self.byte, self.line = checkpoint.byte, checkpoint.line
        self.start = self.line
        self.unit = scan.unit
        self.windows = 0
        self.done = False
        self.warning = None

    def visit(self, row):
        if row["line"] >= self.prefix:
            self.done = True
            return False
        if self.stop is not None and row["line"] >= self.stop:
            # The next checkpoint is on a mapped row. Close the preceding
            # edge only if this is a later tick. Never split simultaneous rows.
            if self.stream.tick is not None and Decimal(row["time"]) > self.stream.tick:
                self.stream.commit()
            self.done = True
            return False
        return self.stream.visit(row)

    def run(self, capture):
        for _ in range(4):
            self.stream.work = 0
            raw = capture.segment(self.byte, self.line, self.visit, self.unit)
            if raw["status"] == "stale":
                return False
            self.windows += 1
            self.byte, self.line = raw["byte"], raw["line"]
            if self.done:
                break
            if raw["partial"]:
                self.warning = "Replay stopped at a gap in the selected neighborhood."
                self.done = True
                break
            if self.line >= self.prefix or raw["eof"]:
                if self.source.complete:
                    self.stream.commit()
                self.done = True
                break
        return True

    def result(self, progress):
        scan = self.source
        out = self.focus.result()
        mark_candidates(out["candidates"], scan.confidence)
        if "witness" in out:
            flag_witness(out["witness"], scan.confidence)
        low = next((a for a, b in scan.ranges if a is not None), None)
        high = scan.stream.time
        relation = "in_range"
        if low is None:
            relation = "no_events"
        elif self.focus.target < Decimal(low):
            relation = "before_first"
        elif self.focus.target > Decimal(high):
            relation = "after_last"
        warnings = (
            confidence_notes(scan.confidence, include_weak=scan.failed)
            + scan.warnings
            + scan.stream.errors
        )
        if self.warning:
            warnings.append(self.warning)
        if scan.stream.ledger.issues or scan.stream.unknown:
            warnings.append(
                "The indexed prefix has issues or unknown fields. Inspect transaction_trace."
            )
        if not scan.complete:
            warnings.append(
                "Only the indexed prefix is available. Later responses may change a verdict."
            )
        if relation != "in_range":
            warnings.append(
                "Time is outside the mapped event range. Check capture coverage and units."
            )
        out.update(
            status="found" if out["candidates"] else "no_match",
            partial=bool(warnings or self.stream.ledger.stopped),
            time=self.args["time"],
            time_unit=scan.unit or "",
            slot=self.args.get("slot"),
            range=relation,
            scan=progress,
            window=dict(
                from_line=self.start,
                through_line=self.line - 1,
                through=self.stream.committed,
                checkpoint=self.indexed,
                windows=self.windows,
                cache_hit=False,
            ),
            warnings=warnings,
            scope="Candidates in a bounded neighborhood, ranked by observed problem type and time. "
            "A later response can confirm an earlier replay. Check the consumer and sampled data. "
            "Proximity alone does not establish causality.",
        )
        return out


def lookup(capture, time, slot=None, limit=4, segments=1, cursor=None):
    focus = Focus(time, slot, limit)
    if capture.summary()["format"] == "vcd":
        raise ValueError("Time lookup requires sampled text or JSONL")
    if type(segments) is not int or not 1 <= segments <= 8:
        raise ValueError("Use segments=1..8")
    params = dict(time=time, limit=limit, segments=segments)
    key = time, slot, limit
    if slot is not None:
        params["slot"] = slot
    scan = getattr(capture, "transaction_scan", None)
    search = getattr(capture, "focus_search", None)
    if not capture.fresh():
        return _stale(capture)
    if cursor is not None and search and cursor == search.cursor:
        if scan is not search.source or scan.line != search.prefix or params != search.args:
            raise ValueError("Time search changed. Repeat transaction_at without a cursor.")
        progress = scan.progress(capture, True)
    else:
        if cursor is not None or scan is None:
            data = trace(capture, segments=segments, cursor=cursor)
            if data["status"] == "stale":
                return _stale(capture)
            scan = capture.transaction_scan
            progress = data["scan"]
        else:
            progress = scan.progress(capture, True)
        if key in scan.focus_cache:
            result = deepcopy(scan.focus_cache[key])
            result["scan"] = progress
            result["window"]["cache_hit"] = True
            return result
        if scan.resumable and (
            scan.stream.committed is None or Decimal(scan.stream.committed) < focus.target
        ):
            return _continuation(params, progress, scan.cursor_for((None, 0, 1)), "indexing")
        search = _Search(capture, scan, focus, params)
    if not search.run(capture):
        return _stale(capture)
    if not search.done:
        search.cursor = token_hex(16)
        capture.focus_search = search
        return _continuation(params, progress, search.cursor, "seeking")
    capture.focus_search = None
    result = search.result(progress)
    if len(scan.focus_cache) >= 8:
        del scan.focus_cache[next(iter(scan.focus_cache))]
    scan.focus_cache[key] = deepcopy(result)
    return result
