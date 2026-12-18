"""Small, optional evidence packets on common diagnostic paths."""

import sqlite3
from copy import deepcopy

from numeric_evidence import numeric_diff
from transaction_assertions import report as assertion_report
from transaction_chain import chain
from transaction_edges import enrich, standalone
from transaction_proof import proof
from transaction_review import coverage, stages
from transaction_review import review as review_path
from transaction_trace import _size

_AUTO_BYTES = 1 << 20
_NEXT = {"name": "transaction_chain", "arguments": {}}
_CONTROL_COST = len(',"terminal_control":')
_DETAILS = ("checks", "other_early_replays", "first_observations")


def _portable(value):
    """Keep wide integers exact in clients that decode JSON numbers as doubles."""
    if isinstance(value, dict):
        return {k: _portable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_portable(v) for v in value]
    if type(value) is int and value >= (1 << 53):
        return str(value)
    return value


def _control(reader, result, packet, budget):
    """Keep reader-specific source evidence out of cached measurement results."""
    if reader is None or not result.get("clock_crossing", {}).get("anchored") or budget < 700:
        return
    from control_reader import control_reader
    from terminal_control import terminal_control

    try:
        with control_reader(reader) as source:
            if source is None:
                return
            control = terminal_control(source, result, budget=budget)
    except (sqlite3.Error, OSError, ValueError):
        return
    if control:
        packet["terminal_control"] = _portable(control)


def _source_room(out):
    """Protect the explicit claims, timeline and clock evidence before an RTL lookup."""
    core = _portable(out)
    for event in core["timeline"]:
        event.pop("raw", None)
    for key in _DETAILS:
        core.pop(key, None)
    core["proof"].pop("events", None)
    core.update(raw_omitted=True, truncated=True)
    return min(4000, 13900 - _size(core) - _CONTROL_COST)


def _claim_differences(out):
    """Use spare bytes only. Never displace a verdict, clock evidence or timeline."""
    room = None
    for name, result in out["proof"]["claims"].items():
        if result["status"] != "contradicted" or not name.endswith(
            ("_data", "_addr", "_slot", "_id", "_stream")
        ):
            continue
        diff = numeric_diff(result["expected"], result["observed"])
        if diff is None:
            continue
        if room is None:
            room = 13900 - _size(out)
        cost = len(',"numeric_diff":') + _size(diff)
        if cost <= room:
            result["numeric_diff"] = diff
            room -= cost
    return out


def verified_chain(
    capture, claims=None, clock_line=None, review=False, check=False, reader=None, **options
):
    """Keep query-specific verdicts out of the shared chain cache."""
    out = chain(capture, **options)
    if out["status"] in ("indexing", "seeking"):
        if review or check:
            out["next_call"]["arguments"]["review" if review else "check"] = True
        if claims:
            out["next_call"]["arguments"]["claims"] = _portable(claims)
        if clock_line is not None:
            out["next_call"]["arguments"]["clock_line"] = clock_line
        return out
    if out["status"] == "stale":
        return out
    if clock_line is not None:
        return _portable(standalone(capture, out, clock_line))
    assertions = assertion_report(capture.transaction_scan, check)
    if check:
        return _portable(
            {
                "status": assertions["status"],
                "partial": assertions["partial"],
                "timeline": [],
                "assertions": assertions,
                "scan": out["scan"],
                "time_unit": out["time_unit"],
                "scope": "Scanned ledger across slots. Inspect assumptions, trigger counts and unknowns.",
                "next": "For a SystemVerilog slot checker use transaction_chain(monitor={}) and bind the actual accept and final retirement signals.",
            }
        )
    enrich(out)
    out["proof"] = proof(out, claims)
    if review:
        view = _portable(review_path(out, out["proof"], assertions))
        _control(reader, out, view, 4000)
        if comparison := _payload(out["proof"]):
            view["payload_views"] = _portable(comparison)
        for name in (
            "timeline",
            "verify_in_rtl",
            "payload_views",
            "independent",
            "terminal_control",
            "assertions",
            "clock_samples",
            "selected",
        ):
            if _size(view) <= 13900:
                break
            if name in view:
                if name == "timeline":
                    view["timeline"] = []
                else:
                    view.pop(name)
                view.setdefault("omitted", []).append(name)
                view["truncated"] = True
        return _claim_differences(view)
    out["completeness"] = coverage(out, out["proof"])
    out["assertions"] = assertions
    if reader is not None and out.get("clock_crossing", {}).get("anchored"):
        _control(reader, out, out, _source_room(out))
    out = _portable(out)
    if _size(out) > 13900:
        for event in out["timeline"]:
            event.pop("raw", None)
        out["raw_omitted"] = True
    for field in _DETAILS:
        if _size(out) <= 13900:
            break
        out.pop(field, None)
        out["truncated"] = True
    if _size(out) > 13900:
        out["proof"].pop("events", None)
        out["truncated"] = True
    for field in ("terminal_control", "edge_semantics", "ownership_lifecycle", "clock_crossing"):
        if _size(out) <= 13900:
            break
        if field in out:
            out.pop(field)
            out.setdefault("omitted", []).append(field)
            out["truncated"] = True
    return _claim_differences(out)


def _select(record, *keys):
    return {key: record[key] for key in keys if key in record}


def _first(chain_result):
    """Selection, acceptance and later retirement can be different events."""
    first = {}
    for name, row in chain_result.get("first_observations", {}).items():
        item = _select(row, "slot", "line", "time", "survivors", "busy")
        for key in ("owner", "retired", "previous", "survivor"):
            if key in row:
                record = row[key]
                item[key] = _select(record, "id", "stream", "slot")
                if "retire" in record:
                    item[key]["retire_time"] = record["retire"]["time"]
        first[name] = item
    return first


def _steps(result):
    for point in result["timeline"]:
        yield _select(
            point,
            "action",
            "provisional",
            "line",
            "time",
            "id",
            "stream",
            "slot",
            "addr",
            "beat",
            "data",
            "busy",
            "key",
        )


def _payload(audit):
    """Exact numeric views, without inferring an RTL field width."""
    if audit["links"].get("matches_return") is not False:
        return None
    events = audit["events"]
    values = [int(events[k]["data"], 16) for k in ("replay", "return")]
    parts = {
        "order": ["replay", "paired_return"],
        "unsigned": values,
        "check": "Confirm slices, units and the downstream computation in RTL before interpreting these views.",
    }
    for width in (8, 16, 32, 64):
        if max(values) >= 1 << width:
            parts["low_" + str(width)] = [v & ((1 << width) - 1) for v in values]
    return parts


def _reminder(result):
    hints = [
        "Keep first selection risk separate from accepted overlap. Bind responses to the accepting line, even on ID reuse.",
        "Check legal same-edge release, the surviving request and any later reuse. Separate selection, acceptance and pre-edge reads.",
    ]
    if result["consume_observed"]:
        hints.append(
            "Verify the handshake and recompute the downstream condition with both payloads. Distinguish nonblocking updates from later sampled reports."
        )
    else:
        hints.append("Consumption is unconfirmed. Do not infer it from retirement.")
    hints.append(
        "Cite measured lines separately from RTL inferences. Equal data alone cannot prove the RAM writer."
    )
    return hints


def _digest(result, detailed, scan, reader, room):
    packet = {
        "status": result["status"],
        "partial": result["partial"],
        "next_call": deepcopy(_NEXT),
    }
    if result.get("scan", {}).get("confidence"):
        packet["confidence"] = result["scan"]["confidence"]
    if result["status"] in ("indexing", "seeking"):
        packet["next_call"] = result["next_call"]
        return packet
    if result["status"] != "found":
        packet["gaps"] = result.get("gaps", result.get("warnings", []))[:2]
        if result["status"] == "no_match":
            # A scan can witness ownership conflicts even without a replay.
            packet["next_call"]["arguments"]["check"] = True
            packet.update(
                time_unit=result["time_unit"],
                first=_first(result),
                counts=result["counts"],
                assertions=assertion_report(scan, False),
            )
        return packet
    enrich(result)
    audit = proof(result)
    packet["next_call"]["arguments"]["review"] = True
    packet["completeness"] = coverage(result, audit)
    packet["assertions"] = assertion_report(scan, False)
    packet["path"] = stages(result, audit)
    packet["before_reporting"] = (
        "Address each observed stage, not just endpoints. Start with transaction_chain(review=true). "
        "Check counts via transaction_chain(check=true). Separate scan examples, the selected path, "
        "same-edge updates, CDC transfers and software reads. Label inference and gaps."
    )
    packet.update(
        scope="One selected replay. The first global anomalies can involve other requests.",
        time_unit=result["time_unit"],
        counts=result["counts"],
        first=_first(result),
        steps=list(_steps(result)),
        ownership_lifecycle=result["ownership_lifecycle"],
        edge_semantics=result["edge_semantics"],
        clock_crossing=result["clock_crossing"],
        requests=audit["requests"],
        links=audit["links"],
        consume_observed=result["consume_observed"],
        review=_reminder(result),
        gaps=result["gaps"][:2],
    )
    if "other_early_replays" in result:
        packet["other_early_replays"] = [
            _select(row, "slot", "id", "addr", "line", "time", "retire")
            for row in result["other_early_replays"]
        ]
    packet["verify"] = (
        "Before concluding use transaction_chain(claims={...}) to test proposed accept lines, addresses and event times. Inspect proof.claims."
    )
    if detailed:
        comparison = _payload(audit)
        if comparison:
            packet["payload_views"] = comparison
    # Bound the source lookup by the space left after the measured path.
    free = room - _size(_portable(_priority(packet))) - _CONTROL_COST
    _control(reader, result, packet, min(3000, free))
    return packet


def _defer(reason, active=False):
    packet = {"status": "deferred", "partial": True, "reason": reason}
    if not active:
        packet["next_call"] = deepcopy(_NEXT)
    return packet


def _automatic(capture, detailed, reader, room):
    scan = getattr(capture, "transaction_scan", None)
    if not capture.fresh():
        return {
            "status": "stale",
            "partial": True,
            "reason": "Capture changed. Rebind before using evidence.",
        }
    if scan is not None:
        if (
            scan.stream.ledger.slot is not None
            or scan.source == "inline"
            or scan.stream.ledger.offset
        ):
            return _defer(
                "A filtered scan is active. Finish it before changing its scope.", active=True
            )
        if scan.resumable:
            return _defer(
                "Continue the active scan with its original cursor and arguments.", active=True
            )
    if capture.summary()["bytes"] > _AUTO_BYTES and (
        scan is None or (None, None) not in scan.chain_cache
    ):
        return _defer("Large capture. Use the explicit call to scan or restore it.")
    result = chain(capture)
    return _digest(result, detailed, capture.transaction_scan, reader, room)


def _priority(packet):
    """One rendering of each stage, independent of the raw tail's page size."""
    summary = _select(
        packet,
        "status",
        "partial",
        "confidence",
        "next_call",
        "time_unit",
        "consume_observed",
        "path",
        "assertions",
        "counts",
        "terminal_control",
    )
    summary.update(
        condensed=True,
        before_reporting="Use transaction_chain(check=true) for ledger counts. Verify ownership, consumption and same-edge updates in RTL.",
    )
    return summary


def _fit(packet, room):
    """Add whole evidence groups only. Never abbreviate an identifier or time."""
    if _size(packet) <= room:
        return packet
    summary = _priority(packet) if packet["status"] == "found" else {}
    if not summary or _size(summary) > room:
        summary = _select(packet, "status", "partial", "confidence", "next_call")
        summary["condensed"] = True
        if _size(summary) > room:
            return None

    def include(**fields):
        if _size({**summary, **fields}) <= room:
            summary.update(fields)
            return True
        return False

    if "time_unit" in packet and not include(time_unit=packet["time_unit"]):
        return summary
    if "path" in packet and "path" not in summary:
        path = packet["path"]
        if not include(path=path):
            # Prefer independent firsts and the full selected sequence to
            # partial clock or timeline lists that look like complete paths.
            include(path_omitted=True, path=_select(path, "scan_examples_only"))
            if "path" in summary:
                include(path=dict(summary["path"], selected=path["selected"]))
            if "selected" not in summary.get("path", {}):
                life = _select(packet["ownership_lifecycle"], "prior_release", "release")
                if life:
                    include(ownership_lifecycle=life)
                consume = next((p for p in packet["steps"] if p["action"] == "consume"), None)
                if consume:
                    include(consume=consume)
        include(consume_observed=packet["consume_observed"])
    for key in ("assertions", "counts", "gaps", "reason"):
        if key in packet and key not in summary:
            include(**{key: packet[key]})
    if "path" not in packet:
        if packet.get("first"):
            include(first=packet["first"])
        return summary
    if summary.get("path") == packet["path"]:
        include(completeness=packet["completeness"])
    # Avoid filling the remaining space with duplicate timelines and clock samples.
    peers = _select(packet["ownership_lifecycle"], "independent_replay", "other_early_replays")
    if peers:
        include(independent=peers)
    if "payload_views" in packet:
        include(payload_views=packet["payload_views"])
    include(requests=packet["requests"])
    return summary


def guide_request(name, args, out):
    if out.get("state") in ("running", "building", "error") or out.get("status") == "stale":
        return False
    if name == "overview":
        return not any(args.get(k) for k in ("module", "file", "top", "offset"))
    if name == "trace_events":
        return args.get("tail") and not any(
            args.get(k) for k in ("terms", "start", "end", "from_line")
        )
    if name == "assertion_check":
        return out.get("status") == "violated"
    return name in ("debug_start", "fault_trace")


def attach_evidence(capture, name, args, out, maximum, reader=None):
    """Never evict original rows, source hints or continuation tokens."""
    if not hasattr(capture, "chain_rules") or not guide_request(name, args, out):
        return out
    key = "transaction_evidence"
    room = maximum - _size(out) - len(key) - 4
    if room < 150:
        return out
    try:
        detailed = name not in ("overview", "debug_start")
        packet = _portable(_automatic(capture, detailed, reader, room))
    except (ValueError, OSError, OverflowError):
        packet = _defer("Unable to derive automatic evidence. Check the explicit result.")
    packet = _fit(packet, room)
    if packet is not None:
        out[key] = packet
    return out
