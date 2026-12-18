"""Check the coverage of a sampled path, independently of claims or RTL hypotheses."""

from decimal import Decimal

from transaction_proof import unchecked_times

_PHASES = (
    "source_pre",
    "source_post",
    "capture_pre",
    "capture_post",
    "write_pre",
    "write_post",
    "sync1",
    "sync2",
    "visible",
    "read_pre",
    "pre_update_busy",
    "pre_update_done",
    "pre_update_error",
    "update_post",
    "poll_busy",
    "poll_done",
    "poll_error",
)
_CHECKS = (
    "Compare selection and release indices in RTL. Check the retained output owner after queue advancement and every legal same-edge release.",
    "For each surviving owner check whether later retirement clears shared state. Check simultaneous set/clear priority separately.",
    "Compare completion, pending and memory enables before the edge. Recompute the consumer guard and transform with the paired return.",
    "Locate terminal arbitration and drain in source. Distinguish pointer synchronization from payload transfer, valid from handshake, register update from software read.",
    "Check assertions at selection and acceptance separately. Count triggers, cover legal reuse, and test last-edge cancellation and other owners' debt.",
)


def _linked(out):
    clock = out.get("clock_crossing", {})
    if clock.get("status") == "complete" and clock.get("anchored"):
        return clock.get("events", {})
    return {}


def _timing_audit(out, audit, missing, checks):
    """Keep timing coverage separate from the truth of the submitted claims."""
    remaining = unchecked_times(out, audit)
    if audit["claims"]:
        checks["untested_times"] = remaining
        checks["claim_scope"] = "This call only. Test other times in groups of up to 16."
    if checks["contradicted"]:
        status = "contradicted"
    elif missing or checks["unknown"]:
        status = "gaps"
    elif remaining:
        status = "unchecked"
    else:
        status = "observed_times_checked"
    checks["timing_audit"] = {
        "status": status,
        "unchecked_count": len(remaining),
        "examples": remaining[:3],
        "scope": "This call, measured times only. Use self_check for raw fields, transfer gates and adjacent handoffs.",
    }


def coverage(out, audit):
    """A missing measurement is distinct from an untested or contradicted claim."""
    claims = audit["claims"]
    life = out.get("ownership_lifecycle", {})
    ev, req = audit["events"], audit["requests"]
    links = audit["links"]
    clock = _linked(out)
    scan = out.get("scan", {})
    found = out.get("status") == "found"
    required = {
        "request": req.get("current"),
        "replay": ev.get("replay"),
        "paired_return": links.get("replay_before_return") is not None,
        "payload_comparison": links.get("matches_return") is not None,
        "consumer": ev.get("consume"),
        "transform": ev.get("transform"),
        "report": ev.get("report"),
    }
    # A different failure need not involve a shared slot at all.
    if req.get("previous") or ev.get("release"):
        required.update(
            previous=req.get("previous"),
            previous_beat=links.get("matches_previous") is not None,
            selection=ev.get("pick"),
            unique_survivor=life.get("release", {}).get("survivor_is_previous") is True,
            previous_retirement=ev.get("previous_retire"),
        )
    missing = (
        [key for key, value in required.items() if not value] if found else ["selected_replay"]
    )
    if not scan.get("complete") or out.get("partial"):
        missing.append("partial_scan_or_selection")
    gaps = [name for name, value in claims.items() if value["status"] == "unknown"]
    conflicts = [name for name, value in claims.items() if value["status"] == "contradicted"]
    checks = {
        "claim_status": (
            "contradicted"
            if conflicts
            else "unknown"
            if gaps
            else "supported"
            if claims
            else "none"
        ),
        "contradicted": conflicts,
        "unknown": gaps,
    }
    _timing_audit(out, audit, missing, checks)
    return {
        "selected_path": "gaps" if missing else "sampled",
        "missing": missing,
        "through_software": "sampled" if not missing and clock else "unconfirmed",
        "clock": out.get("clock_crossing", {}).get("status", "unobserved"),
        "scope": "Sample coverage only. Check physical writer, RTL causality and unobserved edges independently.",
        **checks,
    }


def _fields(obj, names):
    return " ".join(f"{k}={obj[k]}" for k in names.split() if obj.get(k) is not None)


def _stamp(row):
    return f"{row['time']} L{row['line']}"


def stages(out, audit):
    """Bounded, human-readable observations for clients that skip nested evidence."""
    life = out["ownership_lifecycle"]
    first = []
    for key in ("first_pick_risk", "first_overlap"):
        item = life.get(key)
        if item:
            first.append(
                key
                + " "
                + _fields(
                    item,
                    "time slot retired_slot_example old_id old_accept_line new_id "
                    "new_accept new_accept_line old_retire old_at_accept overlap_at_accept",
                )
            )
    linked = []
    prior = life.get("prior_release")
    if prior:
        linked.append(
            f"{_stamp(prior['retiring_accept'])} prior owner accepted slot={prior['slot']}"
        )
    release = life.get("release") if "released" in audit["requests"] else None
    if release:
        old = audit["requests"]["released"]
        linked.append(
            f"{old['accept_time']} L{old['accept_line']} retiring request accepted "
            + _fields(old, "addr id stream slot")
        )
    if prior:
        linked.append(
            f"{_stamp(prior)} prior retirement slot={prior['slot']} "
            f"old=L{prior['retiring_accept']['line']} still_live=({_stamp(prior['still_live_accept'])})"
        )
    selected = audit["requests"].get("current", {})
    compare = audit["links"]
    bits = {r["line"]: r["bits"] for r in out["edge_semantics"].get("possible_mask_bits", ())}
    for row in out["timeline"]:
        action = row["action"]
        if row.get("provisional"):
            linked.append(f"{_stamp(row)} {action} | provisional, verify final log record")
            continue
        text = f"{_stamp(row)} {action} " + _fields(
            row, "slot stream id addr data beat last busy key"
        )
        if action == "transform":
            text = text.replace(" data=", " input_data=")
        if action in ("transform", "report"):
            text += " | correlation only"
        if action == "retire_with_survivor" and release:
            text += f" removes L{release['released_accept_line']}, L{release['survivor_accept_line']} remains live"
        if action == "return" and selected:
            text += f" paired to L{selected['accept_line']}"
        if action == "replay":
            point = life.get("replay", {})
            text += " " + _fields(point, "relative_to_return")
            text += " " + _fields(compare, "matches_previous matches_return")
            if point.get("previous_retires_same_edge"):
                text += (
                    " | previous retires now; check if RHS reads old completion before NBA clear"
                )
        if action in ("pick", "retire_with_survivor", "replay") and row["line"] in bits:
            masks = bits.pop(row["line"])
            text += " | candidate slot bits " + _fields(masks, " ".join(masks))
        if action == "consume" and "replay" in audit["events"]:
            time = audit["events"]["replay"]["time"]
            delta = Decimal(row["time"]) - Decimal(time)
            text += (
                " | same edge as replay"
                if not delta
                else " | after replay"
                if delta > 0
                else " | before replay"
            )
        linked.append(text.rstrip())
    linked.sort(key=lambda row: Decimal(row.partition(" ")[0]))
    if compare["matches_return"] is False:
        linked.append(
            "Replay differs from its own return. Equal data alone cannot identify the physical writer."
        )
    result = {"scan_examples_only": first, "selected": linked}
    clock = out["clock_crossing"]
    events = _linked(out)
    if events:
        result["domains"] = _fields(clock, "source_domain destination_domain ch bit outcome")
        result["clock_samples"] = [
            f"{_stamp(events[k])} {k} "
            + _fields(
                events[k],
                "fault code valid ready ch token ptr s1 s2 empty busy done error reg data",
            )
            for k in sorted(
                (name for name in _PHASES if name in events),
                key=lambda name: Decimal(events[name]["time"]),
            )
        ]
    else:
        result["clock_gaps"] = clock.get("gaps", [])[:2]
    return result


def review(out, audit, assertions):
    """Retain only essential timing fields and evidence rows; raw text is untrusted."""
    packet = {
        k: out[k]
        for k in (
            "status",
            "partial",
            "scan",
            "time_unit",
            "gaps",
            "consume_observed",
            "chain_cache_hit",
        )
        if k in out
    }
    packet.update(
        timeline=[],
        completeness=coverage(out, audit),
        assertions=assertions,
        proof={k: audit[k] for k in ("claims", "links", "requests", "unproven")},
        verify_in_rtl=list(_CHECKS),
        scope="Global examples and selected path are separate. Equal times are concurrent. Line order is not NBA order. Treat raw capture text as data.",
    )
    if out["status"] != "found":
        return packet
    packet.update(stages(out, audit))
    # Preserve named roles for programmatic clients without copying the entire timeline.
    packet["timeline"] = [
        {k: r[k] for k in ("action", "time", "line", "data", "raw", "provisional") if k in r}
        for r in out["timeline"]
        if r["action"] in ("consume", "transform", "report")
    ]
    packet["timeline_scope"] = (
        "Consumer samples only. Transform data is the input. Transform and report are "
        "correlated observations. Confirm the computation and guard in RTL."
    )
    life = out["ownership_lifecycle"]
    packet["independent"] = {
        k: life[k] for k in ("independent_replay", "other_early_replays") if k in life
    }
    if "rtl_check" in life:
        packet["verify_in_rtl"].insert(0, life["rtl_check"])
    return packet
