"""Project ownership transitions from one sampled chain, without parsing raw log text."""

from collections import namedtuple

from evidence import _instant
from sample_check import _number

_Request = namedtuple("_Request", "channel line time")


def _obj(value):
    return value if type(value) is dict else {}


def _uint(value, minimum=0):
    return type(value) is int and minimum <= value < 1 << 53


def _bit(value):
    return value if _uint(value) and value <= 1 else None


def _point(value):
    row = _obj(value)
    try:
        if _uint(row.get("line"), 1) and _instant(row.get("time")) is not None:
            return row
    except ValueError:
        pass
    return {}


def _tick(row):
    return _instant(row["time"]) if row else None


def _key(row):
    fields = row.get("slot"), row.get("stream"), row.get("id")
    return fields if all(_uint(v) for v in fields) else None


def _request(row, slot, *, flat=False):
    row = _obj(row)
    accept = _point(row if flat else row.get("accept"))
    if accept and _key(row) and row["slot"] == slot:
        return _Request(_key(row), accept["line"], _tick(accept))


def _state(retire, accept):
    if not retire or not accept:
        return None
    if _tick(retire) == _tick(accept):
        return "retires_same_edge"
    return "live" if _tick(retire) > _tick(accept) else "retired_before"


def _first(source, out, gaps):
    first = _obj(source.get("first_observations"))
    for name in ("pick_risk", "overlap"):
        risk = name == "pick_risk"
        event = _point(first.get(name))
        slot = event.get("slot")
        old = _obj(event.get("owner" if risk else "previous"))
        new = _obj(event.get("accepted" if risk else "owner"))
        old_key = _request(old, slot)
        if not (_uint(slot) and old_key and old_key.time < _tick(event)):
            if name in first or _obj(source.get("counts")).get(name):
                gaps.append("Missing first " + name + " identity.")
            continue
        retire = _point(old.get("retire"))
        current = _request(new, slot)
        if retire and _tick(retire) <= _tick(event):
            gaps.append("Conflicting first " + name + " retirement.")
            continue
        if not current or current.time < _tick(event):
            current = None
        if not risk and (
            not current or (current.line, current.time) != (event["line"], _tick(event))
        ):
            gaps.append("Missing overlap acceptance.")
            continue
        info = out["first_" + name] = {
            "slot": slot,
            "time": event["time"],
            "old_id": old["id"],
            "old_accept_line": old_key.line,
            "old_retire": retire.get("time"),
        }
        if risk:
            other = _obj(event.get("retired"))
            if _key(other) and _tick(_point(other.get("retire"))) == _tick(event):
                info["retired_slot_example"] = other["slot"]
        if current:
            info.update(
                new_id=new["id"], new_accept_line=current.line, new_accept=new["accept"]["time"]
            )
        info["old_at_accept"] = _state(retire, new["accept"] if current else {})
        # The representative old owner can retire while other owners survive.
        count = event.get("live_before_accept" if risk else "survivors")
        if current and _uint(count):
            if count == 0 and (not risk or info["old_at_accept"] == "live"):
                gaps.append("Conflicting owner count at acceptance.")
            else:
                info["live_before_accept"] = count
                info["overlap_at_accept"] = count > 0
        if not info["old_at_accept"]:
            gaps.append("Missing first " + name + " paired acceptance or old retirement.")


def _release(source, points, slot, previous, pick, out, gaps):
    context = _obj(source.get("release_context"))
    drop = points.get("retire_with_survivor", {})
    old = _obj(context.get("released"))
    remaining = _obj(context.get("remaining"))
    released = _request(old, slot)
    survivor = _request(remaining, slot)
    retire = _point(old.get("retire"))
    end = _point(remaining.get("retire"))
    if not (
        drop
        and _uint(drop.get("releases", 1))
        and drop.get("releases", 1) == 1
        and _uint(context.get("survivors"))
        and context["survivors"] == 1
        and released
        and survivor
        and released != survivor
        and _key(drop) == released.channel
        and retire.get("line") == drop["line"]
        and _tick(retire) == _tick(drop)
        and max(released.time, survivor.time) < _tick(drop)
        and (not end or _tick(drop) < _tick(end))
        and pick
        and _tick(drop) < _tick(pick)
    ):
        gaps.append("No unique release and survivor linked to this pick.")
        return
    out["release"] = {
        "time": drop["time"],
        "slot": slot,
        "released_accept_line": released.line,
        "survivor_accept_line": survivor.line,
        "survivor_retire": end.get("time"),
        "survivor_is_previous": survivor == previous if previous else None,
    }
    for role, row in (("released", old), ("survivor", remaining)):
        addr = row.get("addr")
        if type(addr) is str and _number(addr) is not None:
            out["release"][role + "_addr"] = hex(_number(addr))
    if _bit(pick.get("busy")) == 0 and end and _tick(end) > _tick(pick):
        out["release"]["rtl_check"] = (
            "Busy sampled clear with a survivor. Check whether retirement clears "
            "a shared reservation despite the surviving owner."
        )


def _matches(one, two):
    a, b = one.get("data"), two.get("data")
    if type(a) is str and type(b) is str and _number(a) is not None and _number(b) is not None:
        return _number(a) == _number(b)


def _selected(source, points, out, gaps):
    tx = _obj(source.get("transaction"))
    slot = tx.get("slot")
    current = _request(tx, slot)
    if not current or not _uint(tx.get("beat"), 1):
        gaps.append("Missing selected request or beat.")
        return

    def event(name, owner):
        row = points.get(name, {})
        if owner and _key(row) == owner.channel:
            return row
        return {}

    def beat(name, owner):
        row = event(name, owner)
        if _uint(row.get("beat"), 1) and row["beat"] == tx["beat"] and _tick(row) >= owner.time:
            return row
        return {}

    accept = tx["accept"]
    if current != _request(points.get("accept"), slot, flat=True):
        gaps.append("Missing or conflicting acceptance.")
        return
    pick = event("pick", current)
    if not pick or _tick(pick) > _tick(accept):
        gaps.append("Missing paired pick.")
        pick = {}
    prior = points.get("previous_accept", {})
    previous = _request(prior, slot, flat=True)
    if previous and previous.time == current.time:
        previous = None
    _release(source, points, slot, previous, pick, out, gaps)
    replay = beat("replay", current)
    own = beat("return", current)
    old = beat("previous_return", previous)
    end = event("previous_retire", previous)
    if not replay:
        gaps.append("Missing selected replay.")
        return
    if end and _tick(end) <= previous.time:
        end = {}
    if not old or _tick(old) >= _tick(replay):
        old = {}
        gaps.append("No earlier same-slot response for this beat.")
    if not end:
        gaps.append("Previous retirement unknown.")
    last = _bit(old.get("last"))
    out["reuse"] = {
        "slot": slot,
        "pick": pick.get("time"),
        "busy": _bit(pick.get("busy")),
        "accept": accept["time"],
        "accept_line": accept["line"],
        "previous_accept_line": previous.line if previous else None,
        "previous_return": old.get("time"),
        "previous_last": last,
        "previous_returns_on_pick": _tick(old) == _tick(pick) if old and pick else None,
        "previous_at_accept": (
            "not_yet_accepted" if previous and previous.time > current.time else _state(end, accept)
        ),
    }
    order = None
    if own:
        order = (
            "same_edge"
            if _tick(replay) == _tick(own)
            else ("early" if _tick(replay) < _tick(own) else "after_return")
        )
    else:
        gaps.append("Missing paired response. Early replay unconfirmed.")
    out["replay"] = {
        "time": replay["time"],
        "beat": tx["beat"],
        "relative_to_return": order,
        "own_return": own.get("time"),
        "matches_return": _matches(replay, own),
        "matches_previous": _matches(replay, old),
        "previous_retire": end.get("time"),
        "previous_retires_same_edge": _tick(end) == _tick(replay) if end else None,
    }
    if end and _tick(end) == _tick(replay) and last == 1:
        out["rtl_check"] = (
            "Check whether the previous final response sets slot completion and the old "
            "retirement clears it. If replay samples that bit before an NBA clear on this "
            "edge, it sees the pre-clear value. Verify enables and competing updates."
        )


def _others(source, out):
    others = source.get("other_early_replays")
    if type(others) is not list:
        return
    for row in others[:2]:
        point = _point(row)
        owner = _request(point, point.get("slot"))
        if not owner or owner.time > _tick(point) or not _uint(point.get("beat"), 1):
            continue
        paired = _point(point.get("paired_return"))
        if "paired_return" in point and not (
            paired
            and _uint(paired.get("beat"), 1)
            and paired["beat"] == point["beat"]
            and _tick(paired) > _tick(point)
        ):
            continue
        out.setdefault("other_early_replays", []).append(
            {
                "slot": point["slot"],
                "accept_line": owner.line,
                "beat": point["beat"],
                "replay": point["time"],
                "paired_return": paired.get("time"),
                "matches_return": (
                    point["matches_return"] if type(point.get("matches_return")) is bool else None
                ),
                "link": "unproven",
            }
        )


def lifecycle(result: dict) -> dict:
    """Summarize ledger observations. Never infer physical writes from payload equality."""
    source = _obj(result)
    if source.get("status") not in ("found", "no_match"):
        return {"gaps": ["No usable transaction chain."]}
    gaps = []
    out = {
        "scope": "First examples are independent in this scan. Equal times share one edge. Line order is not update order.",
        "gaps": gaps,
    }
    if source.get("partial"):
        gaps.append("Partial chain. Check scan warnings.")
    _first(source, out, gaps)
    if source["status"] != "found":
        gaps.append("No selected replay.")
        return out
    points = {}
    rows = source.get("timeline")
    if type(rows) is list and len(rows) <= 32:
        for row in rows:
            name = _obj(row).get("action")
            if type(name) is str and len(name) <= 32:
                points[name] = {} if name in points else _point(row)
    _selected(source, points, out, gaps)
    _others(source, out)
    gaps.append(
        "Check RTL and sampled masks for reservation, debt, completion and RAM writes. Slot debt alone cannot identify an early request."
    )
    return out
