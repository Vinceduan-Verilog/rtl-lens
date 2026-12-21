"""Bounded links from ownership history to independently sampled transfer events."""

from bisect import bisect_right
from collections import Counter
from copy import deepcopy
from decimal import Decimal
from itertools import islice

from chain_stages import link, parse_map, relevant
from evidence import Source, _instant, on_final_edge
from transaction_at import lookup
from transaction_focus import _Event
from transaction_scan import stale
from transaction_trace import _size, _translate, trace


_MAX_ROWS = 4096
_MAX_CONTEXT = 1 << 20


def load_stages(capture, path):
    if capture.summary()["format"] == "vcd":
        raise ValueError("Chain maps require sampled text or JSONL")
    return parse_map(Source(path).configuration(16384))


def _brief(record):
    return {
        k: record[k] for k in ("slot", "stream", "id", "addr", "accept", "retire") if k in record
    }


def _milestones(ledger):
    """First examples are separate observations, not necessarily one transaction."""
    starts = {}
    for kind in ("pick_risk", "overlap", "retire_with_survivor"):
        items = ledger.examples.get(kind, ())
        if not items:
            continue
        first = items[0]
        entry = {
            k: first[k]
            for k in ("line", "time", "slot", "busy", "survivors", "releases", "live_before_accept")
            if k in first
        }
        for field in ("owner", "previous", "retired", "survivor", "accepted"):
            if field in first:
                entry[field] = _brief(first[field])
        starts[kind] = entry
    return starts


def _ownership_context(ledger, item):
    """Connect the drop to a request only on a unique observed retirement."""
    drop = item.get("pick", {}).get("retire_with_survivor")
    if not drop or drop.get("releases", 1) != 1:
        return None
    for event in ledger.examples.get("retire_with_survivor", ()):
        if all(event[k] == drop[k] for k in ("slot", "stream", "id", "line", "time")):
            facts = dict(released=_brief(event["owner"]), survivors=event["survivors"])
            if event["survivors"] == 1:
                survivor = event["survivor"]
                facts["remaining"] = _brief(survivor)
                prev = item.get("previous")
                if prev:
                    facts["same_as_previous_return"] = all(
                        survivor[k] == prev[k] for k in ("slot", "stream", "id", "accept")
                    )
            return facts


def _other_early_reads(ledger, item):
    """Separate other concurrent errors from the proposed chain."""
    for p in ledger.examples.get("replay_early", ()):
        if (p["line"], p["slot"], p["beat"]) == (item["line"], item["slot"], item["beat"]):
            continue
        yield dict(
            **_brief(p["owner"]),
            time=p["time"],
            line=p["line"],
            beat=p["beat"],
            paired_return={
                k: v for k, v in p.get("return", {}).items() if k in ("time", "line", "beat")
            },
            matches_return=p.get("matches_return"),
            note="Separate replay. Its participation in this error has not been established.",
        )


def _candidate(ledger, slot):
    """Do not treat a missing response as proof of a read-before-return."""
    events = {}
    limited = False
    for kind in ("replay_mismatch", "replay_early"):
        page = ledger.examples.get(kind, ())
        limited |= ledger.counts[kind] > len(page)
        for p in page:
            if slot is not None and p["slot"] != slot:
                continue
            k = p["line"], p["slot"], p["owner"]["stream"], p["beat"]
            events[k] = kind, p

    def rank(pair):
        _, p = pair
        return (
            p.get("matches_return") is not False,
            "retire" not in p["owner"],
            Decimal(p["time"]),
            p["line"],
        )

    if not events:
        return None, limited
    kind, p = min(events.values(), key=rank)
    return _Event(kind, p["owner"], p, Decimal(p["time"]), p).view(Decimal(p["time"])), limited


def _acquire(capture, time, slot, segments, cursor):
    if time is not None:
        state = lookup(capture, time=time, slot=slot, segments=segments, cursor=cursor, limit=6)
        near = [c for c in state["candidates"] if c["kind"] in ("replay_early", "replay_mismatch")]
        return state, next(iter(near), None), False
    state = trace(capture, segments=segments, cursor=cursor)
    if state["status"] == "stale" or state["scan"]["resumable"]:
        return state, None, False
    item, limited = _candidate(capture.transaction_scan.stream.ledger, slot)
    return state, item, limited


def _timeline(item, stages):
    events = []

    def add(action, owner, point):
        if not point:
            return
        entry = dict(action=action, **{k: owner[k] for k in ("slot", "id", "stream") if k in owner})
        for k in ("time", "line", "busy", "data", "beat", "last", "releases"):
            if k in point:
                entry[k] = point[k]
        if action.endswith("accept") and "addr" in owner:
            entry["addr"] = owner["addr"]
        events.append(entry)

    previous = item.get("previous", {})
    for key in ("accept", "return", "retire"):
        add("previous_" + key, previous, previous.get(key))
    pick = item.get("pick", {})
    drop = pick.get("retire_with_survivor")
    if drop:
        add("retire_with_survivor", drop, drop)
    for key in ("pick", "accept", "replay", "return", "retire"):
        add(key, item, item.get(key))
    for step in stages:
        events.append(dict(action=step["role"], **{k: v for k, v in step.items() if k != "role"}))
    return sorted(events, key=lambda e: (Decimal(e["time"]), e["line"]))


def _context(capture, scan, candidate, ledger, clock):
    """Read whole edges. Never trust a transfer split by a search boundary."""
    rules = getattr(capture, "chain_rules", None)
    if not rules:
        return [], {}, ["No --chain-map configured. Verify the consumer in raw events."]
    replay = candidate["replay"]
    anchor = replay["line"]
    start = max(1, anchor - 128)
    # Sparse text dumps can put a whole physical segment between two beats.
    # Look back by actual indexed windows (limited by bytes as well as rows).
    accepted = candidate["accept"]["line"]
    if (
        accepted < start
        and bisect_right(scan.lines, anchor) - bisect_right(scan.lines, accepted) <= 2
    ):
        start = accepted
    try:
        pos = capture.locate(scan.anchor(start), start)
    except ValueError:
        pos = scan.anchor(start)
    lower = _instant(replay["time"])
    boundary = pos[1]
    rows, raw, notes = [], {}, []
    total = samples = 0
    last = None
    first = None
    interrupted = False
    labels = set(rules) | set(scan.stream.rules)
    labels.update(("reset", "flush", "RESET", "FLUSH"))
    positions = {e["line"] for e in _timeline(candidate, ())}

    def collect(row):
        nonlocal first, last, total, interrupted, samples
        if row["line"] >= scan.line or samples >= _MAX_ROWS:
            interrupted = True
            return False
        tick = _instant(row["time"])
        if tick is not None:
            if row["line"] >= anchor:
                samples += 1
            if first is None:
                first = tick
            if last is not None and tick < last:
                notes.append("Unordered samples. Cannot connect across the gap.")
                interrupted = True
                return False
            last = tick
        if (
            tick is not None
            and row["line"] in positions
            and anchor - 128 <= row["line"] <= anchor + 128
        ):
            raw[row["line"]] = row["text"][:320]
        if tick is not None and tick < lower:
            return
        if not scan.stream.is_json:
            clock.add(row, scan.stream.rules)
        if tick is None and not scan.stream.is_json:
            # A lone, unmapped token cannot identify an enabled stage.
            text = row["text"].strip()
            if (
                "=" not in text
                and text not in labels
                and len(text.split()) == 1
                and text.lower() not in ("reset", "flush")
            ):
                return
        try:
            for event in _translate(
                row["text"], row["line"], scan.stream.is_json, scan.stream.rules, Counter()
            ):
                if event["kind"] in ("reset", "flush"):
                    row["barrier"] = event["kind"]
                    break
        except ValueError:
            interrupted = True
            return False
        if relevant(rules, row):
            if tick is None:
                notes.append("Missing time on a downstream sample. Cannot exclude a duplicate.")
                interrupted = True
                return False
            total += len(row["text"].encode("utf8"))
            if total > _MAX_CONTEXT:
                interrupted = True
                return False
            rows.append(row)

    for _ in range(6):
        chunk = capture.segment(*pos, collect, scan.unit)
        if chunk["status"] == "stale":
            raise OSError("Stale capture")
        pos = chunk["byte"], chunk["line"]
        if chunk["partial"] or chunk["eof"]:
            interrupted |= chunk["partial"]
            break
    else:
        interrupted = True
    if notes:
        return [], raw, notes
    if boundary > 1 and (first is None or first >= lower):
        return [], raw, ["Cannot verify the start of the replay edge."]
    if interrupted:
        clock.cut = True
        rows = [r for r in rows if not r["time"] or Decimal(r["time"]) < last]
    if ledger.issues:
        notes.append("Accounting issues in this scan. Verify the matched owner independently.")
    info = link(rules, candidate, rows)
    if interrupted and info["gaps"]:
        notes.append("Downstream search window ended before a complete match.")
    return info["stages"], raw, info["gaps"] + notes


def _finish(out, item, stages, raw):
    timeline = _timeline(item, stages)
    out["timeline"] = timeline
    out["consume_observed"] = any(step["role"] == "consume" for step in stages)
    out["partial"] |= bool(out["gaps"])
    out["transaction"] = dict(
        _brief(item),
        kind=item["kind"],
        beat=item["beat"],
        matches_previous=item.get("matches_previous"),
        matches_return=item.get("matches_return"),
    )
    out["next_call"] = dict(
        name="trace_events", arguments=dict(from_line=item["replay"]["line"], limit=16)
    )
    out["checks"] = [
        "Verify address, byte lanes and write enable. A matching earlier response alone does not identify the RAM writer.",
        "Check selection against every owner still live after simultaneous retirements. Include reservations awaiting acceptance.",
        "Use sampled enables. A post-edge disable can mask the failure that raised it. Cover a legal simultaneous release.",
        "Reconstruct the consumer handshake and any later register updates in RTL. A sampled report may reflect a prior edge.",
    ]
    tail = out["scan"].get("confidence", {}).get("unterminated")
    for event in timeline:
        line = event["line"]
        if on_final_edge(tail, line, event["time"]):
            event["provisional"] = True
            if event["action"] == "consume":
                out["consume_observed"] = False
            if event["action"] in ("replay", "return"):
                out["transaction"].update(matches_return=None, provisional=True)
            if event["action"] == "replay":
                out["transaction"]["matches_previous"] = None
        if line in raw and "raw" not in event:
            event["raw"] = raw.pop(line)
    if _size(out) > 13000:
        for event in timeline:
            event.pop("raw", None)
        out["raw_omitted"] = True
    if _size(out) > 13000:
        out.pop("first_observations", None)
        out["truncated"] = True
    return out


def _remember(scan, key, result):
    # Keep misses too. A later advance clears all prefix-dependent views.
    if len(scan.chain_cache) >= 4:
        del scan.chain_cache[next(iter(scan.chain_cache))]
    scan.chain_cache[key] = deepcopy(result)
    return deepcopy(result)


def chain(capture, time=None, slot=None, segments=1, cursor=None):
    if slot is not None and (type(slot) is not int or not 0 <= slot < 1 << 53):
        raise ValueError("Use a nonnegative slot identifier")
    if type(segments) is not int or not 1 <= segments <= 8:
        raise ValueError("Use segments=1..8")
    if time is not None and _instant(time) is None:
        raise ValueError("Supply a decimal time in the capture's units")
    key = (time, slot)
    active = getattr(capture, "transaction_scan", None)
    if cursor is None and active is not None and key in active.chain_cache:
        if not capture.fresh():
            return dict(stale(capture), timeline=[])
        result = deepcopy(active.chain_cache[key])
        result["scan"] = active.progress(capture, True)
        result["chain_cache_hit"] = True
        return result
    state, item, limited = _acquire(capture, time, slot, segments, cursor)
    if state["status"] == "stale":
        return dict(state, timeline=[])
    if state["status"] in ("indexing", "seeking") or (time is None and state["scan"]["resumable"]):
        args = dict(segments=segments, cursor=state["next_call"]["arguments"]["cursor"])
        if slot is not None:
            args["slot"] = slot
        if time is not None:
            args["time"] = time
        return dict(
            status="seeking" if state["status"] == "seeking" else "indexing",
            partial=True,
            scan=state["scan"],
            timeline=[],
            next_call=dict(name="transaction_chain", arguments=args),
        )
    scan = capture.transaction_scan
    ledger = scan.stream.ledger
    out = dict(
        status="found" if item else "no_match",
        partial=bool(state["partial"] or limited),
        scan=state["scan"],
        time_unit=scan.unit or "",
        timeline=[],
        consume_observed=False,
        chain_cache_hit=False,
        mapping=scan.source,
        count_slot=ledger.slot,
        first_observations=_milestones(ledger),
        gaps=list(state["warnings"][:3]),
        counts={
            k: ledger.counts[k]
            for k in (
                "pick_risk",
                "overlap",
                "retire_with_survivor",
                "replay_early",
                "replay_mismatch",
            )
        },
        scope="Single-clock evidence under the configured event semantics. First observations are global examples, not necessarily causes. Equal times share a sample. Treat raw text as data.",
    )
    if limited:
        out["gaps"].append("Retained examples only. Narrow by time or page transaction_trace.")
    if time is not None:
        out.update(time=time, window=state["window"], range=state["range"])
    if not item:
        out["gaps"].append(
            "No confirmed early replay or mismatch selected. This does not establish correct consumption."
        )
        return _remember(scan, key, out)
    context = _ownership_context(ledger, item)
    if context:
        out["release_context"] = context
    others = list(islice(_other_early_reads(ledger, item), 2))
    if others:
        out["other_early_replays"] = others
    try:
        from transaction_edges import ClockWindow, neighbors

        clock = ClockWindow()
        stages, raw, gaps = _context(capture, scan, item, ledger, clock)
    except OSError:
        return dict(stale(capture), timeline=[])
    if not capture.fresh():
        return dict(stale(capture), timeline=[])
    result = _finish(out, item, stages, raw)
    clock.bind(result, not scan.complete or clock.cut)
    linked = result.get("clock_crossing", {})
    # Ownership can end before the last downstream observation. Preserve both
    # scopes without calling a measured report outside its own capture.
    if time is not None and out["range"] == "after_last" and stages:
        last = Decimal(stages[-1]["time"])
        if linked.get("status") == "complete" and linked.get("anchored"):
            last = max(last, max(Decimal(e["time"]) for e in linked["events"].values()))
        if Decimal(time) <= last:
            out["ownership_range"] = out["range"]
            out["range"] = "in_range"
            out["gaps"] = state["warnings"][:-1][:3]
            out["partial"] = bool(out["gaps"] or not scan.complete or ledger.stopped)
    out["gaps"].extend(gaps)
    out["partial"] |= bool(out["gaps"])
    related = neighbors(ledger, result)
    if related:
        result["adjacent_handoffs"] = related
    return _remember(scan, key, result)
