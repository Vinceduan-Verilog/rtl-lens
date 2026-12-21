"""Sample order, conditional NBA checks and bounded cross-clock windows."""

import re
from collections import defaultdict
from decimal import Decimal

from clock_crossing import crossing
from evidence import confidence_notes, on_final_edge
from reset_barrier import text_barrier
from sample_check import _number
from transaction_scan import stale

# A textual bit projection is a lead only. No layout is inferred from signal names.
_MASK = re.compile(
    r"(?:^|_)(?:busy|reserved|owed|pending|occupied|allocated|complete|ready|valid|done|mask)(?:_|$)",
    re.IGNORECASE,
)
_MISSING = (
    "No linked clock samples. Follow the status register through terminal handshake, "
    "return queue, synchronization, destination update and software read in RTL. "
    "Report unsampled steps as inference. Do not invent times."
)


def _slot_bits(event, slot):
    if type(slot) is not int or not 0 <= slot < 256:
        return {}
    raw = event.get("raw", "")
    if raw.startswith("{"):
        return {}
    if len(raw) >= 320 and not raw[-1].isspace():
        raw = raw.rsplit(None, 1)[0] if len(raw.split()) > 1 else ""
    values = {}
    for token in raw.split():
        field, sep, value = token.partition("=")
        if not sep or not field.isascii() or not field.isidentifier() or len(field) > 48:
            continue
        if not _MASK.search(field):
            continue
        if field in values:
            return {}
        if value.lower().startswith(("0x", "0b")):
            width = (4 if value[1].lower() == "x" else 1) * (len(value) - 2)
            val = _number(value)
            if val is not None and slot < width:
                values[field] = (val >> slot) & 1
    return dict(list(values.items())[:6])


def edges(result):
    """Report edge coincidences. Sampling phase requires explicit instrumentation."""
    groups = defaultdict(list)
    for point in result["timeline"]:
        groups[Decimal(point["time"])].append(point)
    same_edges = []
    bits = []
    slot = result.get("transaction", {}).get("slot")
    steps = {}
    for tick in sorted(groups):
        group = groups[tick]
        actions = {e["action"]: e for e in group}
        steps.update(actions)
        if len(actions) > 1:
            same_edges.append({"time": group[0]["time"], "actions": sorted(actions)})
        for name in ("retire_with_survivor", "pick", "replay"):
            if name in actions:
                row = actions[name]
                # One raw record can carry both a retirement and a replay.
                sample = next((p for p in group if p["line"] == row["line"] and "raw" in p), row)
                projected = _slot_bits(sample, slot)
                if projected:
                    bits.append(dict(line=row["line"], time=row["time"], bits=projected))
    out = dict(
        same_edges=same_edges,
        scope="Equal times are concurrent samples in the ledger. Check RTL: an RHS sampled before NBA sees the old state even when the same edge schedules a clear.",
    )
    if bits:
        out.update(
            slot=slot,
            possible_mask_bits=bits,
            verify="Bit projections of named numeric fields only. Check array layout, read/write enables and same-edge update priority in RTL.",
        )
    transform = steps.get("transform")
    report = steps.get("report")
    if transform and report:
        phase = {
            "transform_sample": transform["time"],
            "report_sample": report["time"],
            "phase": "unconfirmed",
            "check": "Check if the transform guard schedules the latch by NBA on that edge. The report sample alone cannot date the update.",
        }
        sampled = result.get("clock_crossing", {})
        if sampled.get("status") == "complete" and sampled.get("anchored"):
            post = sampled["events"]["source_post"]
            phase.update(
                phase="source_post_sampled",
                source_post=post["time"],
                line=post["line"],
                check="Compare pre/post observations. A later capture or poll can observe an earlier update. Verify the assignment in RTL.",
            )
        out["report"] = phase
    return out


class ClockWindow:
    """Bound the extra retained input independently of the ownership ledger."""

    def __init__(self):
        self.rows = []
        self.size = 0
        self.limited = False
        self.cut = False

    def add(self, row, rules=None):
        if self.limited:
            return
        if "CDC_" not in row["text"]:
            if rules:
                from transaction_selfcheck import _barrier

                try:
                    blocked = _barrier(row["text"], False, rules)
                except (ValueError, RecursionError):
                    blocked = True
            else:
                blocked = text_barrier(row["text"])
            if not blocked:
                return
            row = dict(row, barrier="reset")
        self.size += len(row["text"].encode("utf8"))
        if len(self.rows) >= 512 or self.size > 524288:
            self.limited = True
        else:
            self.rows.append(row)

    def evaluate(self, transform=None, cut=False, tail=None):
        """Require exactly one explicit transform reference before claiming a link."""
        if self.limited:
            return dict(status="partial", gaps=["Clock sample budget exceeded."], anchored=False)
        options = {}
        if transform is not None:
            starts = []
            for row in self.rows:
                tokens = row["text"].split()
                if len(tokens) < 2 or tokens[1] != "CDC_SOURCE" or "sample=pre" not in tokens:
                    continue
                if "anchor=" + str(transform["line"]) in tokens:
                    starts.append(dict(token.split("=", 1) for token in tokens[2:] if "=" in token))
            if len(starts) != 1 or not starts[0].get("link") or not starts[0].get("txn"):
                return dict(
                    status="partial",
                    anchored=False,
                    gaps=["Need one CDC_SOURCE pre with the transform line as anchor."],
                )
            options = {key: starts[0][key] for key in ("link", "txn")}
        clocks = crossing(self.rows, **options)
        if transform is not None and not (
            clocks.get("anchor") == transform["line"]
            and clocks.get("source_time")
            and Decimal(clocks["source_time"]) == Decimal(transform["time"])
        ):
            return dict(
                status="partial",
                anchored=False,
                gaps=["Clock source did not match the transform line and time."],
            )
        if cut:
            clocks.pop("outcome", None)
            clocks["status"] = "partial"
            clocks["gaps"].append("Window ended before the capture was exhausted.")
        if any(r.get("unterminated") or on_final_edge(tail, r["line"], r["time"]) for r in self.rows):
            clocks.pop("outcome", None)
            clocks["status"] = "partial"
            clocks["gaps"].append("Verify the unterminated final CDC sample.")
        clocks["anchored"] = transform is not None
        return clocks

    def bind(self, result, cut):
        if not self.rows and not self.limited:
            return
        transform = next((e for e in result["timeline"] if e["action"] == "transform"), None)
        if transform is not None:
            tail = result["scan"].get("confidence", {}).get("unterminated")
            result["clock_crossing"] = self.evaluate(transform, cut, tail)


def neighbors(ledger, result):
    """Bounded examples around one handoff. Never match requests by ID alone."""
    events = ledger.examples.get("retire_with_survivor", ())
    previous = result.get("release_context", {}).get("released", {})
    tx = result["transaction"]
    retired = tx.get("retire", {})
    extra = {}
    for row in events:
        if row.get("releases", 1) != 1 or row.get("survivors") != 1:
            continue
        old = row["owner"]
        live = row["survivor"]
        if previous and all(
            previous.get(k) == live.get(k) for k in ("slot", "stream", "id", "accept")
        ):
            extra["prior_release"] = {
                "slot": row["slot"],
                "time": row["time"],
                "line": row["line"],
                "retiring_accept": old["accept"],
                "still_live_accept": live["accept"],
                "still_live_addr": live.get("addr"),
            }
        # The first beat alone suffices only if it was also the last.
        replay = old.get("replay", {})
        returned = old.get("return", {})
        later = live.get("return", {})
        if (
            retired
            and replay
            and returned
            and later
            and returned.get("last") == replay.get("last") == 1
            and Decimal(replay["time"]) == Decimal(retired["time"])
            and Decimal(returned["time"]) < Decimal(replay["time"])
            and Decimal(live["accept"]["time"]) < Decimal(replay["time"]) < Decimal(later["time"])
        ):
            extra.setdefault(
                "independent_replay",
                dict(
                    slot=row["slot"],
                    time=replay["time"],
                    line=replay["line"],
                    accept_line=old["accept"]["line"],
                    returned=returned["time"],
                    other_accept_line=live["accept"]["line"],
                    other_return=later["time"],
                    check="A response was already paired to this replay. Another owner still awaited a response on this slot. Check request identity before using a slot-wide pending bit.",
                ),
            )
        if len(extra) == 2:
            break
    return extra


def enrich(result):
    if result.get("status") != "found":
        return
    from transaction_lifecycle import lifecycle

    # Preserve the raw provisional samples in the timeline for inspection.
    # Timing and ownership claims must only draw on the verified prefix.
    confirmed = dict(result, timeline=[r for r in result["timeline"] if not r.get("provisional")])
    result["ownership_lifecycle"] = lifecycle(confirmed)
    result["ownership_lifecycle"].update(result.pop("adjacent_handoffs", {}))
    result["edge_semantics"] = edges(confirmed)
    result.setdefault("clock_crossing", dict(status="unobserved", anchored=False, gaps=[_MISSING]))


def _source_boundary(capture, scan, source):
    """Look behind a requested source for resets printed first on that edge."""
    from transaction_selfcheck import _barrier

    line = source["line"]
    if line == 1 or not source.get("time"):
        return False
    start = max(line - 128, 1)
    tick = Decimal(source["time"])
    links = {w for w in source["text"].split() if w.startswith("link=")}
    blocked = False

    def visit(row):
        nonlocal blocked
        if row["line"] >= line:
            return False
        if not row.get("time") or Decimal(row["time"]) != tick:
            return
        text = row["text"]
        if row["line"] == start and start > 1:
            blocked = True
            return False
        if "CDC_" in text:
            other = [w for w in text.split() if w.startswith("link=")]
            if len(other) == len(links) == 1 and other[0] not in links:
                return
        if _barrier(text, False, scan.stream.rules):
            blocked = True
            return False

    try:
        pos = capture.locate(scan.anchor(start), start)
        prefix = capture.segment(*pos, visit, scan.unit)
    except (ValueError, RecursionError):
        return True
    if prefix["status"] == "stale":
        raise OSError("Stale capture")
    return blocked or prefix["line"] < line


def standalone(capture, source, line):
    """Use a scanned physical CDC_SOURCE line when there is no replay anomaly."""
    if capture.summary()["format"] != "log":
        raise ValueError("clock_line requires a sampled text log.")
    scan = capture.transaction_scan
    clock = ClockWindow()
    first = []

    def visit(row):
        if not first:
            first.append(row)
        if row["line"] >= line + 4096 or row["line"] >= scan.line:
            return False
        clock.add(row, scan.stream.rules)
        if clock.limited:
            return False

    try:
        pos = capture.locate(scan.anchor(line), line)
        chunk = capture.segment(*pos, visit, scan.unit)
        blocked = bool(first) and _source_boundary(capture, scan, first[0])
    except OSError:
        return dict(stale(capture), timeline=[])
    if chunk["status"] == "stale" or not capture.fresh():
        return dict(stale(capture), timeline=[])
    words = first[0]["text"].split() if first else []
    if len(words) < 2 or words[1] != "CDC_SOURCE" or "sample=pre" not in words:
        raise ValueError("clock_line must point to a CDC_SOURCE pre row.")
    tail = chunk.get("confidence", {}).get("unterminated")
    c = clock.evaluate(cut=chunk["partial"] or not chunk["eof"], tail=tail)
    if blocked:
        c.pop("outcome", None)
        c["status"] = "partial"
        c["gaps"].append("Cannot exclude a reset before the source sample on this edge.")
    out = dict(
        status=c["status"],
        timeline=[],
        partial=c["status"] != "complete" or "unterminated" in chunk.get("confidence", {}),
        clock_crossing=c,
        time_unit=scan.unit or "",
        scan=source["scan"],
        scope="Standalone clock window starting at the requested source line. No upstream replay attributed.",
    )
    if chunk.get("confidence"):
        out["warnings"] = confidence_notes(chunk["confidence"])
    return out
