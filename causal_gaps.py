"""Compare explicit log-line references with a bounded capture review."""

from decimal import Decimal


def _group(points, *, partial=False):
    # Never treat a byte offset, a simulator source location or a timestamp
    # as a physical log line, even when its number happens to match a claim.
    rows = set()
    offsets = set()
    for point in points:
        line = point.get("line")
        if type(line) is int and line > 0:
            rows.add(line)
        else:
            partial = True
            if point.get("byte") is not None:
                offsets.add(point["byte"])
    group = {"lines": rows}
    if offsets:
        group["byte_offsets"] = sorted(offsets)
    if partial:
        group["partial"] = True
    return group


def _crossing(groups, cdc):
    observed = cdc.get("status") == "observed" and "consume" in cdc
    if "write" in cdc:
        groups["write"] = _group([cdc["write"]], partial=not observed)
    waiting = "wait" if observed else "prior_samples"
    points = cdc.get("not_consumed" if observed else "prior_samples", [])
    # With no read handshake, sampled_cdc can also list the final candidate
    # among its prior samples. Do not require two citations to the same row.
    points = [p for p in points if p != cdc.get("read_candidate")]
    if points or cdc.get("omitted"):
        groups[waiting] = _group(points, partial=not observed or bool(cdc.get("omitted")))
        if cdc.get("omitted"):
            groups[waiting]["omitted"] = cdc["omitted"]
    if not observed:
        if "read_candidate" in cdc:
            groups["read_candidate"] = _group([cdc["read_candidate"]], partial=True)
        return

    consume = cdc["consume"]
    groups["consume"] = _group([consume])
    nearby = cdc.get("nearby", {})
    for name, keys in (
        ("upstream", ("earlier_handshake", "before_write", "same_write_tick")),
        ("same_read_tick", ("same_read_tick",)),
        ("downstream", ("read_setup_candidate", "read_post", "read_response")),
    ):
        points = [nearby[key] for key in keys if key in nearby]
        if points:
            incomplete = name == "downstream" and "read_response" not in nearby
            groups[name] = _group(points, partial=incomplete)
    post = nearby.get("next_post")
    if post:
        # The first nearby post probe may be several clocks later.
        timed = "time" in post and "time" in consume
        later = timed and Decimal(post["time"]) > Decimal(consume["time"])
        groups["post"] = _group([post], partial=not timed or later)
        if later:
            groups["post"]["later_tick"] = True


def _actions(groups, cdc, check, limited):
    needs_review = {k for k, v in groups.items() if v["missing"] or v.get("partial")}
    steps = []
    if check == "contradicted":
        steps.append("Resolve contradicted self_check claims against raw samples.")
    if any("byte_offsets" in g for g in groups.values()):
        steps.append("Recover physical line numbers from the start of the capture.")
    if cdc.get("status") == "partial" or needs_review & {"write", "wait", "consume"}:
        steps.append("Check the write token, any stalls and pre-edge valid=ready=1.")
    if needs_review & {"report", "fatal"}:
        steps.append("Check the raw severity line, timestamp and reporter guard in this build.")
    if needs_review & {"post", "downstream", "same_read_tick"}:
        steps.append("Check same-edge NBA updates and trace the downstream value in RTL.")
    if cdc.get("omitted"):
        steps.append("Inspect the omitted raw samples between write and read.")
    if limited:
        steps.append("Check the capture outside this window for earlier transfers or resets.")
    if check == "inconclusive":
        steps.append("Review unresolved self_check issues before linking samples.")
    if "upstream" in needs_review or (not steps and cdc):
        steps.append("Verify launch ownership, synchronization and skipped edges in RTL.")
    if not steps:
        steps.append("Verify which checker ran and whether its guard could stop the simulation.")
    return steps[:3]


def audit(packet, lines, result=None) -> dict:
    """Audit references only. Do not promote hints into transaction verdicts."""
    check = (result or {}).get("status")
    if not packet or "stale" in (packet.get("status"), check):
        return {}
    cdc = packet.get("sampled_cdc", {})
    groups = {}
    _crossing(groups, cdc)
    fatal = packet.get("fatal_in_window")
    first = packet.get("first_report_in_window") or fatal
    for name, report in (("report", first), ("fatal", fatal if fatal != first else None)):
        if report:
            group = groups[name] = _group([report])
            group["severity"] = report["severity"]
            if report.get("provisional"):
                group.update(provisional=True, partial=True)
            if "detail_line" in report:
                group["detail_line"] = report["detail_line"]
    if not groups and not cdc:
        return {}
    candidates = {line for group in groups.values() for line in group["lines"]}
    cited = candidates.intersection(n for n in lines if type(n) is int)
    for group in groups.values():
        rows = group.pop("lines")
        group["mentioned"] = sorted(rows & cited)
        group["missing"] = sorted(rows - cited)

    window = packet.get("window", {})
    limited = window.get("partial") or window.get("scanned", 0) > window.get("cdc_rows", 0)
    missing = any(v["missing"] for v in groups.values())
    partial = bool(
        limited
        or packet.get("unterminated")
        or window.get("time_unit") == "mixed"
        or cdc.get("status") == "partial"
        or any(g.get("partial") for g in groups.values())
        or (result and (result.get("partial") or check != "consistent_on_samples"))
    )
    out = {
        "status": "partial" if partial else "gaps" if missing else "all_mentioned",
        "partial": partial,
        "groups": groups,
        "window": dict(window),
        "scope": (
            "Missing means uncited log lines. The latest sampled crossing, nearby "
            "probes and severity reports may be unrelated. Mentions cannot prove causality "
            "or termination."
        ),
        "next": _actions(groups, cdc, check, limited),
    }
    if check:
        out["self_check"] = check
    if cdc.get("gaps"):
        out["first_cdc_gap"] = cdc["gaps"][0]
    if packet.get("unterminated"):
        out["window"]["unterminated"] = True
    return out
