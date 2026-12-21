"""Turn missing draft evidence into bounded, executable inspection steps."""

import re
from decimal import Decimal

import chain_coverage
import evidence
import reverse_transaction
from reset_barrier import inhibited
from consumption_review import _columns, _SUPPORTED

_ACTION = {
    "earlier": "Check ownership and compare first observation with the first downstream use.",
    "visibility": "Show read-data bits, the blocking gate and the separate accepted sample.",
    "write": "Check accepted producer, pointer and payload.",
    "wait": "Show visible data and why the read did not transfer on each cited edge.",
    "consume": "Identify the actual pre-edge transfer and matching owner.",
    "post": "Show the state delta separately from the transfer.",
    "channel": "Check valid and ready or fire separately for each named channel.",
    "select": "Choose one channel from the raw row. Retry with channels instead of consume_lines.",
    "candidate_wait": "If the candidate read belongs to this update, check these earlier stalls.",
    "neighbor": "Inspect preceding control and address changes. Verify linkage in RTL.",
    "later_post_candidate": "Check the clock and RTL before associating a later state.",
    "unlinked_readbacks": "Check read address, decoded field and first enabled comparison.",
    "anchor_candidates": "Select the affected transaction before retrying with anchor.",
    "consume_candidates": "Confirm pre-edge acceptance before retrying with anchor.",
    "checker": "Find the first enabled comparison in testbench source. Mark unseen timing unknown.",
    "citation": "Check the quoted event against the raw line.",
}
_CONTROL = re.compile(r"(?:^|_|^(?:aw|ar|b|r|w))(?:valid|ready|empty|fire|paired|pop|push|load|"
                      r"init|fence|cut|start|enable|accept|publish|commit|done|last|stop)$", re.I)


def _controls(row):
    try:
        label, fields = _columns(row["text"])
    except (ValueError, RecursionError):
        return None
    if not label or inhibited(label, fields):
        return None
    return {k: v for k, v in fields.items()
            if _CONTROL.search(k) and isinstance(v, str) and v in ("0", "1")}


def _window(group, rows, times, limited):
    if not all(n in times for n in group):
        return
    stamps = [times[n] for n in group]
    low, high = min(stamps), max(stamps)
    hits = [rows[n] for n, t in times.items() if low <= t <= high]
    for tail in ((True,) if limited else (False, True)):
        page = evidence._page(hits[-32:] if tail else hits[:32], tail, ())
        if set(group).issubset(r["line"] for r in page if not r.get("clipped")):
            return {"name": "trace_events", "arguments": {
                "start": format(low, "f"), "end": format(high, "f"), "limit": 32, "tail": tail}}


def plan(samples, args, out, *, raw=None):
    """Only cite trusted rows. No new scan and no implied linkage across a gap."""
    coverage = out["coverage"]
    hints = coverage.get("hints", {})
    unresolved = coverage.get("unresolved", [])
    rows = {r["line"]: r for r in samples}
    all_rows = {r["line"]: r for r in raw} if raw is not None else rows
    times = {n: Decimal(r["time"]) for n, r in all_rows.items()
             if re.fullmatch(evidence._NUMBER, r.get("time") or "")}
    seen = chain_coverage._mentions(args["draft"])
    items, used = [], set()

    def add(stage, lines, **extra):
        lines = sorted({n for n in lines if n in rows and n not in used})
        if not lines:
            return
        used.update(lines)
        # Split very long runs. The result still needs a physical-line check:
        # many simultaneous records can have exactly the same timestamp.
        for pos in range(0, len(lines), 6):
            group = lines[pos:pos + 6]
            item = dict(stage=stage, lines=group, check=_ACTION.get(stage, _ACTION["citation"]), **extra)
            if "requested" in item:
                item["requested"] = [[n, ch] for n, ch in item["requested"] if n in group]
            call = _window(group, all_rows, times, out["window"].get("limited"))
            if call:
                item["call"] = call
            if stage in ("wait", "candidate_wait", "consume", "neighbor", "channel"):
                for n in group:
                    gates = _controls(rows[n])
                    if gates:
                        item.setdefault("controls", {})[str(n)] = dict(list(gates.items())[:5])
            items.append(item)

    add("earlier", [p["line"] for p in out.get("first", {}).get("earlier", [])])
    stages = coverage.get("stages", {})
    for stage in ("wait", "write", "consume", "post"):
        missed = stages.get(stage, {}).get("missing", [])
        if stage == "wait" and "visible_without_accept" in unresolved:
            missed = missed + hints.get("visible_without_accept", [])
        add(stage, missed)
    for key in ("anchor_candidates", "consume_candidates", "later_post_candidate", "unlinked_readbacks"):
        lines = hints.get(key, [])
        if isinstance(lines, int):
            lines = [lines]
        if key == "unlinked_readbacks":
            lines = [n for n in lines if n not in seen]
        add(key, lines)
    candidates = hints.get("consume_candidates", [])
    if (len(candidates) == 1 and candidates[0] in rows and raw
            and not out.get("reverse", {}).get("consume_candidates_omitted")):
        tick = candidates[0]
        probe = reverse_transaction.trace(raw, [tick], anchor=tick)
        if probe.get("write") and probe.get("consume", {}).get("line") == tick:
            add("candidate_wait", [p["line"] for p in probe.get("not_consumed", [])],
                candidate=tick)
    vis = out.get("segments", {}).get("visibility", {})
    if vis.get("gaps"):
        add("visibility", [p["line"] for p in vis["gaps"]])
    for n, names in hints.get("select_channels", []):
        add("select", [n], choices=names)
    missing_names = hints.get("channel_not_named", [])
    if missing_names:
        add("channel", [n for n, _ in missing_names], requested=missing_names)
    for stage in out.get("segments", {}).get("stages", ()):
        if stage["stage"] != "anchor":
            add(stage["stage"], stage["missing"])
    for stage, entry in stages.items():
        add(stage, entry["missing"])
    add("citation", hints.get("claims_not_in_draft", []))
    # A missing pulse immediately before a transfer can explain where the
    # address came from. Inspect neighbors only, never infer prior ownership.
    edges = out.get("consumption", {}).get("edges", [])
    neighbors = set()
    for edge in edges:
        n = edge["line"]
        if edge["status"] != _SUPPORTED or n not in rows:
            continue
        for k in (n - 1, n - 2):
            if k not in rows or k not in times or k + 1 not in times or times[k] > times[k + 1]:
                break
            gates = _controls(rows[k])
            if gates is None:
                break
            if k not in seen and "1" in gates.values():
                neighbors.add(k)
    add("neighbor", neighbors)
    if "checker" in unresolved:
        items.append(dict(stage="checker", check=_ACTION["checker"]))
    if not items:
        return {}
    return dict(status="inspect", total=len(items), items=items[:8], omitted=max(0, len(items) - 8),
                scope="Inspect raw lines and RTL. Neighbors and later samples are unlinked leads. "
                      "Check returned physical lines and truncation, then resubmit the revised draft.")
