"""Edge-based transaction accounting, independent of the observed busy mask."""

from collections import Counter, OrderedDict, defaultdict, deque
from copy import deepcopy

from transaction_assertions import Checks

CATEGORIES = (
    "pick_risk",
    "pick_busy",
    "pick_clear",
    "pick_unknown",
    "pick_released",
    "pick_pending",
    "retire_with_survivor",
    "overlap",
    "overlap_same_id",
    "overlap_other_id",
    "overlap_mixed_id",
    "replay_early",
    "replay_unconfirmed",
    "replay_same_edge",
    "replay_mismatch",
)

_KEYS = {
    "pick": ("slot",),
    "accept": ("id", "stream", "slot"),
    "return": ("id",),
    "replay": ("stream",),
    "retire": ("stream",),
}
_MAX = 16384


def _point(event):
    return {"time": event["time"], "line": event["line"]}


def _beat(event, number):
    point = dict(_point(event), beat=number, last=event.get("last", 1))
    if "data" in event:
        point["data"] = hex(event["data"])
    return point


def _pop(table, key):
    item = table[key].popleft()
    if not table[key]:
        del table[key]
    return item


class _Request:
    """Only compact records, never queue nodes or beat buffers, escape to examples."""

    def __init__(self, event, pick):
        self.slot, self.stream, self.id = event["slot"], event["stream"], event["id"]
        self.record = {
            "slot": self.slot,
            "stream": self.stream,
            "id": self.id,
            "accept": _point(event),
        }
        if pick:
            self.record["pick"] = pick
        if "addr" in event:
            self.record["addr"] = hex(event["addr"])
        self.returned = self.replayed = 0
        self.done = False
        # Whichever side leads stores its unmatched suffix, in beat order.
        self.waiting = deque()


class Ledger:
    """Consume complete edges in increasing time order.

    Returns follow full-ID order. Replay and retirement each follow stream
    order, with independent heads. A return never removes a local owner.
    Only counts and examples are slot-filtered. Issues are always global.

    A request record retains the first return and replay. Beat examples
    include the exact replay and matched return. Confirmed early replays
    and mismatches are paged in detection order, which may differ from
    replay order when responses arrive out of order.
    """

    # Only attached to a local replay. Keep normal checkpoints observer-free.
    observer = None

    def __init__(self, slot=None, limit=4, category=None, offset=0, retain=0):
        if category is not None and category not in CATEGORIES:
            raise ValueError("Unknown transaction category.")
        if not 1 <= limit <= 8 or offset < 0:
            raise ValueError("Use limit 1..8 and a nonnegative offset.")
        self.slot, self.limit, self.offset = slot, limit, offset
        self.category = category
        self.retain = retain
        self.examples = {k: [] for k in CATEGORIES if retain or category is None or category == k}
        self._extra = []
        self.counts = dict.fromkeys(CATEGORIES + tuple(_KEYS), 0)
        self.counts.update(reset=0, flush=0, live_end=0, bus_end=0, peak_live=0)
        self.issues, self.issue_examples = Counter(), []
        self.stopped = False
        self._unconfirmed = OrderedDict()
        self.checks = Checks()
        self._reset()

    def _reset(self):
        for item in self._unconfirmed.values():
            self._report("replay_unconfirmed", item)
        self._unconfirmed.clear()
        self._halted = self._ambiguous = self._uncertain = False
        self._bus = defaultdict(deque)
        self._slot_debt = Counter()
        self.checks.suspended = False
        self._order = defaultdict(deque)
        self._replays = defaultdict(deque)
        self._pending = defaultdict(deque)
        # Ordered keys allow both O(1) retirement across streams and O(1)
        # access to an exemplar even when many owners share the same slot.
        self._owners = defaultdict(OrderedDict)
        self._ids = Counter()
        self._release, self._history = {}, {}
        self._live = self._owed = self._picks = self._beats = 0
        self.counts.update(live_end=0, bus_end=0)

    def _local_end(self, tx):
        # Keep early replays for comparison with future bus responses.
        if tx.returned >= tx.replayed:
            self._beats -= len(tx.waiting)
            tx.waiting.clear()

    def _flush(self):
        self._halted = True
        for queue in self._order.values():
            for tx in queue:
                self._local_end(tx)
        self._order.clear()
        self._replays.clear()
        self._pending.clear()
        self._owners.clear()
        self._ids.clear()
        self._release.clear()
        self._history.clear()
        self._live = self._picks = self.counts["live_end"] = 0

    def _selected(self, slot):
        return self.slot is None or slot == self.slot

    def _issue(self, code, event):
        self.issues[code] += 1
        if code not in ("busy_without_owner", "local_after_flush", "retire_before_replay_last"):
            self.checks.suspended = True
        if len(self.issue_examples) < self.limit:
            item = dict(event, issue=code)
            for field in ("addr", "data"):
                if field in item:
                    item[field] = hex(item[field])
            self.issue_examples.append(item)

    def _report(self, category, item):
        if self.observer and category in ("overlap", "retire_with_survivor", "replay_early"):
            self.observer.event(category, item["owner"], item)
        if self._selected(item["slot"]):
            self.counts[category] += 1
            n = self.counts[category]
            if self.retain:
                if n <= self.retain:
                    self.examples[category].append(item)
                if category == self.category and self.offset < n <= self.offset + self.retain:
                    self._extra.append(item)
                return
            page = self.examples.get(category)
            if page is not None and self.offset < self.counts[category] <= self.offset + self.limit:
                page.append(item)

    def _head(self, table, key, event):
        if not table.get(key):
            self._issue(event["kind"] + "_unmatched", event)
            return
        tx = table[key][0]
        if event.get("slot", tx.slot) != tx.slot:
            self._issue(event["kind"] + "_slot_mismatch", event)
            # The next matching ID may belong to a later request. Keep
            # diagnostic accounting, but suspend payload verdicts until reset.
            self._uncertain = True
            return
        return tx

    def _retire(self, event):
        tx = self._head(self._order, event["stream"], event)
        if tx is None:
            return
        _pop(self._order, tx.stream)
        tx.record["retire"] = _point(event)
        if self.observer:
            self.observer.event("retire", tx.record, tx.record["retire"])
        del self._owners[tx.slot][tx]
        if not self._owners[tx.slot]:
            del self._owners[tx.slot]
            self._release.pop(tx.slot, None)
        key = tx.slot, tx.id
        self._ids[key] -= 1
        if not self._ids[key]:
            del self._ids[key]
        self._live -= 1
        self.counts["live_end"] -= self._selected(tx.slot)
        return tx

    def _pick(self, event, released, drops):
        slot = event["slot"]
        old = self._owners.get(slot)
        pick = _point(event)
        if "busy" in event:
            pick["busy"] = event["busy"]
            if not event["busy"] and slot in self._release:
                pick["retire_with_survivor"] = self._release[slot]
        item = dict(pick, slot=slot, releases=drops[slot], survivors=len(old or ()))
        if released:
            item["retired"] = released.get(slot) or next(iter(released.values()))
        if self._selected(slot):
            self.checks.check(
                "pick_free", bool(old), event, next(iter(old)).record if old else None
            )
        if old:
            item["owner"] = next(iter(old)).record
            self._report("pick_risk", item)
            kind = {0: "pick_clear", 1: "pick_busy"}.get(pick.get("busy"), "pick_unknown")
            self._report(kind, item)
        elif drops[slot]:
            self._report("pick_released", item)
        elif event.get("busy"):
            self._issue("busy_without_owner", event)
        if self._pending.get(slot):
            self._report("pick_pending", dict(item, pending=self._pending[slot][0]))
        self._pending[slot].append(pick)
        self._picks += 1

    def _accept(self, event):
        slot = event["slot"]
        pick = None
        if self._pending.get(slot):
            pick = _pop(self._pending, slot)
            self._picks -= 1
        tx = _Request(event, pick)
        # Bind the first risky selection to its actual FIFO match, even when
        # the last owner retires on this edge and no overlap is reported.
        risks = self.examples.get("pick_risk")
        if pick and risks:
            risk = risks[0]
            if (risk["slot"], risk["line"], risk["time"]) == (slot, pick["line"], pick["time"]):
                risk["accepted"] = {k: tx.record[k] for k in ("slot", "stream", "id", "accept")}
                risk["live_before_accept"] = len(self._owners.get(slot, ()))
        if self.observer:
            self.observer.event("accept", tx.record, tx.record["accept"])
        self._bus[tx.id].append(tx)
        self._slot_debt[slot] += 1
        self._owed += 1
        self.counts["bus_end"] += self._selected(slot)
        if self._halted:
            return
        old = self._owners[slot]
        if self._selected(slot):
            self.checks.check(
                "accept_free", bool(old), event, next(iter(old)).record if old else None
            )
        if old:
            same = self._ids[slot, tx.id]
            item = dict(
                _point(event),
                slot=slot,
                owner=tx.record,
                previous=next(iter(old)).record,
                survivors=len(old),
                same_id=same,
            )
            self._report("overlap", item)
            kind = "overlap_other_id" if not same else "overlap_same_id"
            self._report("overlap_mixed_id" if 0 < same < len(old) else kind, item)
        self._release.pop(slot, None)
        old[tx] = None
        self._ids[slot, tx.id] += 1
        self._order[tx.stream].append(tx)
        self._replays[tx.stream].append(tx)
        self._live += 1
        self.counts["live_end"] += self._selected(slot)
        self.counts["peak_live"] = max(self.counts["peak_live"], self.counts["live_end"])

    def _compare(self, replay, response, early=False):
        replay["return"] = response
        if replay["last"] != response["last"]:
            self._issue("last_mismatch", dict(_point(replay), slot=replay["slot"]))
        if "data" in replay and "data" in response:
            replay["matches_return"] = replay["data"] == response["data"]
            if not replay["matches_return"]:
                self._report("replay_mismatch", replay)
        if self._selected(replay["slot"]):
            self.checks.paired(replay, response, early)

    def _response(self, event, writes):
        tx = self._head(self._bus, event["id"], event)
        if tx is None:
            return
        self.counts["return"] += self._selected(tx.slot)
        tx.returned += 1
        point = _beat(event, tx.returned)
        tx.record.setdefault("return", point)
        if self.observer:
            self.observer.event("return", tx.record, point)
        if not self._halted:
            key = tx.slot, tx.returned
            # No observed total order between simultaneous same-location writes.
            writes[key] = (tx.record, point) if key not in writes else None
        if tx.returned <= tx.replayed:
            replay = tx.waiting.popleft()
            del self._unconfirmed[id(replay)]
            if self._uncertain:
                self._report("replay_unconfirmed", replay)
            else:
                self._compare(replay, point, early=True)
                self._report("replay_early", replay)
            self._beats -= 1
        elif not self._halted and (
            "retire" not in tx.record or tx.record["retire"]["time"] == event["time"]
        ):
            tx.waiting.append(point)
            self._beats += 1
        if point["last"]:
            tx.done = True
            self._slot_debt[tx.slot] -= 1
            if not self._slot_debt[tx.slot]:
                del self._slot_debt[tx.slot]
            retire = tx.record.get("retire")
            if retire and retire["time"] != point["time"] and self._selected(tx.slot):
                self.checks.retired(tx, "retire_after_return", point, failed=True)
            _pop(self._bus, tx.id)
            self._owed -= 1
            self.counts["bus_end"] -= self._selected(tx.slot)
            if tx.returned < tx.replayed:
                self._beats -= len(tx.waiting)
                for item in tx.waiting:
                    del self._unconfirmed[id(item)]
                    self._report("replay_unconfirmed", item)
                tx.waiting.clear()

    def _replay(self, event):
        tx = self._head(self._replays, event["stream"], event)
        if tx is None:
            return
        tx.replayed += 1
        point = _beat(event, tx.replayed)
        tx.record.setdefault("replay", point)
        item = dict(point, slot=tx.slot, owner=tx.record)
        previous = self._history.get((tx.slot, tx.replayed))
        if previous and previous[0] is not tx.record:
            record, beat = previous
            # Retirement can arrive later. Keep the live record and project
            # the exact response beat only when materializing a result page.
            item["previous"] = record
            if beat["beat"] != 1:
                item["_previous_beat"] = beat
            if "data" in point and "data" in beat:
                item["matches_previous"] = point["data"] == beat["data"]
        if tx.replayed <= tx.returned:
            response = tx.waiting.popleft()
            self._beats -= 1
            if response["time"] == point["time"]:
                self._report("replay_same_edge", item)
            if not self._uncertain:
                self._compare(item, response)
                if (
                    not self.checks.suspended
                    and self._selected(tx.slot)
                    and self._slot_debt[tx.slot] > int(not tx.done)
                ):
                    self.checks.excluded += 1
        elif not tx.done:
            # A missing response in a truncated capture is not evidence of
            # early replay. Confirm only after the matching beat arrives.
            self._unconfirmed[id(item)] = item
            tx.waiting.append(item)
            self._beats += 1
        else:
            self._issue("replay_overrun", event)
        if self.observer:
            self.observer.event("replay", tx.record, item)
        if point["last"]:
            _pop(self._replays, tx.stream)

    def _room(self, groups):
        # Reserve the entire edge's potential growth before committing it.
        # This conservative budget does not depend on same-edge releases.
        accepts = len(groups["accept"])
        responses = len(groups["return"])
        if self._owed + accepts > _MAX:
            return False
        if self._halted or groups["flush"]:
            return True
        return (
            max(
                self._live + accepts,
                self._picks + len(groups["pick"]),
                self._beats + responses + len(groups["replay"]),
                len(self._history) + responses,
            )
            <= _MAX
        )

    def _valid(self, groups):
        # A duplicate key on a single edge has no stream/ID order. Do
        # not count a prefix or use the log line order to invent one.
        for kind, keys in _KEYS.items():
            rows = groups[kind]
            # Several independent channels may be sampled on one line.
            if len(rows) > 1:
                rows.sort(key=lambda row: (row["line"], sorted(row.items())))
            if (self._halted or groups["flush"]) and kind not in ("accept", "return"):
                for row in rows:
                    self._issue("local_after_flush", row)
                rows.clear()
            if len(rows) < 2:
                continue
            seen = set()
            for row in rows:
                if any((k, row[k]) in seen for k in keys):
                    self._issue("ambiguous_" + kind, row)
                    self._ambiguous = True
                    return False
                seen.update((k, row[k]) for k in keys)
        return True

    def step(self, time, events):
        if not events or self.stopped:
            return
        if len(events) > _MAX:
            self._issue("state_limit", {"time": time, "line": events[0]["line"]})
            self.stopped = True
            return
        groups = defaultdict(list)
        for event in events:
            groups[event["kind"]].append(dict(event, time=time))
        if groups["reset"]:
            self.counts["reset"] += 1
            for kind, rows in groups.items():
                if kind != "reset":
                    for row in rows:
                        self._issue("reset_suppressed_" + kind, row)
            self._reset()
            return
        if self._ambiguous:
            return
        if (len(events) > 1 or self._halted) and not self._valid(groups):
            return
        if not self._room(groups):
            self._issue("state_limit", {"time": time, "line": events[0]["line"]})
            self.stopped = True
            return
        if groups["flush"]:
            self.counts["flush"] += 1
            self._flush()
        for kind in ("pick", "retire", "replay", "accept"):
            for event in groups[kind]:
                self.counts[kind] += self._selected(event["slot"])
        retired = []
        if not self._halted:
            for event in groups["retire"]:
                tx = self._retire(event)
                if tx:
                    retired.append(tx)
            if retired or groups["pick"]:
                drops = Counter(tx.slot for tx in retired)
                released = {tx.slot: tx.record for tx in retired}
                for event in groups["pick"]:
                    self._pick(event, released, drops)
            for tx in retired:
                old = self._owners.get(tx.slot)
                if old:
                    mark = dict(tx.record["retire"], slot=tx.slot, stream=tx.stream, id=tx.id)
                    if drops[tx.slot] > 1:
                        mark["releases"] = drops[tx.slot]
                    self._release[tx.slot] = mark
                    self._report(
                        "retire_with_survivor",
                        dict(
                            mark,
                            owner=tx.record,
                            survivor=next(iter(old)).record,
                            survivors=len(old),
                        ),
                    )
        for event in groups["accept"]:
            self._accept(event)
            if (
                retired
                and drops[event["slot"]]
                and self._selected(event["slot"])
                and not self.checks.suspended
                and len(self._owners[event["slot"]]) == 1
            ):
                self.checks.handoffs += 1
        writes = {}
        for event in groups["return"]:
            self._response(event, writes)
        if not self._halted:
            for event in groups["replay"]:
                self._replay(event)
            self._history.update(writes)
            for tx in retired:
                queue = self._replays.get(tx.stream)
                if self._selected(tx.slot):
                    if tx.done:
                        self.checks.retired(tx, "retire_after_return")
                    if tx.replayed:
                        self.checks.retired(
                            tx, "retire_after_replay", failed=bool(queue and queue[0] is tx)
                        )
                if queue and queue[0] is tx:
                    if tx.replayed:
                        self._issue(
                            "retire_before_replay_last",
                            dict(tx.record["retire"], slot=tx.slot, stream=tx.stream),
                        )
                    _pop(self._replays, tx.stream)
                self._local_end(tx)

    def covers(self, category, offset, limit, growing=False):
        """Can this page be projected without replaying the capture?"""
        if category is None or offset + limit <= self.retain:
            return True
        if (
            category == self.category
            and self.offset <= offset
            and offset + limit <= self.offset + self.retain
        ):
            return True
        # Pending replays are still in the live ledger and can be paged directly.
        if growing:
            return False
        n = self.counts[category]
        return n <= self.retain or offset >= n

    def finish(self, *, category=None, offset=None, limit=None):
        # Project pending replays onto a fresh result so repeated snapshots
        # never count them twice or retain a stale verdict after a return.
        counts = self.counts.copy()
        if offset is None:
            category, offset, limit = self.category, self.offset, self.limit
        if self.retain:
            examples = {}
            for k in CATEGORIES if category is None else (category,):
                if (
                    k == self.category
                    and offset >= self.offset
                    and offset + limit <= self.offset + self.retain
                ):
                    start = offset - self.offset
                    examples[k] = self._extra[start : start + limit]
                else:
                    examples[k] = self.examples[k][offset : offset + limit]
        else:
            examples = {k: list(v) for k, v in self.examples.items()}
        key = "replay_unconfirmed"
        for item in self._unconfirmed.values():
            if self._selected(item["slot"]):
                counts[key] += 1
                if key in examples and offset < counts[key] <= offset + limit:
                    examples[key].append(item)
        examples = deepcopy(examples)
        for page in examples.values():
            for item in page:
                if "_previous_beat" in item:
                    item["previous"] = {**item["previous"], "return": item.pop("_previous_beat")}
        return {
            "counts": counts,
            "examples": examples,
            "issues": dict(self.issues),
            "issue_examples": deepcopy(self.issue_examples[:limit]),
            "partial": bool(self.issues),
            "stopped": self.stopped,
        }
