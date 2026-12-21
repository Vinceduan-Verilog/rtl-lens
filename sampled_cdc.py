"""Bounded FIFO observations from untagged, sampled key=value logs.

The write and read sides must have the same explicit scope. Matching data
alone cannot prove ownership. No event is inferred between sampled edges.
"""

import json
import re
from collections import defaultdict, deque
from dataclasses import dataclass, field
from decimal import Decimal

from reset_barrier import affects, inhibited, provisional_ticks
from sample_check import _number

_TIME = re.compile(r"(?:time_)?(fs|ps|ns|us|ms|s|time)=([0-9]{1,32}(?:\.[0-9]{1,18})?)")
_NAME = re.compile(r"[A-Za-z0-9_.:/\[\]-]{1,128}")
_UNKNOWN_TAG = re.compile(
    r"[xz_-]+|0x[0-9a-f_]*[xz][0-9a-fxz_]*|0b[01_]*[xz][01xz_]*|unknown|none|null",
    re.IGNORECASE,
)
_DECIMAL = re.compile(r"[0-9]{1,32}(?:\.[0-9]{1,18})?")
_WINDOW = 512


def _one(fields, *keys):
    vals = [fields[k] for k in keys if k in fields]
    return vals[0] if len(vals) == 1 else ""


@dataclass
class _Event:
    row: dict
    unit: str
    tick: Decimal
    scope: str
    clock: str
    phase: str
    label: str
    fields: dict

    def at(self):
        location = "line" if self.row.get("line") else "byte"
        return {location: self.row[location], "time": self.row["time"]}

    def get(self, name):
        return _number(self.fields.get(name))

    def side(self):
        if not self.scope or self.phase != "pre" or self.label == "APB":
            return ""
        write = self.label == "WRITE" or any(k in self.fields for k in ("wp", "wg_next", "wvalid"))
        read = self.label == "READ" or any(
            k in self.fields for k in ("rp", "wg_r2", "empty", "rvalid")
        )
        if not (read or write) and self.label == "FIFO":
            read = True
        if read != write:
            return "w" if write else "r"
        # An ambiguous edge may already have transferred this item.
        return "?" if read or ("valid" in self.fields and "ready" in self.fields) else ""

    def payload(self, side):
        key = side + "data"
        aliases = [k for k in self.fields if k == key or k.endswith("_" + key)]
        return _number(_one(self.fields, "data", *aliases))

    def handshake(self, side):
        return tuple(_number(_one(self.fields, k, side + k)) for k in ("valid", "ready"))

    def accepted_read(self):
        return self.handshake("r") == (1, 1) and (
            "empty" not in self.fields or self.get("empty") == 0
        )

    def point(self, side):
        valid, ready = self.handshake(side)
        out = dict(self.at(), valid=valid, ready=ready)
        value = self.payload(side)
        if value is not None:
            out["data"] = hex(value)
        for k in ("wp", "wg_next", "sel", "rp", "wg_r1", "wg_r2", "empty"):
            value = self.get(k)
            if value is not None:
                out[k] = value
        return out


def _parse(row):
    text = row.get("text", "")
    if not isinstance(text, str) or len(text) > 8192 or not text or row.get("clipped"):
        return None
    if row.get("unterminated") or row.get("weak_time_field"):
        return None
    line = row.get("line")
    pos = line if line is not None else row.get("byte")
    if type(pos) is not int or not (int(line is not None) <= pos < 1 << 63):
        return None
    words = text.split()
    if not words or len(words) > 80:
        return None
    time = _TIME.fullmatch(words[0])
    if not time or time[2] != row.get("time"):
        return None
    fields = {}
    label = ""
    for word in words[1:]:
        k, sep, v = word.partition("=")
        if not sep and not label:
            label = word.upper()
        elif not sep or not v or "=" in v or k in fields or _TIME.fullmatch(word):
            return None
        else:
            fields[k] = v
    event = fields.get("event", "").upper()
    scope = fields.get("scope", "")
    if inhibited(label, fields):
        return _Event(row, time[1], Decimal(time[2]), scope, "", "@barrier", label, fields)
    label = label or event
    clock = (
        _one(fields, "domain", "clock")
        if fields.get("edge") in ("posedge", "negedge")
        else _one(fields, "domain", "edge", "clock")
    )
    phase = _one(fields, "sample", "phase")
    if scope and (
        not _NAME.fullmatch(scope) or not _NAME.fullmatch(clock) or phase not in ("pre", "post")
    ):
        return None
    return _Event(row, time[1], Decimal(time[2]), scope, clock, phase, label, fields)


def _basis(w, r, reads):
    proof = []
    gaps = []
    if w.tick >= reads[0].tick or any(
        x.clock != r.clock or x.tick >= y.tick for x, y in zip(reads, reads[1:])
    ):
        gaps.append("ambiguous sampling order")
    if "txn" in w.fields or any("txn" in x.fields for x in reads):
        token = w.fields.get("txn", "")
        if (
            _NAME.fullmatch(token)
            and not _UNKNOWN_TAG.fullmatch(token)
            and all(x.fields.get("txn") == token for x in reads)
        ):
            proof.append("txn")
        else:
            gaps.append("transaction tag mismatch")
    if "wp" in w.fields and "rp" in r.fields:
        slot = w.get("wp")
        if slot is not None and all(x.get("rp") == slot for x in reads):
            proof.append("wp=rp")
        else:
            gaps.append("slot mismatch")
    if "wg_next" in w.fields and "wg_r2" in r.fields:
        ptr = w.get("wg_next")
        if ptr is None or r.get("wg_r2") != ptr:
            gaps.append("write pointer not observed at sync2")
        elif any("wg_r1" in x.fields for x in reads):
            # A single isolated write cannot make either sampled stage return
            # to an old pointer. All stages refer to the pre-edge instant.
            stages = [(x.get("wg_r1"), x.get("wg_r2")) for x in reads]
            seen_first = seen_second = False
            for first, second in stages:
                if (
                    None in (first, second)
                    or (seen_first and first != ptr)
                    or (seen_second and second != ptr)
                    or (second == ptr and first != ptr)
                ):
                    gaps.append("inconsistent pointer stages")
                    break
                seen_first = first == ptr
                seen_second = second == ptr
            else:
                if any(first == ptr and second != ptr for first, second in stages[:-1]):
                    proof.append("wg_next seen at sync1 then sync2")
    for k in ("ch", "detail", "id"):
        if (
            k in w.fields
            and any(k in x.fields for x in reads)
            and (w.get(k) is None or any(x.get(k) != w.get(k) for x in reads))
        ):
            gaps.append(k + " mismatch")
    if not proof:
        gaps.append("no matching tag, slot or pointer transition")
    return proof, gaps


def _nearby(events, w, r):
    """Line references to related probes. Do not infer their RTL semantics."""
    hints = {}
    parent = w.scope.rpartition(".")[0]
    if not parent:
        return hints
    ch = w.get("ch")
    setup = None
    for e in events:
        if e.phase == "@barrier":
            if e.tick >= r.tick:
                break
            hints.clear()
            continue
        if e.unit != w.unit or not e.scope:
            continue
        if e.clock == w.clock and ch is not None and e.tick <= w.tick and e.phase == "pre":
            if (
                e.scope.rpartition(".")[0] == parent
                and e.scope != w.scope
                and e.get("ch") == ch
                and e.handshake("r") == (1, 1)
            ):
                hints["earlier_handshake"] = e.at()
            if e.scope == parent and any(
                e.get(k) == ch for k in e.fields if k.endswith(("ch", "channel"))
            ):
                key = "same_write_tick" if e.tick == w.tick else "before_write"
                hints[key] = e.at()
        if e.clock != r.clock or e.tick < r.tick:
            continue
        if (
            e.phase == "pre"
            and e.tick == r.tick
            and e.scope != w.scope
            and e.scope.rpartition(".")[0] == parent
        ):
            hints["same_read_tick"] = e.at()
        if e.phase == "post" and (e.scope == parent or e.scope.rpartition(".")[0] == parent):
            hints.setdefault("next_post", e.at())
        if (
            e.label == "APB"
            and e.phase == "pre"
            and parent.startswith(e.scope + ".")
            and e.get("write") == 0
            and e.get("valid") == 0
        ):
            setup = e
        if (
            e.label == "READ"
            and e.phase == "post"
            and e.scope == parent
            and ch is not None
            and e.get("ch") == ch
            and e.get("addr") is not None
        ) and "read_post" not in hints:
            hints["read_post"] = dict(e.at(), addr=hex(e.get("addr")))
            if setup and setup.get("addr") == e.get("addr") and setup.tick < e.tick:
                hints["read_setup_candidate"] = setup.at()
        post = hints.get("read_post")
        if (
            post
            and e.label == "APB"
            and e.phase == "pre"
            and parent.startswith(e.scope + ".")
            and e.get("addr") == int(post["addr"], 16)
            and e.tick > Decimal(post["time"])
            and e.get("write") == 0
            and e.handshake("r") == (1, 1)
        ):
            hints["read_response"] = e.at()
            if e.get("data") is not None:
                hints["read_response"]["data"] = hex(e.get("data"))
            break
    return hints


def _summary(events, w, reads, gaps):
    r = reads[-1]
    write = w.point("w")
    write["clock"] = w.clock
    if w.get("chain") is not None:
        write["chain"] = w.get("chain")
    selectors = [k for k in w.fields if k.endswith("_sel") and _NAME.fullmatch(k)]
    if len(selectors) == 1 and w.get(selectors[0]) is not None:
        write[selectors[0]] = w.get(selectors[0])
    for k in ("ch", "detail"):
        if w.get(k) is not None:
            write[k] = w.get(k) if k == "ch" else hex(w.get(k))
    if "txn" in w.fields and _NAME.fullmatch(w.fields["txn"]):
        write["txn"] = w.fields["txn"]
    proof, issues = _basis(w, r, reads)
    gaps = gaps + issues
    accepted = r.accepted_read()
    if "full" in w.fields and w.get("full") != 0:
        gaps.append("write handshake conflicts with full or unknown occupancy")
    if not accepted:
        gaps.append("no read handshake")
    payload = w.payload("w")
    if any(e.payload("r") != payload for e in reads):
        gaps.append("unknown or changing payload")
    if any(
        v not in (0, 1) or y not in (0, 1) or ("empty" in e.fields and e.get("empty") != 1 - v)
        for e in reads
        for v, y in [e.handshake("r")]
    ):
        gaps.append("unknown or inconsistent handshake")
    result = {
        "status": "partial" if gaps else "observed",
        "scope": w.scope,
        "unit": w.unit,
        "write": write,
        "read_clock": r.clock,
        "basis": proof,
        "note": "Pre-edge data can precede acceptance. Verify ownership and nearby probes in RTL.",
    }
    count = len(reads) - int(accepted)
    if count:
        result["prior_samples" if gaps else "not_consumed"] = [
            x.point("r") for x in reads[: min(count, 4)]
        ]
        if count > 4:
            result["omitted"] = count - 4
    if gaps:
        result["gaps"] = gaps
        result["read_candidate"] = r.point("r")
    else:
        result["consume"] = r.point("r")
        nearby = _nearby(events, w, r)
        if nearby:
            result["nearby"] = nearby
    return result


@dataclass
class _Trace:
    write: _Event
    window: list
    reads: list = field(default_factory=list)
    gaps: set = field(default_factory=set)
    outstanding: int = 1

    def result(self):
        data = _summary(self.window, self.write, self.reads, sorted(self.gaps))
        if len(json.dumps(data)) > 2000:
            data.pop("nearby", None)
        if len(json.dumps(data)) > 2000:
            return {"status": "partial", "gaps": ["crossing summary too large"]}
        return data


def _adjacent(a, b):
    if a.row.get("line") is not None:
        return b.row.get("line") == a.row["line"] + 1
    # Large suffix scans can carry only a physical byte offset.
    if b.row.get("line") is not None:
        return False
    gap = b.row["byte"] - a.row["byte"] - len(a.row["text"].encode("utf8", errors="replace"))
    return gap in (1, 2)


def summarize(rows, *, prefix_missing=False):
    """Return the most recent sampled crossing within the last 512 rows."""
    window = []
    pending = {}
    selected = None
    suspect_tick = None
    rows = deque(rows, maxlen=_WINDOW)
    parsed = [_parse(row) for row in rows]
    uncertain = set(provisional_ticks(rows))
    barriers = defaultdict(set)
    for event in parsed:
        if event and event.phase == "@barrier":
            barriers[event.tick].add(event.scope)
    for row, event in zip(rows, parsed):
        if not event:
            time = row.get("time")
            suspect_tick = (
                Decimal(time) if isinstance(time, str) and _DECIMAL.fullmatch(time) else None
            )
            if selected and suspect_tick == selected.reads[-1].tick:
                selected.gaps.add("uncertain event at read edge")
            pending.clear()
            window = []
            continue
        if window:
            prev = window[-1]
            if prev.unit != event.unit or prev.tick > event.tick or not _adjacent(prev, event):
                # A missing row can contain a reset or a second transaction.
                pending.clear()
                window = []
        window.append(event)
        side = event.side()
        scope = event.scope
        if event.phase == "@barrier":
            pending = {k: trace for k, trace in pending.items() if not affects(scope, k)}
            continue
        if event.tick in uncertain or any(
            affects(s, scope) for s in barriers.get(event.tick, ())
        ):
            pending.pop(scope, None)
            continue
        if side == "w":
            valid, ready = event.handshake("w")
            if valid == 0 or ready == 0:
                continue
            if (valid, ready) != (1, 1) or event.payload("w") is None:
                pending.pop(scope, None)
            elif scope in pending:
                pending[scope].outstanding += 1
                pending[scope].gaps.add("multiple writes without an observed read")
            else:
                pending[scope] = _Trace(event, window)
                if event.row.get("line") is None:
                    pending[scope].gaps.add("byte offsets only; check earlier history")
                elif prefix_missing:
                    pending[scope].gaps.add("earlier rows omitted; check earlier history")
                if event.tick == suspect_tick:
                    pending[scope].gaps.add("uncertain event at write edge")
        elif side in ("?", "r"):
            if selected and scope == selected.write.scope and event.tick == selected.reads[-1].tick:
                selected.gaps.add("duplicate read sample")
            if scope in pending:
                trace = pending[scope]
                if side == "?":
                    trace.gaps.add("ambiguous read/write side")
                    continue
                trace.reads.append(event)
                if trace.write.clock != event.clock:
                    selected = trace
                if event.accepted_read():
                    trace.outstanding -= 1
                    if trace.outstanding == 0:
                        pending.pop(scope)
    return selected.result() if selected else {}
