"""Page a physical beat table while checking hidden peers in the same tail scan."""

from collections import deque
from decimal import Decimal

import event_beats
import evidence
import reset_barrier
import reverse_transaction as rev

_MAX_ROWS = 512
_SCOPE = ("Untrusted excerpts in physical order. " + event_beats.SCOPE
          + " Verify RTL and ownership. For check:* use trace_events(lines=[...]) alone. "
          "Follow next_call for earlier matches in this bounded tail.")


class _Window:
    """Hold selected rows and a bounded group at each selected timestamp.

    Do not give the capture the display filters. A line hidden by terms, time,
    pagination or a sparse selection can still contradict a selected gate.
    """

    def __init__(self, args):
        self.lo = evidence._instant(args.get("start", ""))
        self.hi = evidence._instant(args.get("end", ""))
        if self.lo is not None and self.hi is not None and self.hi < self.lo:
            raise ValueError("end precedes start")
        words = args.get("terms", "")
        if not isinstance(words, str) or len(words) > 512 or len(words.split()) > 16:
            raise ValueError("Use up to 16 space-separated literals and 512 characters.")
        self.terms = words.casefold().split()
        self.before = args.get("before_line", 2**53)
        self.wanted = set(args.get("lines", ()))
        self.selected = deque(maxlen=args.get("limit", _MAX_ROWS))
        self.matched = 0
        self.first_line = self.first_tick = self.tick = None
        self.peers = []
        self.problem = ""
        self.untimed = False

    def visit(self, row):
        n = row["line"]
        if self.first_line is None:
            self.first_line = n
        tick = Decimal(row["time"]) if row["time"] else None
        if tick is not None:
            if self.first_tick is None:
                self.first_tick = tick
            if self.tick is not None and tick < self.tick:
                self.problem = "time_order"
            if tick != self.tick:
                self.tick = tick
                self.peers = []
            if len(self.peers) <= event_beats.MAX_PEERS:
                self.peers.append(row)
        else:
            words = row["text"].lower()
            if reset_barrier.text_barrier(words) or any(k in words for k in rev._CANCEL):
                self.problem = "untimed_guard"
        if n is None or n >= self.before or (self.wanted and n not in self.wanted):
            return
        if self.terms:
            text = row["text"].casefold()
            if not any(word in text for word in self.terms):
                return
        if self.lo is not None or self.hi is not None:
            if tick is None:
                self.untimed = True
                return
            if (self.lo is not None and tick < self.lo) or (self.hi is not None and tick > self.hi):
                return
        self.matched += 1
        self.selected.append((row, self.peers if tick is not None else []))

    def render(self, page, split, coordinates):
        confidence = page.get("confidence", {}).get("unterminated", {})
        last = confidence.get("possible_time")
        provisional = Decimal(last) if last else None
        if page["partial"] and not page.get("tail_window_only"):
            self.problem = "partial"
        # Only one simultaneous group needs decoded fields at a time. A
        # sparse filter may span hundreds of ticks with many hidden peers.
        visible = {r["line"] for r, _ in self.selected}
        result = []
        previous = None
        for row, peers in self.selected:
            n = row["line"]
            if not peers or len(peers) > event_beats.MAX_PEERS or self.problem:
                reason = self.problem or ("crowded" if peers else "untimed")
                result.append((n, f"L{n}@{row['time'] or '?'} check:{reason}"))
                continue
            if peers is not previous:
                previous = peers
                invalid = {}
                tick = Decimal(row["time"])
                for peer in peers:
                    line = peer["line"]
                    if peer.get("unterminated") or tick == provisional:
                        invalid[line] = "unterminated"
                    elif page.get("tail_window_only") and tick == self.first_tick:
                        invalid[line] = "tail_boundary"
                    elif not split(peer, page["time_unit"]):
                        invalid[line] = "raw"
                group = event_beats.project(peers, {}, invalid, visible=visible,
                                            coordinates=coordinates)
                projected = {line: text for line, _, text in group}
            result.append((n, projected[n]))
        return result

    def annotate(self, page, lines):
        if self.wanted:
            missing = self.wanted - set(lines)
            if page["partial"]:
                unknown = {n for n in missing if not page.get("tail_window_only")
                           or self.first_line is None or n < self.first_line}
                if unknown:
                    page["unavailable_lines"] = sorted(unknown)
                    missing -= unknown
            page["missing_lines"] = sorted(missing)
        if self.untimed:
            page.update(partial=True)
            page["warnings"].append("Untimed records omitted from the time window.")
        page.update(status="found" if self.matched else "no_match", matched=self.matched,
                    view="beats", scope=_SCOPE)


def _packet(page, args, rows, room):
    """Never shorten a token. The next page ends just before this page."""
    def metadata(count):
        omitted = page["matched"] - count
        out = dict(page, returned=count, omitted=omitted, truncated=bool(omitted), rows=[])
        if omitted and count:
            if "lines" in args:
                out["omitted_lines"] = [n for n, _ in rows[:-count]]
                more = dict(args, lines=out["omitted_lines"])
            else:
                more = dict(args, before_line=rows[-count][0])
            out["next_call"] = dict(name="trace_events", arguments=more)
        return out

    # The final page has no continuation, which can be longer than a row.
    complete = metadata(len(rows))
    complete["rows"] = [text for _, text in rows]
    if event_beats._size(complete) <= room:
        return complete
    best, used = None, -1
    for count, (_, text) in enumerate(reversed(rows), 1):
        used += event_beats._size(text) + 1
        candidate = metadata(count)
        if used + event_beats._size(candidate) > room:
            break
        best = candidate
    if not best:
        raise ValueError("Insufficient beat table budget. Request a shorter range or raw lines.")
    best["rows"] = [text for _, text in rows[-best["returned"]:]]
    return best


def query(capture, args, maximum, split):
    selection = _Window(args)
    page = capture.query(tail=True, limit=1, visit=selection.visit)
    if page["status"] == "stale":
        return page
    coordinates = {}
    rows = selection.render(page, split, coordinates)
    selection.annotate(page, [line for line, _ in rows])
    room = maximum - 128
    packet = _packet(page, args, rows, room)
    start = len(rows) - packet["returned"]
    event_beats.attach_times(packet, coordinates, (n for n, _ in rows[start:]), room)
    return packet
