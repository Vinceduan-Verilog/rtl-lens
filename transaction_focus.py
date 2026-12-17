"""Bounded, time-directed views of events matched by the ownership ledger."""

from collections import OrderedDict, defaultdict
from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal, localcontext

from evidence import _instant
from ownership import _MAX
from transaction_trace import _size, _witness

_ORDINARY = ("accept", "return", "replay", "retire", "replay_same_edge")


def _fields(record, *names):
    return {name: record[name] for name in names if name in record}


def _identity(owner):
    return _fields(owner, "slot", "stream", "id", "accept", "addr")


def _replay_kind(point):
    response = point.get("return")
    if response is None:
        return "replay_unconfirmed"
    if point.get("matches_return") is False:
        return "replay_mismatch"
    if response["time"] == point["time"]:
        return "replay_same_edge"
    return "replay"


@dataclass
class _Event:
    kind: str
    owner: dict
    point: dict
    tick: Decimal
    # A return can be the nearest event even when replay comes after the target.
    replay: dict = None

    def retired_by(self, target):
        return "retire" in self.owner and Decimal(self.owner["retire"]["time"]) <= target

    def rank(self, target):
        # Use exact comparisons, including for 32 integral + 18 fractional digits.
        order = self.tick.copy_negate() if self.tick <= target else self.tick
        # Prefer an exact beat to a simultaneous lifecycle marker.
        priority = 0 if self.kind.startswith("replay") else 1 if self.kind == "return" else 2
        promoted = (
            self.kind in ("replay_early", "replay_mismatch")
            and self.point.get("matches_return") is False
            and self.retired_by(target)
        )
        return not promoted, order, priority, self.point["line"], self.owner["slot"]

    def view(self, target):
        row = _identity(self.owner)
        row.update(_fields(self.owner, "pick", "retire"))
        row.update(_fields(self.point, "time", "line", "beat", "survivors", "same_id", "releases"))
        row["kind"] = self.kind
        row["retired_by_time"] = self.retired_by(target)
        row["relation"] = (
            "before" if self.tick < target else "after" if self.tick > target else "at"
        )
        with localcontext() as ctx:
            ctx.prec = 50
            row["distance"] = format(abs(self.tick - target), "f")
        if self.replay:
            beat = self.replay
            row["replay"] = _fields(beat, "time", "line", "beat", "last", "data")
            row.update(_fields(beat, "return"))
            if Decimal(beat["time"]) <= target:
                row.update(_fields(beat, "matches_return", "matches_previous"))
                if "previous" in beat:
                    prior = beat["previous"]
                    row["previous"] = _identity(prior)
                    if "retire" in prior:
                        row["previous"]["retire"] = prior["retire"]
                    row["previous"]["return"] = beat.get("_previous_beat") or prior.get("return")
        elif self.kind == "return":
            row["return"] = self.point
        else:
            # Non-beat events show first-beat context only.
            row.update(_fields(self.owner, "return", "replay"))
            for field in ("previous", "survivor"):
                if field in self.point:
                    row[field] = _identity(self.point[field])
        return row

    def witness(self):
        item = self.replay
        if "_previous_beat" in item:
            prior = {**item["previous"], "return": item["_previous_beat"]}
            item = dict(item, previous=prior)
        return _witness(item)


class Focus:
    """Observe a replay window without keeping queues or changing ledger records."""

    def __init__(self, time: str, slot=None, limit=4):
        self.target = _instant(time)
        if self.target is None:
            raise ValueError("Supply a non-negative decimal time string")
        if type(limit) is not int or not 1 <= limit <= 6:
            raise ValueError("Use limit=1..6")
        if slot is not None and (type(slot) is not int or not 0 <= slot < 1 << 53):
            raise ValueError("Use a nonnegative slot identifier")
        self.slot = slot
        self.limit = limit
        self.bins = defaultdict(dict)
        self.dropped = set()
        self.waiting = OrderedDict()

    def _rank(self, event):
        return event.rank(self.target)

    def event(self, kind, owner, point):
        if self.slot is not None and owner["slot"] != self.slot:
            return
        tick = Decimal(point["time"])
        future = tick > self.target
        replay = None
        if future and kind in ("overlap", "retire_with_survivor"):
            # The corresponding accept/retire already supplies ordinary context.
            return
        if kind == "replay_early":
            # Confirmation may arrive many edges later, even after retirement.
            self.bins[future, "replay_unconfirmed"].pop(id(point), None)
            replay = point
        elif kind == "replay":
            kind = _replay_kind(point)
            replay = point
            # Attach only the response that the ledger actually paired.
            response = point.get("return")
            if response:
                side = Decimal(response["time"]) > self.target
                saved = self.bins[side, "near"].get(id(owner))
                if saved and saved.point is response:
                    saved.replay = point
        if future and replay:
            kind = "replay"
        event = _Event(kind, owner, point, tick, replay)
        if kind in ("replay_early", "replay_mismatch"):
            group = "problem"
            if point.get("matches_return") is False and "retire" not in owner:
                # An intervening request can displace this beat even at limit=1.
                # Keep one nearest mismatch per live request for later promotion.
                saved = self.waiting.get(id(owner))
                if saved is None or self._rank(event) < self._rank(saved):
                    self.waiting[id(owner)] = event
                if len(self.waiting) > _MAX:
                    # Reset or flush can abandon owners without retirement.
                    self.waiting.popitem(last=False)
        elif kind in ("overlap", "retire_with_survivor", "replay_unconfirmed"):
            group = kind
        else:
            group = "near"
        if kind == "retire":
            pending = self.waiting.pop(id(owner), None)
            if pending and not future:
                self._keep("problem", pending)
        self._keep(group, event)

    def _keep(self, group, event):
        future = event.tick > self.target
        bucket = self.bins[future, group]
        # One ordinary sample per request. Distinct anomalous beats remain visible.
        key = id(event.owner) if group == "near" else id(event.point)
        if key in bucket and self._rank(bucket[key]) < self._rank(event):
            return
        bucket[key] = event
        if len(bucket) > self.limit:
            del bucket[max(bucket, key=lambda k: self._rank(bucket[k]))]
            self.dropped.add(future)

    def _ordered(self):
        # Do not promote a later fault to explain an earlier instant. If the
        # entire window is later, supply only the nearest transaction context.
        if not any(rows for (future, _), rows in self.bins.items() if not future):
            yield from sorted(self.bins[True, "near"].values(), key=self._rank)
            return

        def nearest(group):
            return sorted(self.bins[False, group].values(), key=self._rank)

        problems = nearest("problem")
        yield from problems[:2]
        other = []
        for group in ("overlap", "retire_with_survivor", "replay_unconfirmed"):
            items = nearest(group)
            if items:
                yield items[0]
                other.extend(items[1:])
        yield from problems[2:]
        yield from nearest("near")
        yield from sorted(other, key=self._rank)

    def result(self):
        rows = []
        out = {"candidates": rows}
        seen = set()
        for event in self._ordered():
            if id(event.owner) in seen and event.kind in _ORDINARY:
                continue
            seen.add(id(event.owner))
            if len(rows) == self.limit:
                out["truncated"] = True
                break
            row = event.view(self.target)
            if not rows:
                out["ranking"] = (
                    "Among confirmed replays, prefer data mismatches retired by the target, "
                    "then closer replay times. Retirement alone does not prove consumption."
                )
                out["next_call"] = {
                    "name": "trace_events",
                    "arguments": {"start": row["time"], "from_line": row["line"], "limit": 16},
                }
                if (event.tick > self.target) in self.dropped:
                    out["truncated"] = True
            if event.kind == "replay_early" and "witness" not in out:
                out["witness"] = event.witness()
            rows.append(row)
            if _size(out) > 10470:
                rows.pop()
                out["truncated"] = True
                break
        return deepcopy(out)
