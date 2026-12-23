"""Work backwards from cited FIFO probes, without assigning a physical owner."""

import json
from collections import Counter, deque
from dataclasses import dataclass
from decimal import Decimal

from consumption_review import (
    _CONFLICT,
    _REPORT,
    _SUPPORTED,
    _UNKNOWN,
    _assertion,
    _columns,
    _inhibited,
    _phases,
    _transfer,
)
from evidence import _timestamp
from reset_barrier import affects, provisional_ticks
from sampled_cdc import _DECIMAL, _NAME, _UNKNOWN_TAG, _Event, _basis
from transaction_selfcheck import _POLARITY, _clock, _literal
from transaction_trace import _MAX_INTEGER

_TAGS = ("txn", "token", "tag")
_FIFO_CONTEXT = frozenset(("epoch", "generation", "epoch_id", "generation_id",
                           "inst", "instance", "inst_id", "instance_id"))
_CANCEL = frozenset(("abort", "abort_i", "aborted", "cancel", "cancel_i", "canceled", "cancelled"))
_WRITES = {"WRITE", "PUSH", "ENQUEUE", "PUT"}
_READS = {"READ", "POP", "DEQUEUE", "TAKE", "CONSUME"}
_WRITE_GATES = {"wvalid": "rvalid", "wready": "rready", "w_valid": "r_valid",
                "w_ready": "r_ready", "push": "pop", "full": "empty"}
_NOTE = (
    "Sample candidates in the last 512 rows only. Verify FIFO order, reuse, skipped edges, "
    "synchronization and post-NBA enables in RTL. Equal data or timestamps cannot prove ownership."
)


def _known(value):
    return isinstance(value, str) and _NAME.fullmatch(value) and not _UNKNOWN_TAG.fullmatch(value)


def _line(n):
    return type(n) is int and 1 <= n <= _MAX_INTEGER


@dataclass
class _Probe(_Event):
    port: str
    gate: str

    @property
    def line(self):
        return self.row["line"]

    def point(self):
        item = dict(self.at(), scope=self.scope, clock=self.clock, sample=self.phase)
        if self.label != "@fields":
            item["event"] = self.label
        for key in _TAGS:
            if _known(self.fields.get(key)):
                item[key] = self.fields[key]
        keys = ("id", "ch", "slot", "wp", "rp", "wg_next", "wg_r1", "wg_r2", "detail")
        if self.phase == "pre":
            keys += ("valid", "ready", "rvalid", "rready", "wvalid", "wready", "fire",
                     "r_valid", "r_ready", "w_valid", "w_ready", "pop", "push", "empty", "full")
        else:
            keys += ("busy", "done", "error", "status", "state")
        for key in keys:
            val = self.get(key)
            if val is not None:
                item[key] = val if val <= _MAX_INTEGER else hex(val)
        data = self.payload(self.port) if self.port in ("w", "r") else self.get("data")
        if data is not None:
            item["data"] = hex(data)
        return item


def _direction(label, fields):
    write = label in _WRITES or fields.keys() & (_WRITE_GATES.keys() | {"wp", "wg_next"})
    read = label in _READS or fields.keys() & {
        "rp", "wg_r2", "empty", "rvalid", "rready", "r_valid", "r_ready", "pop"
    }
    if write and read:
        return "?", _UNKNOWN
    if write:
        # Apply the same conservative gate test to both sides. A push alone
        # may be a request, just like a pop with no empty flag.
        mapped = {_WRITE_GATES.get(k, k): v for k, v in fields.items()}
        return "w", _transfer(mapped)[0]
    if read or label == "FIFO":
        return "r", _transfer(fields)[0]
    return ("?" if fields.keys() & {"valid", "ready", "fire"} else ""), _UNKNOWN


def _parse(row):
    text = row.get("text")
    if (not _line(row.get("line")) or not isinstance(text, str) or len(text) > 8192
            or row.get("weak_time_field") or row.get("clipped") or row.get("unterminated")):
        return None
    try:
        event, fields = _columns(text)
        time, unit, weak = _timestamp(text, text.lstrip().startswith("{"))
    except (ValueError, RecursionError):
        return None
    if not fields or not time or weak or time != row.get("time"):
        return None
    label = event.upper()
    scope = fields.get("scope", "")
    if _inhibited(event, fields):
        return _Probe(row, unit, Decimal(time), scope, "", "@barrier", event, fields, "", _UNKNOWN)
    if any(k in fields and not _known(fields[k]) for k in _TAGS):
        return None
    clock = _clock(fields)
    phases = _phases(fields)
    port, gate = "", _UNKNOWN
    phase = ""
    if "scope" in fields:
        if (not _known(scope) or not _known(clock) or clock.lower() in _POLARITY
                or ("edge" in fields and not _known(_literal(fields["edge"])))
                or not ("sample" in fields or "phase" in fields)
                or not phases or phases[0] not in ("pre", "post")
                or any(p != phases[0] for p in phases)):
            return None
        report = _REPORT.search(label) or any(
            isinstance(fields.get(k), str) and _REPORT.search(fields[k])
            for k in ("severity", "level", "kind", "type")
        )
        if not report and not _assertion(event, fields) and label != "APB":
            phase = phases[0]
            if phase == "pre":
                port, gate = _direction(label, fields)
    elif fields.keys() & {"ready", "valid", "fire", "pop", "push", "rvalid", "wvalid"}:
        return None
    return _Probe(row, unit, Decimal(time), scope, clock, phase, event, fields, port, gate)


def _window(rows):
    """Break on missing physical records, malformed probes, resets and time reversals."""
    counts = Counter(r["line"] for r in rows if _line(r.get("line")))
    probes = [_parse(r) if _line(r.get("line")) and counts[r["line"]] == 1 else None
              for r in rows]
    uncertain = {Decimal(r["time"]) for r, p in zip(rows, probes)
                 if not p and isinstance(r.get("time"), str) and _DECIMAL.fullmatch(r["time"])}
    uncertain.update(provisional_ticks(rows))
    groups = {}
    chunk = []
    for probe in probes:
        if not probe or probe.tick in uncertain:
            chunk = []
            continue
        if chunk:
            prev = chunk[-1]
            if prev.line + 1 != probe.line or prev.tick > probe.tick or prev.unit != probe.unit:
                chunk = []
        chunk.append(probe)
        if probe.phase != "@barrier":
            groups[probe.line] = probe, chunk
    return groups


def _fifo_fences(probes):
    """Keep explicit context changes on non-port observations, even A -> B -> A.

    The Boolean marks an unusable tick. An ordinary change of generation
    starts a new history and may itself carry the first valid write.
    """
    last = {}
    for p in probes:
        hard = p.phase == "@barrier" or p.label.lower() in _CANCEL
        changed = False
        for name, raw in p.fields.items():
            key = name.lower()
            if key in _CANCEL and p.get(name) != 0:
                hard = True
            if key in _FIFO_CONTEXT:
                value = _literal(raw)
                prev = last.get((p.scope, key))
                if value is None or isinstance(raw, str) and _UNKNOWN_TAG.fullmatch(raw):
                    hard = True
                if prev is not None and prev[0] != value:
                    changed = True
                    hard |= prev[1] == p.tick
                last[p.scope, key] = value, p.tick
        if hard or changed:
            yield p, hard


def _epoch(probes, target):
    """Reject crossings of a scoped boundary on either side of the selected edge."""
    barriers = list(_fifo_fences(probes))
    if not barriers:
        return probes
    return [
        p for p in probes if p.phase != "@barrier" and not any(
            (hard or min(p.tick, target.tick) < b.tick)
            and min(p.tick, target.tick) <= b.tick <= max(p.tick, target.tick)
            and (affects(b.scope, target.scope) or affects(b.scope, p.scope))
            for b, hard in barriers
        )
    ]


def _near(read, point):
    parent = read.scope.rpartition(".")[0]
    return _same_clock(read, point) and (
        point.scope in (read.scope, parent)
        or bool(parent and point.scope.rpartition(".")[0] == parent)
    )


def _same_clock(a, b):
    if a.clock != b.clock:
        return False
    edges = [str(p.fields.get("edge", "")).lower() for p in (a, b)]
    return not all(k in _POLARITY for k in edges) or edges[0] == edges[1]


def _select(probes):
    """A cited pre/post pair can distinguish one read from other cited traffic."""
    reads = [p for p in probes if p.port == "r" and p.gate == _SUPPORTED]
    posts = [p for p in probes if p.phase == "post"]
    pairs = [r for r in reads if any(_near(r, p) and r.tick == p.tick for p in posts)]
    return pairs or reads or posts or [p for p in probes if p.port == "r"]


def _identity(a, b, extra=()):
    """Compare independent transaction identifiers. Payload never separates owners."""
    matches = set()
    for k in (*_TAGS, "slot", *extra):
        if k in a.fields and k in b.fields:
            left, right = _literal(a.fields[k]), _literal(b.fields[k])
            if left is not None and right is not None:
                matches.add(left == right)
    left = a.get("wp" if a.port == "w" else "rp")
    right = b.get("rp")
    if left is not None and right is not None:
        matches.add(left == right)
    return matches


def _consume(probes, target, cited, out):
    gaps = out["gaps"]
    peer = target.phase == "pre" and target.port in ("", "?")
    if target.phase == "post" or peer:
        if peer:
            out["anchor"].update(scope=target.scope, clock=target.clock, sample="pre",
                                 event=target.label)
        options = [p for p in probes if p.port == "r" and p.gate == _SUPPORTED
                   and p.tick <= target.tick and _near(p, target)
                   and (not peer or p.scope != target.scope)]
        same = [p for p in options if p.tick == target.tick]
        if not same:
            gaps.append("No same-edge pre read. Earlier edges cannot establish this update.")
            blocked = [p for p in probes if p.port == "r" and p.gate == _CONFLICT
                       and p.tick == target.tick and _near(p, target)]
            if blocked:
                _examples(out, "not_consumed", blocked, cited)
            options = [p for p in options if p.line in cited] or options[-1:]
            if options:
                _examples(out, "consume_candidates", options, cited)
            return None
        preferred = [p for p in same if p.line in cited] or same
        linked = [p for p in preferred if _identity(p, target, ("ch", "id")) == {True}]
        preferred = linked or preferred
        if len(preferred) != 1:
            gaps.append("Multiple same-edge consumers. Specify a physical read line.")
            _examples(out, "consume_candidates", preferred, cited)
            return None
        read = preferred[0]
        if peer or target.scope not in (read.scope, read.scope.rpartition(".")[0]):
            gaps.append("Related scope at the same tick. Verify the connection and enables in RTL.")
            if False in _identity(read, target, ("ch", "id")):
                gaps.append("Different identity on the other probe. Check which FIFO drove it.")
                _examples(out, "consume_candidates", preferred, cited)
                return None
    elif target.port == "r" and target.gate == _SUPPORTED:
        read = target
    elif target.port == "r" and target.gate == _CONFLICT:
        # A blocked sample can point to a subsequent read only up to the first
        # possible transfer. Never skip a conflicting or unknown edge.
        out["not_consumed"] = [target.point()]
        for p in probes:
            if p.scope != target.scope or p.tick < target.tick or not p.port or p is target:
                continue
            if p.port == "w":
                if p.gate != _CONFLICT and _identity(p, target) != {False}:
                    break
                continue
            identity = _identity(target, p)
            if (p.tick == target.tick or not _same_clock(p, target)
                    or p.gate == _UNKNOWN or False in identity):
                break
            if p.gate == _SUPPORTED:
                if (not identity or target.payload("r") is None
                        or target.payload("r") != p.payload("r")):
                    _examples(out, "consume_candidates", [p], cited)
                    break
                return p
        gaps.append("Cited read was blocked. No unambiguous subsequent handshake for that item.")
        return None
    else:
        gaps.append("Need a scoped pre read with known transfer gates or a post-state sample.")
        return None
    return read


def _examples(out, key, options, cited):
    # Keep cited examples and both ends of long stalls, in physical order.
    ends = {options[0].line, options[-1].line}
    points = sorted(options, key=lambda p: (p.line not in cited, p.line not in ends))[:4]
    out[key] = [p.point() for p in sorted(points, key=lambda p: p.line)]
    if len(options) > len(points):
        out[key + "_omitted"] = len(options) - len(points)


def _post(probes, target, read, cited, out):
    posts = [p for p in probes if p.phase == "post" and _near(read, p) and p.tick >= read.tick]
    same = [p for p in posts if p.tick == read.tick]
    preferred = [target] if target.phase == "post" else [p for p in same if p.line in cited]
    preferred = preferred or [p for p in same if p.scope == target.scope] or same
    if len(preferred) == 1:
        out["post"] = preferred[0].point()
        if False in _identity(preferred[0], read, ("ch", "id")):
            out["gaps"].append("Post-state identity changed. Verify the update and next owner.")
    elif same:
        out["gaps"].append("Multiple post-state probes. Check the actual destination.")
        _examples(out, "post_candidates", same, cited)
    else:
        out["gaps"].append("No same-edge post-state sample for the selected read.")
        later = [p for p in posts if p.line in cited]
        if later:
            _examples(out, "post_candidates", later, cited)


def _source(history, read, cited, out):
    gaps = out["gaps"]
    retired = []
    waits = []
    writes = []
    reused = []
    clocks = set()
    counts = Counter((p.port, p.tick) for p in history)
    for p in reversed(history):
        if p.port == "?" or p.gate == _UNKNOWN or counts[p.port, p.tick] > 1:
            gaps.append("Unknown, ambiguous or duplicate earlier transfer. Check FIFO history.")
            break
        if p.port == "r":
            if not _same_clock(p, read):
                gaps.append("Read clock changed in this scope.")
                break
            if p.gate == _SUPPORTED:
                # Pass an earlier consume only when the two identities are
                # demonstrably disjoint. The same slot may have wrapped.
                if _identity(p, read) != {False}:
                    break
                retired.append(p)
            elif not retired:
                waits.append(p)
        elif p.gate == _SUPPORTED:
            if any(False not in _identity(p, other) for other in retired):
                continue
            clocks.add(p.clock)
            match = _identity(p, read)
            if False not in match:
                writes.append(p)
            elif True in match:
                reused.append(p)
            elif p.line in cited:
                gaps.append("Cited write has a different tag or slot.")
    if writes or reused:
        first = min(w.tick for w in writes + reused)
        waits = [p for p in waits if p.tick > first]
    if waits:
        _examples(out, "not_consumed", list(reversed(waits)), cited)
    if reused:
        gaps.append("Tag and slot disagree. Check reuse or an intervening read.")
        _examples(out, "write_candidates", writes + reused, cited)
        return
    if not writes:
        gaps.append("No matching accepted write in contiguous history. Check resets and coverage.")
        return
    if len(clocks) > 1:
        gaps.append("Multiple write clocks for this FIFO. Resolve the launch domain.")
        _examples(out, "write_candidates", writes, cited)
        return
    if len(writes) != 1:
        gaps.append("Multiple possible writes. Check wrap, reuse and FIFO order.")
        _examples(out, "write_candidates", writes, cited)
        return
    w = writes[0]
    sequence = list(reversed(waits)) + [read]
    basis, issues = _basis(w, read, sequence)
    for tag in ("token", "tag", "slot"):
        if any(tag in x.fields for x in (w, *sequence)):
            val = _literal(w.fields.get(tag))
            if val is None or any(_literal(x.fields.get(tag)) != val for x in sequence):
                issues.append(tag + " missing or changed")
            else:
                basis.append(tag)
    if basis:
        issues = [s for s in issues if not s.startswith("no matching tag")]
    if any(False in _identity(x, read, ("ch", "id", "detail")) for x in waits):
        issues.append("Read identity changed before acceptance.")
    payload = w.payload("w")
    if payload is None or any(x.payload("r") != payload for x in sequence):
        issues.append("Missing or different payload. Verify the data path independently.")
    out["basis"] = basis
    if issues:
        gaps.extend(issues)
        _examples(out, "write_candidates", writes, cited)
    else:
        out["write"] = w.point()


def _finish(out, cited):
    keys = ("write", "consume", "post")
    points = [out[k] for k in keys if k in out] + out.get("not_consumed", [])
    out["missing_lines"] = sorted({p["line"] for p in points} - cited)
    out["gaps"] = list(dict.fromkeys(out["gaps"]))
    out["partial"] = bool(out["gaps"] or any(k.endswith("_omitted") for k in out))
    out["status"] = "partial" if out["partial"] else "candidate"
    out["note"] = _NOTE
    if len(json.dumps(out)) > 3000:
        out.update(partial=True, status="partial", truncated=True)
        for key in ("not_consumed", "write_candidates", "consume_candidates", "post_candidates",
                    "anchor_candidates"):
            if key in out:
                out[key] = [{"line": p["line"], "time": p["time"]} for p in out[key]]
        if len(json.dumps(out)) > 3000:
            for key in keys:
                if key in out:
                    out[key] = {k: out[key][k] for k in ("line", "time")}
    return out


def trace(rows, lines, *, anchor=None):
    """Trace a selected pre read or post state. Never fall back to the newest transaction."""
    cited = {n for n in lines if _line(n)}
    if anchor is None and not cited:
        return {}
    groups = _window(deque(rows, maxlen=512))
    out = {"gaps": [], "basis": []}
    if anchor is None:
        choices = _select([groups[n][0] for n in sorted(cited) if n in groups])
        if not choices:
            return {}
        if len(choices) != 1:
            out["gaps"].append("Multiple cited transactions. Specify one anomaly line.")
            _examples(out, "anchor_candidates", choices, cited)
            return _finish(out, cited)
        anchor = choices[0].line
    if not _line(anchor) or anchor not in groups:
        if _line(anchor):
            out["anchor"] = {"line": anchor}
        out["gaps"].append("Missing, weak, provisional or ambiguous anchor. Check the raw window.")
        return _finish(out, cited)
    target, probes = groups[anchor]
    out.update(anchor=target.at(), unit=target.unit)
    probes = _epoch(probes, target)
    if not any(p is target for p in probes):
        out["gaps"].append("Reset, flush, cancellation or unclear identity at the selected edge. Check the epoch.")
        return _finish(out, cited)
    read = _consume(probes, target, cited, out)
    if read is not None:
        scoped = [p for p in probes if p.scope == read.scope and p.port]
        peers = [p for p in scoped if p.tick == read.tick and p.port in ("r", "?")]
        if len(peers) != 1:
            out["gaps"].append("Duplicate or ambiguous pre read at this time.")
            _examples(out, "consume_candidates", peers, cited)
        else:
            out.update(scope=read.scope, consume=read.point())
            _post(probes, target, read, cited, out)
            _source([p for p in scoped if p.tick < read.tick], read, cited, out)
    return _finish(out, cited)
