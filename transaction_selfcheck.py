"""Cross-check a proposed sequence of raw samples without changing the ledger."""

import re
from collections import Counter

from evidence import _FIELD, _instant
from sample_check import _number
from transaction_trace import (
    _LABEL,
    _MAX_INTEGER,
    _NAME,
    _VALUE,
    _decode,
    _reference,
    _resolve,
    _size,
)

_ROLES = ["source", "step", "consume", "sync", "terminal"]
_TAG = re.compile(r"[A-Za-z_][A-Za-z0-9_.:/-]{0,63}")
_BARRIER = re.compile(r"\b(?:reset|flush)\b", re.IGNORECASE)
_METADATA = {"domain", "clock", "clk", "sample", "event", "valid", "ready", "fire"}
_PAIRS = {
    "type": "object",
    "minProperties": 1,
    "maxProperties": 4,
    "additionalProperties": {"type": "string", "maxLength": 80},
}
_STEP = {
    "type": "object",
    "required": ["line", "time", "event", "role", "fields"],
    "additionalProperties": False,
    "properties": {
        "line": {"type": "integer", "minimum": 1, "maximum": _MAX_INTEGER},
        "time": {"type": ["string", "integer"], "maxLength": 51, "minimum": 0},
        "event": {"type": "string", "maxLength": 80},
        "role": {"type": "string", "enum": _ROLES},
        "clock": {"type": "string", "maxLength": 64},
        "sample": {"type": "string", "enum": ["pre", "post"]},
        "fields": {
            "type": "object",
            "minProperties": 1,
            "maxProperties": 16,
            "additionalProperties": {"type": ["string", "integer", "boolean"], "maxLength": 80},
        },
        "link": _PAIRS,
        "value": _PAIRS,
    },
}
SELF_CHECK_SCHEMA = {
    "type": "array",
    "minItems": 1,
    "maxItems": 32,
    "items": _STEP,
    "description": (
        "Use alone. Propose physical samples in order from source through consume to terminal. "
        "Use raw event and fields (unsigned, tags, mask[slot]), decimal time, optional clock "
        "(domain/clock/clk) and sample (pre/post). After the first row compare identity and "
        'payload separately: "link":{"id":"tag"},"value":{"data":"word"} maps previous to '
        "current fields. Omit unsupported links for gap feedback. Does not prove causality."
    ),
}


def _literal(value):
    number = _number(value)
    if number is not None:
        return number
    if isinstance(value, str) and _TAG.fullmatch(value) and not re.fullmatch("[01xXzZ_]+", value):
        return value


def validate_self_check(steps):
    if type(steps) is not list or not 1 <= len(steps) <= 32:
        raise ValueError("Expected self_check as a list of 1..32 physical samples")
    for i, step in enumerate(steps):
        where = f"self_check[{i}]"
        if (
            type(step) is not dict
            or step.keys() - _STEP["properties"].keys()
            or not set(_STEP["required"]).issubset(step)
        ):
            raise ValueError(
                where
                + " needs line, time, event, role and fields; optional clock, sample, link, value"
            )
        if type(step["line"]) is not int or not 1 <= step["line"] <= _MAX_INTEGER:
            raise ValueError(where + " needs a positive physical line")
        time = step["time"]
        if not (
            type(time) is int
            and 0 <= time <= _MAX_INTEGER
            or type(time) is str
            and _instant(time) is not None
        ):
            raise ValueError(where + " needs decimal time in capture units")
        if not isinstance(step["event"], str) or not _LABEL.fullmatch(step["event"]):
            raise ValueError(where + " needs a literal event label")
        if step["role"] not in _ROLES or step.get("sample", "pre") not in ("pre", "post"):
            raise ValueError(where + " needs a valid role and optional pre/post sample")
        if "clock" in step and not isinstance(_literal(step["clock"]), str):
            raise ValueError(where + " needs a clock name")
        if not i and ("link" in step or "value" in step):
            raise ValueError("The first sample has no previous row for link or value")
        for kind in ("fields", "link", "value"):
            if kind not in step:
                continue
            group = step[kind]
            limit = _STEP["properties"][kind]["maxProperties"]
            if type(group) is not dict or not 1 <= len(group) <= limit:
                raise ValueError(f"{where}.{kind} needs 1..{limit} entries")
            for key, v in group.items():
                if kind == "fields":
                    if (
                        not isinstance(key, str)
                        or not _VALUE.fullmatch(key)
                        or key[0].isdigit()
                        or isinstance(v, str)
                        and len(v) > 80
                        or _literal(v) is None
                    ):
                        raise ValueError(
                            where + " expects named fields with known unsigned values or tags"
                        )
                elif not all(isinstance(s, str) and re.fullmatch(_NAME, s) for s in (key, v)):
                    raise ValueError(where + " maps previous field names to current field names")


def _barrier(text, is_json, rules):
    """Recognize raw reset/flush even when another reset label is mapped."""
    if not rules and not _BARRIER.search(text) and not (is_json and "\\" in text):
        return False
    bare = {w for w in text.split() if w.lower() in ("reset", "flush")} if not is_json else set()
    label, fields = _decode(text, is_json, rules.keys() | bare or {"RESET", "FLUSH"})
    if label not in rules:
        return (label or "").lower() in ("reset", "flush")
    for _, presence, gate, _ in rules[label]:
        if presence is not None and presence not in fields:
            continue
        value = _resolve(gate, fields) if gate else 1
        if value not in (0, 1):
            raise ValueError("Unknown barrier enable")
        if value:
            return True
    return False


def _read(capture, lines, issue):
    """Reuse only trusted physical anchors. Bound work even for distant claims."""
    first, last = min(lines), max(lines)
    scan = getattr(capture, "transaction_scan", None)
    pos, unit = (0, 1), None
    if scan is not None:
        pos = scan.anchor(first) if first < scan.line else (scan.byte, scan.line)
        unit = scan.unit
    start = pos[1]
    rows = {}
    # Ordinary logs may reuse ledger labels with unrelated fields. Translate
    # only barrier rules here, never attempt ownership reconstruction.
    rules = {}
    for label, events in getattr(capture, "event_rules", {}).items():
        barriers = [e for e in events if e[0] in ("reset", "flush")]
        if barriers:
            rules[label] = barriers
    is_json = capture.summary()["format"] == "jsonl"
    previous = None
    boundary = None

    def visit(row):
        nonlocal previous, boundary
        line = row["line"]
        # Do not parse the rest of a long log after the requested interval.
        if line > last:
            return False
        if line in lines:
            rows[line] = row
        if boundary or not first <= line <= last:
            return
        tick = _instant(row["time"])
        if tick is not None:
            if previous is not None and tick < previous:
                boundary = line
                issue(line, "Capture time went backwards. Check time base and resets.")
                return
            previous = tick
        try:
            if _barrier(row["text"], is_json, rules):
                boundary = line
                issue(line, "Reset/flush boundary. Re-establish the owner across this edge.")
        except (ValueError, RecursionError):
            boundary = line
            issue(line, "Ambiguous transaction sample. Check the event map and raw columns.")

    for _ in range(2):
        page = capture.segment(*pos, visit, unit)
        if page["status"] == "stale":
            raise OSError("Stale capture")
        pos, unit = (page["byte"], page["line"]), page["unit"]
        if page["partial"] or page["eof"] or pos[1] > last:
            break
    # A visitor stop or malformed suffix beyond the terminal row cannot affect
    # the submitted interval. Missing samples within the interval stay unknown.
    cut = pos[1] <= last and (page["partial"] or not page["eof"])
    if cut:
        reason = page["warnings"][0] if page["warnings"] else "Unread suffix."
        issue(pos[1], reason + " Check the window or index the target with transaction_trace.")
    window = {
        "first": start,
        "last": min(pos[1] - 1, last),
        "truncated": cut,
        "time_unit": unit or "",
    }
    return rows, window


def _observe(step, row, is_json, issue):
    line = step["line"]
    if row is None:
        issue(line, "Missing row. Check the physical line and capture window.")
        return {}, None, None, None
    if row.get("unterminated"):
        issue(line, "Final log record lacks a newline. Verify completeness before using it.")
        return {}, None, None, None
    tick = _instant(row["time"])
    if tick is None:
        issue(line, "Missing timestamp. Supply a sampled edge.")
    elif tick != _instant(str(step["time"])):
        issue(line, "Time differs. Observed " + row["time"], True)
    text = row["text"]
    # Consider every bare label so a proposed token hidden in prose cannot match.
    labels = {w for w in text.split() if "=" not in w and not w.startswith("@")}
    try:
        event, fields = _decode(text, is_json, labels or {step["event"]})
    except (ValueError, RecursionError):
        event, fields = None, {}
    if not event or not _LABEL.fullmatch(event):
        issue(line, "Missing/ambiguous label or duplicate field. Check raw event= and columns.")
        return {}, tick, None, None
    if event != step["event"]:
        issue(line, "Event differs. Observed " + event, True)
        return {}, tick, None, None
    names = [_literal(fields[k]) for k in ("domain", "clock", "clk") if k in fields]
    clock = names[0] if len(set(names)) == 1 and isinstance(names[0], str) else None
    if not clock:
        issue(line, "Record one clock name as domain, clock or clk.")
    elif step.get("clock", clock) != clock:
        issue(line, "Clock differs. Observed " + clock, True)
    phase = fields.get("sample")
    if phase not in ("pre", "post"):
        phase = None
        if "sample" in step or "sample" in fields:
            issue(line, "Missing/unknown sample phase. Check pre/post instrumentation.")
    elif step.get("sample", phase) != phase:
        issue(line, "Sample phase differs. Observed " + phase, True)
    for name, expected in step["fields"].items():
        if "[" in name:
            actual = _resolve(_reference(name), fields)
        else:
            actual = _literal(fields.get(name))
        if actual is None:
            issue(line, "Missing or unknown field " + name)
        elif actual != _literal(expected):
            issue(line, f"{name} differs. Observed {actual}", True)
    return fields, tick, clock, phase


def _handoff(step, previous, current, issue):
    line = step["line"]
    before, first, source, start = previous
    after, last, dest, end = current
    if first is not None and last is not None:
        if last < first:
            issue(line, "Observed time precedes the previous step. Check ordering.", True)
        elif first == last and source and source == dest:
            if start == "post" and end == "pre":
                issue(line, "A post-NBA value cannot feed a pre sample on that edge.", True)
            elif (start, end) != ("pre", "post"):
                issue(line, "Equal timestamps cannot order NBA updates. Supply pre/post samples.")
    if source and dest and source != dest:
        issue(
            line,
            "Clock change. Verify launch, synchronization, destination handshake and token in RTL.",
        )
    links, values = step.get("link", {}), step.get("value", {})
    if not links:
        issue(line, "Add link from previous owner/tag to current ID. Data alone is insufficient.")
    if not values:
        issue(line, "Add value for the transferred payload or verify its transformation in RTL.")
    if links.keys() & values.keys() or set(links.values()) & set(values.values()):
        issue(line, "Use independent identity and payload columns.")
    for kind, pairs, convert in (("link", links, _literal), ("value", values, _number)):
        for left, right in pairs.items():
            if any(s.lower() in _METADATA or _FIELD.fullmatch(s) for s in (left, right)):
                issue(line, "Use transaction fields for " + kind + ", not metadata or enables.")
            a, b = convert(before.get(left)), convert(after.get(right))
            pair = f"{kind} {left}->{right}"
            if a is None or b is None:
                issue(line, pair + " missing or unknown. Check both samples.")
            elif a != b:
                issue(line, f"{pair} differs ({a} vs {b}).", True)


def _stage(step, fields, rules, event_rules, known, issue):
    """Check declared monitor gates independently of the caller's role labels."""
    line = step["line"]
    role, columns = rules.get(step["event"], (None, {}))
    consume = step["role"] == "consume"
    if consume and rules and role != "consume":
        issue(line, "Proposed consumer is not a configured consume event.", True)
    if role == "consume" and not consume:
        issue(line, "Mark the actual mapped transfer as consume.")
    if not fields:
        return None
    enabled = True
    if not role and step["event"] in event_rules:
        gates = [
            1 if gate is None else _resolve(gate, fields)
            for _, presence, gate, _ in event_rules[step["event"]]
            if presence is None or presence in fields
        ]
        if 1 not in gates:
            issue(
                line, "No enabled event-map action. Verify the transfer gate and presence fields."
            )
    if consume and fields.get("sample") == "post":
        issue(line, "Post-NBA levels cannot establish acceptance. Check the pre-edge handshake.")
        return None
    if consume:
        # A logged fire cannot override a simultaneously deasserted ready.
        gates = [k for k in ("fire", "valid", "ready") if k in fields]
        if not rules and "fire" not in fields:
            gates = ["valid", "ready"]
        for gate in gates:
            val = _number(fields.get(gate))
            if val != 1:
                issue(line, "Check consumer " + gate + "=1 or configure --chain-map.", val == 0)
                enabled = False
    if role:
        if "if" in columns:
            gate = _number(fields.get(columns["if"]))
            if gate != 1:
                issue(
                    line,
                    "Mapped stage disabled or unknown. Look for an enabled transfer.",
                    gate == 0,
                )
                enabled = False
        if not enabled:
            return None
        for name, ref in columns.items():
            if name == "if":
                continue
            val = ref if isinstance(ref, int) else _number(fields.get(ref))
            if val is None:
                issue(line, "Check missing/unknown mapped " + name + " field " + ref)
                enabled = False
            elif known.setdefault(name, val) != val:
                issue(line, "Mapped " + name + " differs from the earlier stage.", True)
        return role if enabled else None


def self_check(capture, steps):
    """Keep sample matches, gaps and contradictions distinct from path completeness."""
    validate_self_check(steps)
    fmt = capture.summary()["format"]
    if fmt not in ("log", "jsonl"):
        raise ValueError("Use sampled logs or JSONL. VCD changes cannot establish sampled edges.")
    issues, timeline = [], []

    def issue(line, detail, conflict=False):
        status = "contradicted" if conflict else "unknown"
        issues.append({"line": line, "status": status, "detail": detail})

    try:
        rows, window = _read(capture, {s["line"] for s in steps}, issue)
    except OSError:
        return {
            "status": "stale",
            "partial": True,
            "timeline": [],
            "warnings": ["Reopen the capture."],
        }
    weak = sorted({r["weak_time_field"] for r in rows.values() if "weak_time_field" in r})
    if weak:
        window["weak_time_fields"] = weak
    rules = getattr(capture, "chain_rules", {})
    event_rules = getattr(capture, "event_rules", {})
    previous = None
    previous_line = 0
    mapped = set()
    known = {}
    roles = [s["role"] for s in steps]
    missing = [r for r in ("source", "consume", "terminal") if r not in roles]
    if roles[0] != "source" or roles[-1] != "terminal" or "consume" not in roles[1:-1]:
        issue(steps[0]["line"], "Start at source, include the accepted consume, end at terminal.")
    for i, step in enumerate(steps):
        line = step["line"]
        if (
            step["role"] == "source"
            and i != 0
            or step["role"] == "terminal"
            and i != len(steps) - 1
        ):
            issue(line, "Only the first row can be source and only the last can be terminal.")
        if line <= previous_line:
            issue(line, "Use distinct sampled rows in physical order.", True)
        previous_line = line
        row = rows.get(line)
        current = _observe(step, row, fmt == "jsonl", issue)
        if previous is not None:
            _handoff(step, previous, current, issue)
        previous = current
        stage = _stage(step, current[0], rules, event_rules, known, issue)
        if stage:
            if (
                stage == "consume"
                and mapped - {"consume"}
                or stage == "transform"
                and "report" in mapped
            ):
                issue(line, "Mapped order must follow consume, transform, report.", True)
            mapped.add(stage)
        point = {"line": line, "role": step["role"], "time": row["time"] if row else None}
        if current[2]:
            point["clock"] = current[2]
        if current[3]:
            point["sample"] = current[3]
        timeline.append(point)
    missing.extend("mapped_" + r for r in sorted({r for r, _ in rules.values()} - mapped))
    if not capture.fresh():
        return {
            "status": "stale",
            "partial": True,
            "timeline": [],
            "warnings": ["Reopen the capture."],
        }
    issues.sort(key=lambda p: p["status"])
    for point in timeline:
        point["status"] = next(
            (p["status"] for p in issues if p["line"] == point["line"]), "matched"
        )
    counts = Counter(p["status"] for p in issues)
    status = "consistent_on_samples"
    if counts["contradicted"]:
        status = "contradicted"
    elif issues or missing:
        status = "inconclusive"
    out = {
        "status": status,
        "partial": bool(missing or counts["unknown"]),
        "timeline": timeline,
        "window": window,
        "missing": missing,
        "issues": [],
        "issue_counts": dict(counts),
        "scope": (
            "Selected claims only. Roles and field semantics are proposed. Matching samples "
            "cannot prove causality, a unique writer or completeness. Check skipped edges, "
            "guards, transforms, NBA priority and alternate sources in RTL."
        ),
    }
    for item in issues[:24]:
        out["issues"].append(item)
        if _size(out) > 13400:
            out["issues"].pop()
            break
    if len(out["issues"]) < len(issues):
        out.update(truncated=True, partial=True, omitted_issues=len(issues) - len(out["issues"]))
    return out
