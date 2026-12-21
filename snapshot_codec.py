"""Bounded transaction snapshots. Only explicit JSON rows are decoded.

Only earlier, schema-compatible records can be referenced. Keeping the graph
shallow also bounds the cost of expanding a shared record for a result page.
"""

import json
import re
from collections import Counter
from io import BytesIO
from typing import TYPE_CHECKING

from evidence import _MAX_LINE, _UNITS, _WEAK_TIME_RANK, _instant, _unique, on_final_edge
from ownership import _MAX, CATEGORIES, _Request
from transaction_trace import (
    _LABEL,
    _MAX_EVENTS_PER_SAMPLE,
    _MAX_INTEGER,
    _MAX_RULES,
    _MAX_WORK,
    _NAME,
    _SCHEMA,
)

if TYPE_CHECKING:
    from transaction_scan import Scan

MAX_BYTES = 64 << 20
_ROW = 256 << 10
_RECORDS = 512 << 10
_VERSION = "rtl-lens-scan-4"
_ISSUES = {
    "busy_without_owner",
    "last_mismatch",
    "replay_overrun",
    "local_after_flush",
    "state_limit",
    "retire_before_replay_last",
    *("reset_suppressed_" + k for k in _SCHEMA if k != "reset"),
    *(f"ambiguous_{k}" for k in ("accept", "return", "retire", "pick", "replay")),
    *(k + s for k in ("return", "replay", "retire") for s in ("_slot_mismatch", "_unmatched")),
}

# (required, optional). Nested fields are indices into the preceding record table.
_FIELDS = {
    "point": ("time line", ""),
    "mark": ("time line slot stream id", "releases"),
    "pick": ("time line", "busy retire_with_survivor"),
    "beat": ("time line beat last", "data"),
    "request": ("slot stream id accept", "addr pick replay return retire"),
    "replay": (
        "time line slot owner beat last",
        "data previous _previous_beat matches_previous return matches_return",
    ),
    "decision": (
        "time line slot releases survivors",
        "busy retire_with_survivor retired owner pending accepted live_before_accept",
    ),
    "overlap": ("time line slot owner previous survivors same_id", ""),
    "survivor": ("time line slot stream id owner survivor survivors", "releases"),
}
_SHAPES = {kind: (set(a.split()), set(a.split() + b.split())) for kind, (a, b) in _FIELDS.items()}
_REFS = {
    "accept": "point",
    "retire": "point",
    "pick": "pick",
    "pending": "pick",
    "retire_with_survivor": "mark",
    "return": "beat",
    "replay": "beat",
    "_previous_beat": "beat",
    "owner": "request",
    "accepted": "request",
    "previous": "request",
    "retired": "request",
    "survivor": "request",
}


def _category(key):
    if key.startswith("pick_"):
        return "decision"
    if key.startswith("overlap"):
        return "overlap"
    return "survivor" if key == "retire_with_survivor" else "replay"


def _check(ok):
    if not ok:
        raise ValueError("Invalid transaction snapshot")


def _int(n, low=0, high=_MAX_INTEGER):
    _check(type(n) is int and low <= n <= high)
    return n


def _bool(flag):
    _check(type(flag) is bool)
    return flag


def _list(items, limit):
    _check(type(items) is list and len(items) <= limit)
    return items


def _time(value):
    _check(value is not None and value != "")
    return _instant(value)


def _write(file, *row):
    data = json.dumps(row, separators=(",", ":")).encode("ascii") + b"\n"
    if len(data) > _ROW or file.tell() + len(data) > MAX_BYTES:
        raise ValueError("Transaction snapshot exceeds size limit")
    file.write(data)


class _Records:
    """Assign compact, process-independent indices in dependency order."""

    def __init__(self, file):
        self.file = file
        self.indices = {}

    def __call__(self, record, kind):
        key = id(record)
        if key not in self.indices:
            row = {k: self(v, _REFS[k]) if k in _REFS else v for k, v in record.items()}
            _check(len(self.indices) < _RECORDS)
            self.indices[key] = len(self.indices)
            _write(self.file, "record", kind, row)
        return self.indices[key]


def dumps(scan: "Scan", light=False) -> bytes:
    """A history checkpoint omits retained examples and the segment directory."""
    s, ledger = scan.stream, scan.stream.ledger
    file = BytesIO()
    _write(
        file,
        _VERSION,
        light,
        (
            s.is_json,
            s.rules,
            scan.source,
            ledger.slot,
            (ledger.category, ledger.offset, ledger.limit),
            scan.view,
        ),
        (
            scan.unit,
            scan.byte,
            scan.line,
            scan.complete,
            scan.failed,
            scan.warnings,
            scan.confidence,
        ),
        (
            s.events,
            s.time,
            s.committed,
            s.groups,
            s.unmapped,
            s.errors,
            s.unknown,
            s.channels,
            s.work,
            s.last_timed,
        ),
        (
            ledger.counts,
            ledger.issues,
            [] if light else ledger.issue_examples,
            scan.provisional_failures,
        ),
        (ledger.stopped, ledger._halted, ledger._ambiguous, ledger._uncertain),
        ledger.checks.snapshot(),
    )
    if not light:
        _check(len(scan.lines) == len(scan.offsets) == len(scan.ranges))
        for i in range(0, len(scan.lines), 512):
            _write(
                file,
                "anchors",
                list(
                    zip(
                        scan.lines[i : i + 512], scan.offsets[i : i + 512], scan.ranges[i : i + 512]
                    )
                ),
            )

    ref = _Records(file)

    # An ACCEPT edge cannot repeat an ID, stream or slot. Thus ascending
    # input line reconstructs every FIFO even for multi-channel samples.
    requests = dict.fromkeys(
        tx for table in (ledger._bus, ledger._order) for queue in table.values() for tx in queue
    )
    replaying = {tx for queue in ledger._replays.values() for tx in queue}
    for tx in sorted(requests, key=lambda tx: tx.record["accept"]["line"]):
        waiting = "beat" if tx.returned > tx.replayed else "replay"
        _write(
            file,
            "tx",
            ref(tx.record, "request"),
            tx.returned,
            tx.replayed,
            tx.done,
            tx in replaying,
            [ref(item, waiting) for item in tx.waiting],
        )
    for slot, queue in ledger._pending.items():
        _write(file, "pending", slot, [ref(pick, "pick") for pick in queue])
    for slot, mark in ledger._release.items():
        _write(file, "release", slot, ref(mark, "mark"))
    for (slot, beat), pair in ledger._history.items():
        value = None if pair is None else [ref(pair[0], "request"), ref(pair[1], "beat")]
        _write(file, "history", slot, beat, value)
    if not light:
        for key, page in ledger.examples.items():
            _write(file, "page", key, [ref(item, _category(key)) for item in page])
        _write(
            file,
            "extra",
            ledger.category,
            [ref(item, _category(ledger.category)) for item in ledger._extra],
        )
    _write(file, "end", [ref(item, "replay") for item in ledger._unconfirmed.values()])
    return file.getvalue()


def _reject(value):
    raise ValueError("Invalid transaction snapshot number")


def _number(value):
    _check(len(value) <= 78)
    return int(value)


def _read(file):
    raw = file.readline(_ROW + 1)
    _check(len(raw) <= _ROW and raw.endswith(b"\n"))
    row = json.loads(
        raw.decode("ascii"),
        parse_int=_number,
        parse_float=_reject,
        parse_constant=_reject,
        object_pairs_hook=_unique,
    )
    return _list(row, 32)


def _rules(rules):
    def name(key):
        _check(re.fullmatch(_NAME, key))

    def reference(pair):
        key, bit = _list(pair, 2)
        if type(key) is int:
            _int(key, 0, 10**16 - 1)
        else:
            name(key)
        if type(bit) is int:
            _int(bit, 0, 999)
        elif bit is not None:
            name(bit)
        return key, bit

    size = 0
    result = {}
    for label, entries in rules.items():
        _check(_LABEL.fullmatch(label) and _list(entries, _MAX_RULES))
        out = result[label] = []
        for entry in entries:
            kind, presence, enable, fields = _list(entry, 4)
            required, optional = _SCHEMA[kind]
            _check(set(required) <= fields.keys() <= set(required + optional))
            if presence is not None:
                name(presence)
            rule = (
                kind,
                presence,
                None if enable is None else reference(enable),
                {k: reference(v) for k, v in fields.items()},
            )
            size += 1
            _check(size <= _MAX_RULES and rule not in out)
            out.append(rule)
    return result


def _view(items):
    key, offset, limit = _list(items, 3)
    _check(key in CATEGORIES or (key is None and not offset))
    return key, _int(offset), _int(limit, 1, 6)


def _counter(values, keys):
    _check(type(values) is dict and values.keys() <= set(keys))
    return Counter({k: _int(v, 1) for k, v in values.items()})


def _scalar(key, value, last_line):
    if key == "time":
        _time(value)
    elif key == "line":
        _int(value, 1, last_line)
    elif key in ("data", "addr"):
        _check(re.fullmatch(r"0x[0-9a-f]{1,64}", value))
    elif key in ("matches_return", "matches_previous"):
        _bool(value)
    elif key in ("busy", "last"):
        _int(value, 0, 1)
    else:
        _int(value, int(key == "beat"))


def _header(row, light):
    from transaction_scan import Scan

    version, mode, config, position, samples, totals, flags, checks = row
    is_json, rules, source, slot, window, view = _list(config, 6)
    unit, byte, line, complete, failed, warnings, confidence = _list(position, 7)
    events, time, committed, groups, unmapped, errors, unknown, channels, work, last = _list(
        samples, 10
    )
    counts, issues, examples, provisional = _list(totals, 4)
    stopped, halted, ambiguous, uncertain = _list(flags, 4)
    _check(version == _VERSION and mode is _bool(light))
    _check(
        source in ("canonical", "configured", "inline") and bool(rules) == (source != "canonical")
    )
    if slot is not None:
        _int(slot)
    scan = Scan("jsonl" if _bool(is_json) else "log", _rules(rules), source, slot, _view(window))
    s, ledger = scan.stream, scan.stream.ledger
    _check(window[2] == ledger.limit and unit in (None, "", *_UNITS))
    scan.view = _view(view)
    scan.unit, scan.byte, scan.line = unit, _int(byte), _int(line, 1, byte + 1)
    scan.complete, scan.failed = _bool(complete), _bool(failed)
    _check(not (complete and failed))
    if last is not None:
        _time(last)
    s.last_timed = last
    _check(confidence.keys() <= {"weak_time_fields", "unterminated"})
    if "weak_time_fields" in confidence:
        fields = _list(confidence["weak_time_fields"], len(_WEAK_TIME_RANK))
        _check(0 < len(fields) == len(set(fields)) and set(fields) <= _WEAK_TIME_RANK.keys())
    if "unterminated" in confidence:
        tail = confidence["unterminated"]
        _check(tail.keys() <= {"line", "byte", "time", "possible_time"})
        _check(not is_json and (complete or failed))
        _check(_int(tail["line"], 1) == line - 1)
        _int(tail["byte"], max(line - 2, byte - _MAX_LINE), byte - 1)
        if "time" in tail:
            _time(tail["time"])
            _check("possible_time" not in tail and tail["time"] == last)
        elif last is not None:
            _check(tail["possible_time"] == last)
        else:
            _check("possible_time" not in tail)
    scan.confidence = confidence
    for message in _list(warnings, 16) + _list(errors, 1):
        _check(type(message) is str and len(message) <= 512 and message.isascii())
    scan.warnings, s.errors = warnings, errors
    s.time, s.committed = time, committed
    s.tick = None if time is None else _time(time)
    s.groups, s.unmapped, s.work = _int(groups), _int(unmapped), _int(work, 0, _MAX_WORK + 33)
    _check(bool(groups) == (committed is not None))
    if committed is not None:
        _check(_time(committed) <= s.tick)
    s.channels = _counter(channels, _SCHEMA)
    s.unknown = _counter(unknown, ("data", "addr", "busy"))
    s.events = _list(events, _MAX_EVENTS_PER_SAMPLE)
    _check(not events or (time is not None and not complete))
    if not failed:
        _check(not (warnings or errors or stopped))
        _check(bool(events) == (time is not None and not complete))
        _check(not complete or committed == time)
        _check(not events or committed is None or _time(committed) < s.tick)
        _check(groups <= sum(s.channels.values()) <= groups * _MAX_EVENTS_PER_SAMPLE)
    prior_line = 1
    for event in events:
        required, optional = _SCHEMA[event["kind"]]
        _check(
            set(required) | {"kind", "line"}
            <= event.keys()
            <= set(required + optional) | {"kind", "line"}
        )
        _check("last" not in optional or "last" in event)
        prior_line = _int(event["line"], prior_line, line - 1)
        for key, value in event.items():
            if key in ("data", "addr"):
                _int(value, 0, (1 << 256) - 1)
            elif key != "kind":
                _scalar(key, value, line)
    _check(counts.keys() == ledger.counts.keys())
    ledger.counts = {k: _int(v) for k, v in counts.items()}
    ledger.checks.restore(checks, ledger.counts, line, _check, _int, _bool, _time)
    scan.provisional_failures = _counter(provisional, ledger.checks.failures)
    if provisional:
        _check(on_final_edge(confidence.get("unterminated"), None, time))
        _check(all(n <= ledger.checks.failures[k] for k, n in provisional.items()))
    tail = confidence.get("unterminated")
    if tail:
        for key, point in ledger.checks.first.items():
            if on_final_edge(tail, point["line"], point["time"]) or on_final_edge(
                tail, point.get("return_line"), point.get("return_time")
            ):
                _check(key in provisional)
    ledger.issues = _counter(issues, _ISSUES)
    ledger.issue_examples = _list(examples, 0 if light else ledger.limit)
    _check(light or len(examples) == min(sum(issues.values()), ledger.limit))
    for event in examples:
        _check({"time", "line", "issue"} <= event.keys() and event["issue"] in issues)
        for key, value in event.items():
            if key == "kind":
                _check(value in _SCHEMA)
            elif key != "issue":
                _check(
                    key in ("time", "line", "slot", "stream", "id", "busy", "last", "data", "addr")
                )
                _scalar(key, value, line)
    ledger.stopped, ledger._halted = _bool(stopped), _bool(halted)
    ledger._ambiguous, ledger._uncertain = _bool(ambiguous), _bool(uncertain)
    return scan


def _anchors(scan, rows, previous):
    from transaction_scan import _MAX_SEGMENTS

    _check(_list(rows, 512) and len(scan.lines) + len(rows) <= _MAX_SEGMENTS)
    for row in rows:
        line, byte, span = _list(row, 3)
        start, end = _list(span, 2)
        _int(line, 1, scan.line)
        _int(byte, line - 1, scan.byte)
        if scan.lines:
            _check(0 < line - scan.lines[-1] <= byte - scan.offsets[-1])
        else:
            _check((line, byte) == (1, 0))
        if start is not None or end is not None:
            first, last = _time(start), _time(end)
            _check((previous is None or previous <= first) and first <= last <= scan.stream.tick)
            previous = last
        scan.lines.append(line)
        scan.offsets.append(byte)
        scan.ranges.append((start, end))
    return previous


def _restore(file, light):
    scan = _header(_read(file), light)
    ledger = scan.stream.ledger
    records = []
    referenced = bytearray()
    requests, pending, pages = set(), set(), set()
    previous = None
    last_line = 0

    def lookup(index, kind):
        tag, item = records[_int(index, 0, len(records) - 1)]
        _check(tag == kind)
        referenced[index] = 1
        return item

    while True:
        tag, *args = _read(file)
        if tag == "anchors":
            _check(not light)
            (rows,) = args
            previous = _anchors(scan, rows, previous)
        elif tag == "record":
            kind, item = args
            required, allowed = _SHAPES[kind]
            _check(len(records) < _RECORDS and required <= item.keys() <= allowed)
            for key, value in item.items():
                if key in _REFS:
                    item[key] = lookup(value, _REFS[key])
                else:
                    _scalar(key, value, scan.line)
            records.append((kind, item))
            referenced.append(0)
        elif tag == "tx":
            index, returned, replayed, done, replaying, waiting = args
            record = lookup(index, "request")
            point = record["accept"]
            _check(index not in requests and last_line <= point["line"])
            requests.add(index)
            last_line = point["line"]
            tx = _Request(
                dict(point, slot=record["slot"], stream=record["stream"], id=record["id"]), None
            )
            tx.record, tx.done = record, _bool(done)
            tx.returned, tx.replayed = _int(returned), _int(replayed)
            _check(
                bool(returned) == ("return" in record) and bool(replayed) == ("replay" in record)
            )
            live = not ledger._halted and "retire" not in record
            _check((live or not done) and (not done or returned))
            _check(not _bool(replaying) or live)
            if returned:
                _check(record["return"]["beat"] == 1)
                _check(bool(record["return"]["last"]) == (done and returned == 1))
            if replayed:
                _check(record["replay"]["beat"] == 1)
                if live:
                    _check(bool(record["replay"]["last"]) == (not replaying and replayed == 1))
            if not done:
                ledger._bus[tx.id].append(tx)
                ledger._owed += 1
                ledger._slot_debt[tx.slot] += 1
            if live:
                ledger._order[tx.stream].append(tx)
                ledger._owners[tx.slot][tx] = None
                ledger._ids[tx.slot, tx.id] += 1
                ledger._live += 1
                if replaying:
                    ledger._replays[tx.stream].append(tx)
                else:
                    _check(replayed and tx.stream not in ledger._replays)
            size = (max(0, returned - replayed) if live else 0) + (
                max(0, replayed - returned) if not done else 0
            )
            _check(len(_list(waiting, _MAX)) == size)
            ledger._beats += size
            _check(max(ledger._live, ledger._owed, ledger._beats) <= _MAX)
            for beat, pos in enumerate(waiting, min(returned, replayed) + 1):
                item = lookup(pos, "beat" if returned > replayed else "replay")
                _check(item["beat"] == beat)
                if returned < replayed:
                    _check(item["owner"] is record and pos not in pending)
                    pending.add(pos)
                tx.waiting.append(item)
        elif tag == "pending":
            slot, indices = args
            _check(_int(slot) not in ledger._pending and _list(indices, _MAX))
            ledger._picks += len(indices)
            _check(ledger._picks <= _MAX)
            ledger._pending[slot].extend(lookup(i, "pick") for i in indices)
        elif tag == "release":
            slot, index = args
            mark = lookup(index, "mark")
            _check(
                _int(slot) in ledger._owners
                and slot == mark["slot"]
                and slot not in ledger._release
            )
            ledger._release[slot] = mark
        elif tag == "history":
            slot, beat, pair = args
            key = _int(slot), _int(beat, 1)
            _check(key not in ledger._history and len(ledger._history) < _MAX)
            if pair is not None:
                a, b = _list(pair, 2)
                pair = lookup(a, "request"), lookup(b, "beat")
                _check(pair[0]["slot"] == slot and pair[1]["beat"] == beat)
            ledger._history[key] = pair
        elif tag in ("page", "extra"):
            key, indices = args
            extra = tag == "extra"
            page = tag if extra else key
            _check(not light and page not in pages)
            pages.add(page)
            _check(key == ledger.category if extra else key in CATEGORIES)
            count = max(0, ledger.counts.get(key, 0) - (ledger.offset if extra else 0))
            _check(len(_list(indices, ledger.retain)) == min(count, ledger.retain))
            target = ledger._extra if extra else ledger.examples[key]
            target.extend(lookup(i, _category(key)) for i in indices)
        elif tag == "end":
            (indices,) = args
            for i in _list(indices, _MAX):
                item = lookup(i, "replay")
                pending.remove(i)
                ledger._unconfirmed[id(item)] = item
            _check(not pending and all(referenced) and not file.read(1))
            break
        else:
            raise ValueError("Unknown transaction snapshot section")

    _check(light or pages == set(CATEGORIES) | {"extra"})
    _check(not ledger._halted or not (ledger._picks or ledger._history))
    if not light:
        _check(scan.lines or (scan.byte, scan.line) == (0, 1))
        if scan.lines:
            delta = scan.line - scan.lines[-1]
            _check(delta <= scan.byte - scan.offsets[-1])
            _check(delta or scan.failed or (scan.complete and scan.byte == 0))
            _check(scan.failed or previous == scan.stream.tick)
    for table, key in ((ledger._bus, "bus_end"), (ledger._order, "live_end")):
        _check(
            ledger.counts[key] == sum(ledger._selected(tx.slot) for q in table.values() for tx in q)
        )
    return scan


def loads(data: bytes, light=False) -> "Scan":
    """Restore a fresh Scan. Never carry a connection cursor or observer across loads."""
    _check(type(data) is bytes and len(data) <= MAX_BYTES)
    try:
        return _restore(BytesIO(data), light)
    except (
        AttributeError,
        IndexError,
        KeyError,
        OverflowError,
        RecursionError,
        TypeError,
    ) as error:
        raise ValueError("Invalid transaction snapshot") from error
