"""Check proposed consume edges against individual raw monitor samples.

Never join columns across records, even at equal times or with equal payloads.
The caller checks the surrounding chain, including owner and payload links.
"""

import json
import re
from collections import Counter, defaultdict, deque
from decimal import Decimal

from evidence import _unique
from sample_check import _number
from sampled_cdc import _DECIMAL, _NAME as _PATH, _RESET, _UNKNOWN_TAG
from transaction_selfcheck import _FIELDS_ONLY, _POLARITY, _clock, _literal
from transaction_trace import _LABEL, _MAX_INTEGER, _NAME, _reference, _resolve

_SUPPORTED = "supported_on_samples"
_UNKNOWN = "unknown"
_CONFLICT = "contradicted"
_PAIR = re.compile(r"(r_?)?(valid|ready)")
_OTHER_CHANNEL = re.compile(r"(?:\w+_|ar|aw|r|w|b)?(?:valid|ready|pop|empty|fire)", re.IGNORECASE)
_CONTROL = {"fire", "pop", "empty"}
_ASSERTION = {"antecedent", "consequent"}
_REPORT = {"ERROR", "FATAL", "UVM_ERROR", "UVM_FATAL", "ASSERT_FAIL", "ASSERTION_FAILED"}
_ROLES = ("source", "step", "sync", "terminal", "consume")


def _columns(text):
    """Accept only unambiguous monitor rows, including unlabeled key=value logs."""
    if not isinstance(text, str) or not text or len(text) > 8192:
        return None, {}
    if text.lstrip().startswith("{"):
        fields = json.loads(text, parse_int=str, object_pairs_hook=_unique)
        if not isinstance(fields, dict) or any(not re.fullmatch(_NAME, k) for k in fields):
            return None, {}
    else:
        fields = {}
        for word in text.split():
            key, sep, value = word.partition("=")
            if not sep:
                if re.fullmatch(r"@[0-9]+(?:\.[0-9]+)?(?:[munpf]?s)?", word):
                    continue
                key, value = "event", word
            if len(fields) >= 80 or not value or "=" in value or key in fields:
                return None, {}
            if not re.fullmatch(_NAME, key):
                return None, {}
            fields[key] = value
    event = fields.get("event", _FIELDS_ONLY)
    if len(fields) > 80 or (
        "event" in fields and (not isinstance(event, str) or not _LABEL.fullmatch(event))
    ):
        return None, {}
    return event, fields


def _assertion(event, fields):
    labels = set(re.split(r"[_.:-]", event.lower()))
    for key in ("phase", "sample", "stage"):
        if isinstance(fields.get(key), str):
            labels.add(fields[key].lower())
    return sorted(_ASSERTION.intersection(labels | fields.keys()))


def _transfer(fields):
    """A partial handshake or a bare pop request cannot establish acceptance."""
    pairs = [m for name in fields if (m := _PAIR.fullmatch(name))]
    other = fields.keys() - _CONTROL - {m[0] for m in pairs}
    if len({m[1] for m in pairs}) > 1 or any(_OTHER_CHANNEL.fullmatch(k) for k in other):
        return _UNKNOWN, "Ambiguous valid/ready channels. Sample one interface."
    bits = {k: _number(fields[k]) for k in _CONTROL.intersection(fields)}
    bits.update({m[2]: _number(fields[m[0]]) for m in pairs})
    if any(v not in (0, 1) for v in bits.values()):
        return _UNKNOWN, "Unknown or non-bit transfer control. Check X/Z and widths."
    if bits.get("empty") == 1:
        return _CONFLICT, "empty=1. Visible data cannot establish a FIFO read."
    if bits.get("pop") == 0:
        return _CONFLICT, "pop=0. No dequeue on this edge."
    if bits.get("valid") == 1 and bits.get("ready") == 0:
        return _CONFLICT, "valid=1 ready=0. Data visible under backpressure, no transfer."
    if bits.get("fire") == 0:
        return _CONFLICT, "fire=0. No transfer on this edge."
    if len(pairs) == 1:
        return _UNKNOWN, "Incomplete valid/ready pair. Capture both before the edge."
    if pairs:
        if not bits["valid"]:
            return _CONFLICT, "valid=0. Bus data may be visible without a valid item."
        return _SUPPORTED, "Pre-edge valid=1 ready=1."
    if bits.get("fire") == 1:
        return _SUPPORTED, "Pre-edge fire=1. Verify the fire predicate in RTL."
    if bits.get("pop") == 1 and bits.get("empty") == 0:
        return _SUPPORTED, "Pre-edge pop=1 empty=0."
    if "pop" in bits:
        return _UNKNOWN, "pop=1 alone may be a request. Capture empty or valid/ready."
    return _UNKNOWN, "Visibility alone cannot establish consumption. Sample valid and ready."


def _verify_fields(claim, fields):
    proposed = claim.get("fields", {})
    if not isinstance(proposed, dict) or len(proposed) > 16:
        return _UNKNOWN, "Invalid proposed fields."
    for key, expected in proposed.items():
        if not isinstance(key, str) or not key or len(key) > 162 or key[0].isdigit():
            return _UNKNOWN, "Invalid proposed field."
        if "[" in key:
            actual = _resolve(_reference(key), fields)
        else:
            actual = _literal(fields.get(key))
        if actual is None or _literal(expected) is None:
            return _UNKNOWN, "Missing or unknown proposed field."
        if actual != _literal(expected):
            return _CONFLICT, "Proposed field differs from the raw sample."
    return None


def _conflicts(records, selected):
    """Other pre samples can disqualify an edge, never supply its missing gates."""
    by_time = defaultdict(list)
    for line, row in records.items():
        if not row or row.get("clipped") or row.get("weak_time_field") or row.get("unterminated"):
            continue
        time = row.get("time")
        if isinstance(time, str) and _DECIMAL.fullmatch(time):
            by_time[Decimal(time)].append(line)
    conflicts = set()
    for lines in by_time.values():
        if len(lines) < 2 or selected.isdisjoint(lines):
            continue
        probes = defaultdict(list)
        for line in lines:
            try:
                event, fields = _columns(records[line].get("text"))
            except (ValueError, RecursionError):
                continue
            scope = fields.get("scope")
            clock = _clock(fields)
            phases = [fields[k] for k in ("sample", "phase") if k in fields]
            if not isinstance(scope, str) or not clock or not phases or any(
                p != "pre" for p in phases
            ):
                continue
            bits = {
                key: _number(value)
                for key, value in fields.items()
                if key in _CONTROL or _PAIR.fullmatch(key)
            }
            if bits:
                status, _ = _transfer(fields)
                if status != _UNKNOWN:
                    bits["accepted"] = int(status == _SUPPORTED)
                probes[scope, clock, event].append((line, bits))
        for peers in probes.values():
            seen = defaultdict(set)
            for _, bits in peers:
                for key, value in bits.items():
                    if value in (0, 1):
                        seen[key].add(value)
            if any(len(values) > 1 for values in seen.values()):
                conflicts.update(line for line, _ in peers)
    return conflicts


def _assess(point, claim, event, fields):
    if "time" in claim:
        time = str(claim["time"])
        if not _DECIMAL.fullmatch(time):
            return _UNKNOWN, "Invalid proposed time."
        if Decimal(time) != Decimal(point["time"]):
            return _CONFLICT, "Proposed time differs."
    if claim.get("event", event) != event:
        return _CONFLICT, "Proposed event differs."
    scope = fields.get("scope")
    if "scope" in fields:
        if (
            not isinstance(scope, str)
            or not _PATH.fullmatch(scope)
            or _UNKNOWN_TAG.fullmatch(scope)
        ):
            return _UNKNOWN, "Unknown scope."
        point["scope"] = scope
    proposed = claim.get("fields", {})
    if not isinstance(proposed, dict):
        return _UNKNOWN, "Invalid proposed fields."
    if any(s.get("scope", scope) != scope for s in (claim, proposed)):
        if scope is None:
            return _UNKNOWN, "Missing scope. Cannot bind the proposed interface."
        return _CONFLICT, "Proposed scope differs from the raw sample."
    clock = _clock(fields)
    if "edge" in fields and not isinstance(_literal(fields["edge"]), str):
        clock = None
    if clock and clock.lower() not in _POLARITY and not _UNKNOWN_TAG.fullmatch(clock):
        point["clock"] = clock
        if claim.get("clock", clock) != clock:
            return _CONFLICT, "Proposed clock differs."
    phases = [fields[k] for k in ("phase", "sample") if k in fields]
    if "post" in phases:
        if "pre" in phases:
            return _UNKNOWN, "Conflicting pre/post sampling phases."
        if claim.get("sample") == "pre":
            return _CONFLICT, "Proposed pre-edge sample is post-NBA."
        return _UNKNOWN, "Post-NBA levels cannot establish the pre-edge transfer."
    assertion = _assertion(event, fields)
    if assertion:
        kind = "/".join(assertion)
        return _UNKNOWN, f"Assertion {kind}. Check trigger, delay and transfer separately."
    if event.upper() in _REPORT:
        return _UNKNOWN, "A checker report cannot establish the transfer edge."
    if "clock" not in point:
        return _UNKNOWN, "Missing or ambiguous clock. Polarity alone is insufficient."
    if not phases or any(p != "pre" for p in phases):
        return _UNKNOWN, "Need an explicit pre-edge sample. Verify NBA timing."
    if claim.get("sample", "pre") != "pre":
        return _CONFLICT, "Proposed phase differs from pre-edge sample."
    if _RESET.fullmatch(event) or event.lower() == "flush" or _number(fields.get("flush", 0)) != 0:
        return _UNKNOWN, "Reset or flush may inhibit acceptance."
    for key, value in fields.items():
        reset = _RESET.fullmatch(key)
        if reset and _number(value) != int(bool(reset[1])):
            return _UNKNOWN, "Active or unknown reset."
    status, reason = _transfer(fields)
    if status == _CONFLICT and claim["role"] != "consume":
        return "not_consumed", reason
    if status == _SUPPORTED:
        return _verify_fields(claim, fields) or (status, reason)
    return status, reason


def _point(claim, row, provisional, conflicts):
    line = claim["line"]
    role = claim.get("role")
    point = {"line": line, "time": None, "role": role}
    time = row.get("time") if row else None
    if isinstance(time, str) and _DECIMAL.fullmatch(time):
        point["time"] = time
    if not row or not point["time"]:
        result = _UNKNOWN, "Missing or ambiguous physical row or timestamp."
    elif row.get("clipped") or row.get("weak_time_field") or Decimal(time) in provisional:
        result = _UNKNOWN, "Clipped, provisional or weakly timed record."
    elif line in conflicts:
        result = _UNKNOWN, "Conflicting pre-edge controls for the same scope, clock and event."
    else:
        try:
            event, fields = _columns(row.get("text"))
            if not fields:
                result = _UNKNOWN, "Missing, duplicate or ambiguous columns."
            elif role != "consume" and not (
                _CONTROL.intersection(fields)
                or any(_PAIR.fullmatch(k) for k in fields)
                or _assertion(event, fields)
                or fields.get("sample") == "post"
                or fields.get("phase") == "post"
            ):
                return None
            else:
                result = _assess(point, claim, event, fields)
        except (ValueError, RecursionError):
            result = _UNKNOWN, "Invalid or ambiguous record or field."
    status, reason = result
    return dict(point, status=status, reason=reason)


def check(rows, claims):
    """Review up to 32 submitted samples. Context never substitutes for a consume."""
    records = {}
    provisional = set()
    for row in deque(rows, maxlen=512):
        line = row.get("line")
        if type(line) is int:
            records[line] = None if line in records else row
        time = row.get("time")
        if row.get("unterminated") and isinstance(time, str) and _DECIMAL.fullmatch(time):
            provisional.add(Decimal(time))
    points = []
    counts = Counter()
    omitted = max(len(claims) - 32, 0)
    selected = {
        c["line"] for c in claims[:32] if isinstance(c, dict) and type(c.get("line")) is int
    }
    conflicts = _conflicts(records, selected)
    for claim in claims[:32]:
        line = claim.get("line") if isinstance(claim, dict) else None
        if (
            type(line) is not int
            or not 1 <= line <= _MAX_INTEGER
            or claim.get("role") not in _ROLES
        ):
            omitted += 1
            continue
        point = _point(claim, records.get(line), provisional, conflicts)
        if point:
            points.append(point)
            if point["role"] == "consume":
                counts[point["status"]] += 1
    status = "inconclusive"
    if counts[_CONFLICT]:
        status = _CONFLICT
    elif counts[_SUPPORTED] and not counts[_UNKNOWN] and not omitted:
        status = _SUPPORTED
    out = {
        "status": status,
        "counts": dict(counts),
        "partial": bool(counts[_UNKNOWN] or not counts or omitted),
        "edges": [],
        "scope": (
            "Verdict and counts cover consume claims only. Single-row gates cannot establish "
            "ownership, cross-clock ordering or assertion timing. Verify gate semantics in RTL."
        ),
    }
    rank = {_CONFLICT: 0, _UNKNOWN: 1, _SUPPORTED: 2}
    points.sort(key=lambda p: rank[p["status"]] if p["role"] == "consume" else 3)
    for point in points:
        out["edges"].append(point)
        if len(json.dumps(out)) > 1960:
            out["edges"].pop()
            omitted += 1
    if omitted:
        out.update(omitted=omitted, partial=True)
    return out
