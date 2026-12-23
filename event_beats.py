"""Independent projections of physical pre/post observations.

These are views of measured levels. Never complete a handshake from another
row, infer a clock period or join owners by timestamp.
"""

import json
import re
from collections import Counter, defaultdict
from dataclasses import replace
from decimal import Decimal

import channel_review
import edge_handoffs
import first_anomaly
import reverse_transaction as rev
from consumption_review import _SUPPORTED, _gates
from reset_barrier import affects

_CAP = 1800
MAX_PEERS = 32
SCOPE = ("L@time phase clk scope event. Pre per port: go=open wait=blocked off=inactive ?=check. "
         "No joins. Don't count pre/post as edges. No period from gaps/GCD.")
_CONTEXT = rev._FIFO_CONTEXT | {"edge", "cycle"}
_ID = re.compile(r"(?:inst(?:ance)?(?:_id)?|cycle|wp|rp|r_?ptr|w_?ptr|beat|frame)", re.I)
_DATA = re.compile(r"(?:aw|ar|w|r|b|p|pw|pr)?_?(?:addr|strb|data|resp|last)|"
                   r"state|status|busy|done|error|actual|expected|got|payload|detail|header|hdr|"
                   r"count|bytes|cursor|sel|pwrite|pslverr|empty|full", re.I)
_HIGH = re.compile(r"(?:\w+_)?(?:start|done|launch|init|load|commit|fence|issue|retire|accept|"
                   r"take|received|pop|push|fault|seal|advance|grant|write|update)", re.I)
_FIRE = re.compile(r"(?:(?:ar|aw|b|w|r)|\w+_)?(?:fire|paired)", re.I)
_WRITE = re.compile(r"(?:([a-z][a-z0-9_]*)_|(w))?(push|full)")
_APB = ("psel", "penable", "pready")


def _state(bits):
    """Only complete pairs can open. A lone fire can still be printed as data."""
    if any(bit not in (0, 1) for bit in bits.values()):
        return "?"
    if "push" in bits or "full" in bits:
        # Direction matters. A pop request and a write-side full flag must
        # never become a dequeue, or a push and an empty flag an enqueue.
        if "pop" in bits or "empty" in bits:
            return "?"
        write = {"push": "pop", "full": "empty"}
        bits = {write.get(k, k): v for k, v in bits.items()}
    if "valid" in bits or "ready" in bits:
        if not {"valid", "ready"} <= bits.keys():
            return "?"
        request, ready = bits["valid"], bits["ready"]
    elif "pop" in bits and "empty" in bits:
        request, ready = bits["pop"], 1 - bits["empty"]
    else:
        return "?"
    if "pop" in bits and "empty" in bits and bits["pop"] * (1 - bits["empty"]) != request * ready:
        return "?"
    if any(bits[k] != request * ready for k in ("fire", "paired") if k in bits):
        return "?"
    if not request:
        return "off"
    if not ready:
        return "wait"
    return "go" if _gates(bits)[0] == _SUPPORTED else "?"


def _gates_by_name(p):
    """Only normalized names from this probe. Preserve separate FIFO directions."""
    if any(k != k.lower() for k in p.fields):
        p = replace(p, fields={k.lower(): v for k, v in p.fields.items()})
    groups = channel_review.groups(p.fields)
    fifo = edge_handoffs._fifo(p)
    # Bare FIFO qualifiers belong to the corresponding port when present.
    # Keep queue directions separate even if both are observed on one line.
    styles = {}
    for k in p.fields:
        write = _WRITE.fullmatch(k)
        if write:
            name = write[1] or write[2] or "default"
            pins = groups.setdefault(name, {})
            style = write[1], write[2]
            mixed = styles.setdefault(name, style) != style
            pins[write[3]] = None if mixed or write[3] in pins else p.get(k)
    if "paired" in p.fields:
        groups.setdefault("default", {})["paired"] = p.get("paired")
    bare = groups.get("default", {})
    read, write = {"pop", "empty"}, {"push", "full"}
    for port, keys in (("r", read), ("w", write)):
        if port not in groups or port not in fifo:
            continue
        mixed = keys & groups[port].keys()
        for k in keys & bare.keys():
            bit = bare.pop(k)
            groups[port][k] = None if mixed else bit
    if not bare:
        groups.pop("default", None)
    elif (not bare.keys() - read - write and bare.keys() & read and bare.keys() & write
          and not groups.keys() & {"pop", "push"}):
        groups.pop("default")
        groups["pop"] = {k: v for k, v in bare.items() if k in read}
        groups["push"] = {k: v for k, v in bare.items() if k in write}

    states = {name: _state(bits) for name, bits in groups.items()}
    if fifo and "default" in states and groups.keys() & fifo:
        for name in {"default", *fifo} & states.keys():
            states[name] = "?"
    if any(k in p.fields and p.get(k) != 1 for k in ("active", "advance")):
        for name in states:
            if name not in edge_handoffs._BUS or name in fifo or groups[name].keys() & (read | write):
                states[name] = "?"
    if p.label.upper() == "APB" or any(k in p.fields for k in _APB):
        if "default" in states:
            states["default"] = "?"
        apb = [p.get(k) for k in _APB]
        if "apb" in states or any(v not in (0, 1) for v in apb):
            states["apb"] = "?"
        elif not all(apb[:2]):
            states["apb"] = "off"
        else:
            states["apb"] = "go" if apb[2] else "wait"
    return states


def _terms(p):
    """Small, exact tokens. Do not shorten a value or guess a missing ID."""
    ids, high, data = [], [], []
    for k, v in p.fields.items():
        if len(k) + len(v) > 35:
            continue
        token = k + "=" + v
        if first_anomaly._IDENTITY.fullmatch(k) or _ID.fullmatch(k) or k == "edge":
            ids.append(token)
        elif _FIRE.fullmatch(k) or (_HIGH.fullmatch(k) and p.get(k) == 1):
            high.append(token)
        elif _DATA.fullmatch(k):
            data.append(token)
    return ids, high, data


def _sample(p):
    """Exclude reports and assertion records. APB only gets a local gate check."""
    if p.phase == "@barrier" or p.label.lower() in rev._CANCEL or any(
            k.lower() in rev._CANCEL and p.get(k) != 0 for k in p.fields):
        return "guard"
    if rev._UNKNOWN_TAG.fullmatch(p.label) or any(
            k.lower() in ("level", "kind", "severity", "type") and rev._REPORT.search(v)
            for k, v in p.fields.items()):
        return ""
    if p.label.upper() == "APB" and not rev._assertion(p.label, p.fields):
        return p.fields.get("sample", "")
    return p.phase


def _point(p, phase):
    return f"L{p.line}@{p.row['time']} {phase} {p.fields.get('clock', '?')} {p.scope} {p.label}"


def project(samples, window, invalid=None, *, visible=None, coordinates=None):
    """Keep time references separate from gate checks. Never borrow a peer's evidence.

    A missing signature denotes a reference to the raw line rather than a
    confirmed probe. The full view keeps one reference per selected record.
    """
    probes, fences, blocked = [], defaultdict(set), set()
    invalid = invalid or {}
    domains = set()
    for row in samples:
        line = row["line"]
        reason = invalid.get(line)
        p = None
        if not reason:
            p = window[line][0] if line in window else rev._parse(row)
        if p is None:
            if row["time"]:
                blocked.add(Decimal(row["time"]))
            yield line, None, f"L{line}@{row['time'] or '?'} check:{reason or 'raw'}"
            continue
        phase = _sample(p)
        if phase == "guard":
            fences[p.tick].add(p.scope)
            yield line, ("guard",), _point(p, p.fields.get("sample", "?")) + " check:guard"
            continue
        if phase not in ("pre", "post"):
            yield line, None, f"L{line}@{row['time']} check:raw"
            continue
        domain = p.clock, p.scope, p.label, phase
        probes.append((p, phase, domain))
        if visible is None or line in visible:
            domains.add(domain)

    counts = Counter()
    selected = []
    for p, phase, domain in probes:
        if domain not in domains:
            continue
        states = _gates_by_name(p) if phase == "pre" else {}
        for name in states:
            counts[domain, p.tick, name] += 1
        if visible is None or p.line in visible:
            selected.append((p, phase, domain, states))

    for p, phase, domain, states in selected:
        point = _point(p, phase)
        if p.tick in blocked or any(affects(scope, p.scope) for scope in fences.get(p.tick, ())):
            yield p.line, None, point + " check:peer"
            continue
        ids, high, data = _terms(p)
        if len(states) > 8:
            yield p.line, None, point + " check:wide"
            continue
        if not states and not high and not data:
            yield p.line, None, point + " check:raw"
            continue
        flags = defaultdict(list)
        for name, status in states.items():
            flags["?" if counts[domain, p.tick, name] > 1 else status].append(name)
        tags = [key + ":" + ",".join(names) for key, names in flags.items()]
        text = " ".join([point, *tags, *(ids + high + data)[:7]])
        if coordinates is not None and p.scope and p.clock:
            context = tuple(sorted((k, v) for k, v in p.fields.items() if k.lower() in _CONTEXT))
            if all(rev._known(v) for _, v in context):
                coordinates[p.line] = (p.unit, p.tick, p.clock, p.scope, context), phase
        yield p.line, (domain, tuple(tags)), text


def _anchors(hints):
    for pair in hints.get("cdc_candidates", ()):
        for k in ("write", "read", "blocked_first", "blocked_last"):
            if k in pair:
                yield pair[k]
    for item in hints.get("inspect", ()):
        for k in ("wait", "changed", "next_accept", "compare"):
            if k in item:
                yield item[k]


def _size(data):
    return len(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf8"))


def attach_times(table, coordinates, lines, capacity):
    """Index displayed lines at identical coordinates, never transactions or edges."""
    groups = defaultdict(dict)
    for line in lines:
        if line in coordinates:
            key, phase = coordinates[line]
            groups[key].setdefault(phase, []).append(line)
    refs = [group for group in groups.values() if "pre" in group
            and ("post" in group or len(group["pre"]) > 1)]
    # Either include all these references or none. Never evict a measured row.
    if refs and _size(table) + len(',"same_time_lines":') + _size(refs) <= capacity:
        table["same_time_lines"] = refs


def attach(hints, samples, window, capacity, invalid=None):
    """Spend spare bytes only. Count omitted samples separately from raw truncation."""
    available = capacity - _size(hints) - len(',"beats":')
    room = min(_CAP, available)
    if room < 260:
        return
    coordinates = {}
    projected = project(samples, window, invalid, coordinates=coordinates)
    candidates = [row for row in projected if row[1]]
    if not candidates:
        return
    table = dict(scope=SCOPE, omitted=len(samples), rows=[])
    budget = room - _size(table)
    # Prefer endpoints of each distinct gate pattern and interesting raw
    # observations, then recent samples. Never re-order returned rows by rank.
    endpoints = {}
    for line, key, _ in candidates:
        endpoints.setdefault(key, [line, line])[1] = line
    ends = {n for pair in endpoints.values() for n in pair}
    anchors = set(_anchors(hints))

    def priority(row):
        line = row[0]
        return line not in anchors, line not in ends, -line

    selected = {}
    for line, _, text in sorted(candidates, key=priority):
        cost = _size(text) + 1
        if cost <= budget:
            budget -= cost
            selected[line] = text
    if selected:
        lines = sorted(selected)
        table.update(rows=[selected[k] for k in lines], omitted=len(samples) - len(selected))
        # The timeline checks a standalone {"landmarks": ...} object, one
        # byte larger than the added member. Empty hints already saved a comma.
        index_room = min(_CAP, available - (1 if hints else 0))
        attach_times(table, coordinates, lines, index_room)
        hints["beats"] = table
