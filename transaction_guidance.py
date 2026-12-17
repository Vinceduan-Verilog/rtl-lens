"""Small, optional evidence packets on common diagnostic paths."""

from copy import deepcopy

from transaction_chain import chain
from transaction_edges import enrich, standalone
from transaction_proof import proof
from transaction_trace import _size

_AUTO_BYTES = 1 << 20
_NEXT = {"name": "transaction_chain", "arguments": {}}


def _portable(value):
    """Keep wide integers exact in clients that decode JSON numbers as doubles."""
    if isinstance(value, dict):
        return {k: _portable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_portable(v) for v in value]
    if type(value) is int and value >= (1 << 53):
        return str(value)
    return value


def verified_chain(capture, claims=None, clock_line=None, **options):
    """Keep query-specific verdicts out of the shared chain cache."""
    out = chain(capture, **options)
    if out["status"] in ("indexing", "seeking"):
        if claims:
            out["next_call"]["arguments"]["claims"] = _portable(claims)
        if clock_line is not None:
            out["next_call"]["arguments"]["clock_line"] = clock_line
        return out
    if out["status"] == "stale":
        return out
    if clock_line is not None:
        return _portable(standalone(capture, out, clock_line))
    enrich(out)
    out["proof"] = proof(out, claims)
    out = _portable(out)
    if _size(out) > 13900:
        for event in out["timeline"]:
            event.pop("raw", None)
        out["raw_omitted"] = True
    for field in ("checks", "other_early_replays", "first_observations"):
        if _size(out) <= 13900:
            break
        out.pop(field, None)
        out["truncated"] = True
    if _size(out) > 13900:
        out["proof"].pop("events", None)
        out["truncated"] = True
    for field in ("ownership_lifecycle", "edge_semantics", "clock_crossing"):
        if _size(out) <= 13900:
            break
        if field in out:
            out.pop(field)
            out.setdefault("omitted", []).append(field)
    return out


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


def _digest(result, detailed):
    packet = dict(status=result["status"], partial=result["partial"], next_call=deepcopy(_NEXT))
    if result["status"] in ("indexing", "seeking"):
        packet["next_call"] = result["next_call"]
        return packet
    if result["status"] != "found":
        packet["gaps"] = result.get("gaps", result.get("warnings", []))[:2]
        return packet
    audit = proof(result)
    enrich(result)
    packet.update(
        scope="One selected replay. The first global anomalies can involve other requests.",
        time_unit=result["time_unit"],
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
    return packet


def _defer(reason, active=False):
    packet = dict(status="deferred", partial=True, reason=reason)
    if not active:
        packet["next_call"] = deepcopy(_NEXT)
    return packet


def _automatic(capture, detailed):
    scan = getattr(capture, "transaction_scan", None)
    if not capture.fresh():
        return dict(
            status="stale", partial=True, reason="Capture changed. Rebind before using evidence."
        )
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
    return _digest(chain(capture), detailed)


def attach_evidence(capture, name, args, out, maximum):
    """Never evict original rows, source hints or continuation tokens."""
    if (
        capture is None
        or not hasattr(capture, "chain_rules")
        or name not in ("debug_start", "trace_events", "fault_trace", "assertion_check")
        or out.get("status") == "stale"
        or out.get("state") in ("running", "building", "error")
    ):
        return out
    if name == "trace_events" and (
        not args.get("tail") or any(args.get(k) for k in ("terms", "start", "end", "from_line"))
    ):
        return out
    if name == "assertion_check" and out.get("status") != "violated":
        return out
    key = "transaction_evidence"
    room = maximum - _size(out) - len(key) - 4
    if room < 150:
        return out
    try:
        packet = _portable(_automatic(capture, name != "debug_start"))
    except (ValueError, OSError, OverflowError):
        packet = _defer("Unable to derive automatic evidence. Check the explicit result.")
    if _size(packet) > room and packet["status"] == "found":
        packet["condensed"] = True
        for field in (
            "payload_views",
            "requests",
            "verify",
            "review",
            "first",
            "other_early_replays",
            "links",
            "edge_semantics",
            "ownership_lifecycle",
            "clock_crossing",
        ):
            if _size(packet) <= room:
                break
            packet.pop(field, None)
    if _size(packet) > room:
        packet = _select(packet, "status", "next_call", "partial")
        packet["condensed"] = True
    if _size(packet) <= room:
        out[key] = packet
    return out
