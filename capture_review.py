"""Small, bounded observations separate from static checker and transaction verdicts."""

import json
import re
from collections import deque
from decimal import Decimal

from debug_log import parse
from reset_barrier import plausible, text_barrier
from sampled_cdc import summarize

# An unfiltered tail is a single existing evidence scan. On a debug request
# without a log page, only read an explicitly attached small closed text file.
_AUTO_BYTES = 256 * 1024
_SEVERITY = re.compile(
    r"^\s*(?:#\s*)?(?:\*\*\s*)?(?:@\s*\d+(?:\.\d+)?\s*(?:[fpnum]?s)?\s+)?"
    r"(?:(?:time|[fpnum]?s)=[0-9.]+\s+)?"
    r"(UVM_FATAL|UVM_ERROR|FATAL|ERROR)\s*(?::|\s|\Z)",
    re.IGNORECASE,
)
_COUNT = re.compile(r"^\s*#?\s*UVM_(?:FATAL|ERROR)\s*:\s*\d+\s*$", re.IGNORECASE)


_DETAIL = re.compile(
    r"^\s*(?:#\s*)?Time:\s*[0-9.]+\s*(?:[fpnum]?s)?\s+Scope:\s*([\w.$\[\]:]+)\s*$", re.IGNORECASE
)


def _marker(row, fatal_only=False):
    text = row["text"][:4096]
    match = _SEVERITY.match(text)
    if not match or (fatal_only and not match[1].upper().endswith("FATAL")):
        return None
    if _COUNT.fullmatch(text):
        return None
    out = {"severity": match[1].upper(), "line": row["line"], "byte": row["byte"]}
    if row.get("time") and not row.get("weak_time_field"):
        out["time"] = row["time"]
    locations = parse(text)["locations"]
    if locations:
        out["reported"] = locations[0]
    if row.get("unterminated"):
        out["provisional"] = True
    return out


def _same(a, b):
    return a == b or Decimal(a) == Decimal(b)


class _Boundary:
    """Keep one timestamp group and at most one distinct sample, even for long runs."""

    def __init__(self):
        self.time = self.text = None
        self.uncertain = self.closed = False

    def add(self, row, *, suffix=False):
        if self.closed:
            return
        time, text = row.get("time"), row["text"]
        bad = (
            row.get("clipped") or row.get("truncated") or row.get("unterminated")
            or row.get("weak_time_field")
        )
        if not time:
            if bad or (plausible(text) and (text.lstrip().startswith("{") or text_barrier(text))):
                if suffix and self.time:
                    self.text = None
                else:
                    self.uncertain = True
            return
        if self.time is None or not _same(self.time, time):
            if suffix and (self.time is not None or self.uncertain):
                self.closed = True
                return
            self.time, self.text = time, text if not self.uncertain else None
        if bad or self.uncertain or text != self.text:
            self.text = None
        self.uncertain = False

    def affected(self, rows, reverse=False):
        if not self.time and not self.uncertain:
            return None
        ordered = reversed(rows) if reverse else rows
        edge = next((r["time"] for r in ordered if r.get("time")), None)
        if self.uncertain:
            return edge
        if edge and _same(self.time, edge):
            for row in rows:
                if row.get("time") and _same(row["time"], edge) and row["text"] != self.text:
                    return edge
        return None


class Window:
    def __init__(self):
        self.rows = deque(maxlen=512)
        self.before = _Boundary()
        self.after = _Boundary()
        self.first = None
        self.fatal = None
        self.seen = 0

    def exclude(self, row):
        """A focus interval is contiguous. Record the adjoining excluded groups."""
        if self.rows:
            self.after.add(row, suffix=True)
        else:
            self.before.add(row)

    def boundary_ticks(self):
        edges = (self.before.affected(self.rows), self.after.affected(self.rows, reverse=True))
        return list(dict.fromkeys(t for t in edges if t))

    def trusted_rows(self):
        edges = self.boundary_ticks()
        if not edges:
            return list(self.rows)
        result = []
        for row in self.rows:
            if row.get("time") and any(_same(row["time"], t) for t in edges):
                row = dict(row, clipped=True)
            result.append(row)
        return result

    def visit(self, row):
        if len(self.rows) == self.rows.maxlen:
            self.before.add(self.rows[0])
        self.rows.append(row)
        self.seen += 1
        last = self.fatal or self.first
        if (
            last
            and last["line"]
            and row["line"] == last["line"] + 1
            and "time" not in last
            and row.get("time")
            and not row.get("unterminated")
            and not row.get("weak_time_field")
        ):
            detail = _DETAIL.fullmatch(row["text"][:512]) if len(row["text"]) <= 512 else None
            if detail:
                last.update(time=row["time"], scope=detail[1][:128], detail_line=row["line"])
        if not self.fatal:
            # Still inspect every severity until the first FATAL. Resolve source
            # locations only for the two reports that can reach the response.
            marker = _marker(row, fatal_only=self.first is not None)
            if marker:
                self.first = self.first or marker
                if marker["severity"].endswith("FATAL"):
                    self.fatal = marker

    def packet(self, page):
        if not self.rows or page.get("status") == "stale":
            return {}
        out = {}
        if self.first:
            out["first_report_in_window"] = self.first
        if self.fatal:
            out["fatal_in_window"] = self.fatal
        if (not page["partial"] or page.get("tail_window_only")) and page["time_unit"] != "mixed":
            path = summarize(self.trusted_rows(), prefix_missing=bool(page.get("tail_window_only")))
            if path and (not page["partial"] or path.get("status") == "partial"):
                out["sampled_cdc"] = path
        tail = page.get("confidence", {}).get("unterminated")
        if tail:
            out["unterminated"] = tail
        boundary = self.boundary_ticks()
        if not out and not boundary:
            return {}
        out["window"] = {
            "scanned": self.seen,
            "cdc_rows": len(self.rows),
            "partial": bool(page["partial"] or boundary),
            "time_unit": page["time_unit"],
        }
        if boundary:
            out["window"]["clipped_ticks"] = boundary
        out["verify"] = (
            "Raw severity markers are reports, not proof of termination. Check the guard, "
            "build and timestamp. Do not infer a later check ran."
            if self.fatal
            else "No fatal marker seen in this window. Compare the last accepted transfer "
            "with its testbench guard. Distinguish the first possible stop from later effects."
        )
        if tail:
            out["verify"] += " The last record is provisional. Verify its fields independently."
        return out


def eligible(capture):
    return (
        capture is not None
        and not hasattr(capture, "chain_rules")
        and not hasattr(capture, "event_rules")
        and capture.summary()["format"] == "log"
    )


def preview(capture):
    if not eligible(capture) or capture.summary()["bytes"] > _AUTO_BYTES:
        return {}
    window = Window()
    page = capture.query(tail=True, limit=1, visit=window.visit)
    if page["status"] == "stale":
        return {"status": "stale", "verify": "Capture changed. Reopen the service."}
    return window.packet(page)


def attach(out, packet, maximum):
    """Use spare response space only. Never displace primary rows or contradict freshness."""
    if not packet or out.get("status") == "stale":
        return
    if packet.get("status") == "stale":
        # A debug preview and the static source checks have separate scopes.
        if "capture" in out:
            out["capture"] = {"status": "stale", "next": "Capture changed. Reopen the service."}
        return
    copy = dict(packet)
    if (
        copy.get("fatal_in_window") == copy.get("first_report_in_window")
        and "fatal_in_window" in copy
    ):
        optional = ["first_report_in_window"]
    else:
        optional = []
    # A smaller packet may omit an entire path, never its coverage or caveats.
    for key in (*optional, "sampled_cdc", None):
        if not copy:
            return
        candidate = dict(out, capture_review=copy)
        if (
            len(json.dumps(candidate, ensure_ascii=False, separators=(",", ":")).encode())
            <= maximum
        ):
            out["capture_review"] = copy
            return
        if key:
            copy.pop(key, None)
            if not any(
                k in copy
                for k in (
                    "first_report_in_window",
                    "fatal_in_window",
                    "unterminated",
                    "sampled_cdc",
                )
            ):
                return
