"""FSDB tools are opt-in and usable alongside a sampled event log."""

import json

from fsdb_reader import (
    TIME, Fsdb, ReadFailure, read_budget, read_deadline, remaining, valid_leaf, valid_scope,
)
from wave_recovery import DEFAULT_EDGE, MappingBlocked, ReadHint, edge_warning, planned_call, read_window
from wave_view import render

GUIDANCE = (
    " For FSDB, locate a suspect assignment first. Use wave_read(module,signal,auto=true) "
    "with at or a bound failure log. Check ambiguous scopes/times and clock before retrying. "
    "Use wave_plan for competing writes or explicit selection. For transfers, "
    "set accept to active-high handshake nets and verify their before values. "
    "For a packed lane, select the verified range and use the bit in accept. "
    "Verify the instance separately. A matching path alone does not identify the RTL revision."
)
LEAF = dict(type="string", maxLength=128, description="One exact local signal name.")
SCOPE = dict(type="string", maxLength=384, description="Exact instance path, e.g. tb.dut.g[0].u.")
TIME_ARG = dict(
    type="string", maxLength=38, description="Decimal tick string or exact time, e.g. 12.5ns."
)
PLAN = dict(
    module=dict(type="string", maxLength=255),
    signal=LEAF,
    scope=SCOPE,
    line=dict(
        type="integer", minimum=1, maximum=2**53 - 1, description="Optional assignment source line."
    ),
    limit=dict(
        type="integer",
        minimum=1,
        maximum=16,
        description="Candidate count. Defaults to the server signal limit.",
    ),
)
SPECS = {
    "wave_info": (
        "Check FSDB time and limits",
        "Read time unit, recorded range if available and operator limits. No signal values.",
        {},
        (),
    ),
    "wave_scopes": (
        "Find dumped instances",
        'Requires signal="leaf". Find up to 16 scopes, optionally under a prefix. '
        "Or specify scope (instead of prefix) with an array base to discover up to 16 "
        "dumped elements in that exact instance. Metadata only.",
        dict(signal=LEAF, prefix=SCOPE, scope=SCOPE),
        ("signal",),
    ),
    "wave_plan": (
        "Select wave signals from RTL",
        "Read suspect RTL drivers, clocks, resets, guards and data before accessing FSDB. "
        "No waveform I/O. Check sampling and indexed hints. Supply scope, start and end "
        "to obtain a bounded wave_read next_call.",
        dict(PLAN, start=TIME_ARG, end=TIME_ARG),
        ("module", "signal"),
    ),
    "wave_read": (
        "Check RTL against a short FSDB window",
        "After locating a suspect, use auto=true to choose source nets, a unique scope "
        "and a short window around at, symptom or a bound failure log. Otherwise supply scope/start/end. "
        "For a transfer, use clock, edge and accept, e.g. [\"valid\",\"ready\"] or [\"fire\"]. "
        "Omitted edge defaults to posedge. Check edge_warning before inferring transfers. "
        "Only all-high before an edge counts. Check through_tick, stops and recovery. "
        "Use exact vectors in select and lane bits in accept. "
        "Metadata, retries and array probes can start multiple helpers under one time limit. "
        "Unindexed arrays may return a sample. Choose exact words to prove identity. "
        "Raw values cannot establish simulator scheduling regions.",
        dict(
            PLAN,
            auto=dict(type="boolean", description="Pick a bounded window and signals from the source plan."),
            at=TIME_ARG,
            span=TIME_ARG,
            period=TIME_ARG,
            symptom=dict(type="string", maxLength=4096,
                         description="Optional failure excerpt. Include units for observed times."),
            prefix=SCOPE,
            start=TIME_ARG,
            end=TIME_ARG,
            select=dict(
                type="array",
                items=LEAF,
                minItems=1,
                maxItems=16,
                uniqueItems=True,
                description="Subset of planned nets. Use exact dumped array elements like slot[0] for slot.",
            ),
            changes=dict(
                type="integer", minimum=1, maximum=256, description="Per signal, default 32."
            ),
            accept=dict(
                type="array",
                items=LEAF,
                minItems=1,
                maxItems=16,
                uniqueItems=True,
                description="High before the edge. For valid[0], select its full declared range, e.g. valid[1:0].",
            ),
            clock=LEAF,
            edge=dict(type="string", enum=["posedge", "negedge"],
                      description="Defaults to posedge. Verify wave_plan.sampling first."),
        ),
        ("module", "signal"),
    ),
}


LIMITS = {
    "fsdb_mib": "mib",
    "fsdb_timeout": "seconds",
    "fsdb_total_timeout": "total_seconds",
    "fsdb_max_signals": "signals",
    "fsdb_max_ticks": "ticks",
}


def add_options(parser):
    group = parser.add_argument_group("Optional FSDB (Linux, trusted native reader)")
    group.add_argument("--fsdb", help="One closed, stable .fsdb file, independent of --capture")
    group.add_argument("--fsdb-reader", help="Absolute path to the operator-built FSDB helper")
    group.add_argument(
        "--fsdb-mib", type=int, help="128..65536 MiB address space per reader (4096)"
    )
    group.add_argument("--fsdb-timeout", type=int, help="1..300 seconds per helper invocation (30)")
    group.add_argument(
        "--fsdb-total-timeout", type=int, help="1..300 seconds per wave_read including recovery (60)"
    )
    group.add_argument("--fsdb-max-signals", type=int, help="1..16 selected signals per read (8)")
    group.add_argument("--fsdb-max-ticks", type=int, help="Largest end - start in ticks (1000000)")


def options(args):
    path = getattr(args, "fsdb", None)
    helper = getattr(args, "fsdb_reader", None)
    supplied = {key: getattr(args, key) for key in LIMITS if getattr(args, key, None) is not None}
    if path is None:
        if helper is not None or supplied:
            raise ValueError("--fsdb-reader and FSDB limits require --fsdb")
    elif not helper:
        raise ValueError("--fsdb requires an absolute --fsdb-reader path")
    return path, helper, supplied


def attach(reader, args):
    path, helper, supplied = options(args)
    if path is not None:
        reader.waveform = Fsdb(path, helper, **{LIMITS[key]: v for key, v in supplied.items()})


def validate_select(names):
    if (
        not isinstance(names, list)
        or not 1 <= len(names) <= 16
        or not all(map(valid_leaf, names))
        or len(names) != len(set(names))
    ):
        raise ValueError("Use a nonempty list of distinct local names from wave_plan.signals.")


def _params(wave, args):
    if ("scope" in args and not valid_scope(args["scope"])) or not valid_leaf(args["signal"]):
        raise ValueError("Use an exact dot-separated instance path and one local target.")
    if ("start" in args) != ("end" in args):
        raise ValueError("Supply both start and end.")
    for key in ("start", "end"):
        if key in args and not TIME.fullmatch(args[key]):
            raise ValueError("Use decimal tick strings or exact times such as 12.5ns.")
    if "clock" in args and not valid_leaf(args["clock"]):
        raise ValueError("Use an exact local clock name.")
    if "edge" in args and "clock" not in args:
        raise ValueError("An edge requires a clock from the plan.")
    return dict(
        {k: v for k, v in args.items() if k in PLAN}, limit=args.get("limit", wave.max_signals)
    )


def guidance(name, args, out):
    hint = dict(format="fsdb", next=GUIDANCE.strip())
    if out.get("freshness", {}).get("status") == "stale":
        return hint
    if name in ("signal", "cycle_trace", "fault_trace") and out.get("status") in ("found", "ok"):
        candidates = [args]
    elif name == "debug_start":
        candidates = [
            s
            for s in out.get("signals", [])
            if isinstance(s, dict) and s.get("kind") == "driver" and s.get("tier") == "full"
        ]
    else:
        return hint
    from wave_plan import validate_plan

    for item in candidates:
        params = {k: item[k] for k in ("module", "signal") if k in item}
        if len(params) != 2:
            continue
        try:
            validate_plan(**params, scope=None)
        except ValueError:
            continue
        hint.update(basis="candidate", next_call=dict(name="wave_plan", arguments=params))
        hint["auto_call"] = dict(name="wave_read", arguments=dict(params, auto=True))
        if name == "debug_start" and 0 < len(args.get("symptom", "")) <= 160:
            hint["auto_call"]["arguments"]["symptom"] = args["symptom"]
        break
    return hint


def _register_hint(plan, args, blocked):
    """Name a related registered state without claiming it was read, or silently substituting it."""
    blocked = {name.partition("[")[0] for name in blocked}
    for row in plan["evidence"]:
        name = row.get("name")
        if (row.get("edge") and row.get("op") == "<=" and valid_leaf(name)
                and name in plan["signals"] and name not in blocked
                and name != args["signal"].partition("[")[0]):
            return name
    return None


def _evidence(plan):
    """Small source annotations to avoid reopening wave_plan for each edge."""
    result = {}
    if plan.get("sampling"):
        hint = plan["sampling"]
        result["sampling_hint"] = {
            k: hint[k] for k in ("via", "signal", "line", "clock", "edge") if k in hint
        }
    rows = []
    for row in plan["evidence"]:
        if row.get("kind") != "driver" or row.get("name") != plan["signal"].partition("[")[0]:
            continue
        if not row.get("source"):
            continue
        item = dict(line=row["line"], text=row["source"])
        if len(rows) == 4 or len(json.dumps(rows + [item])) > 800:
            result["more_writes"] = True
            break
        rows.append(item)
    if rows:
        result["writer_excerpts"] = rows
    if plan.get("stops"):
        result["plan_stops"] = plan["stops"]
    return result


def invoke(wave, name, args, source, capture=None):
    if name == "wave_info":
        return dict(wave.summary(), **wave.info(), status="metadata", observed=False)
    if name == "wave_scopes":
        if "scope" in args:
            if "prefix" in args:
                raise ValueError("Use scope for array elements or prefix for instance lookup.")
            words, cut = wave.elements(args["scope"], args["signal"])
            return dict(
                status="metadata", observed=False, scope=args["scope"], signal=args["signal"],
                elements=words, truncated=cut,
                next="Select the relevant exact element in wave_read. Verify its transaction index.",
            )
        scopes, truncated = wave.scopes(args["signal"], args.get("prefix"))
        return dict(
            status="metadata",
            signal=args["signal"],
            scopes=scopes,
            truncated=truncated,
            observed=False,
            next="Confirm the instance against hierarchy before wave_plan.",
        )
    if name == "wave_read":
        with read_budget(wave.total_seconds):
            return _planned(wave, name, args, source, capture)
    return _planned(wave, name, args, source)


def _planned(wave, name, args, source, capture=None):
    params = _params(wave, args)
    automatic = False
    if name == "wave_read":
        import wave_auto

        automatic = wave_auto.validate(args)
    plan = source(params)
    remaining()
    if plan.get("status") != "found" or plan.get("freshness", {}).get("status") != "verified":
        return plan
    if name == "wave_plan":
        plan["max_signals"] = wave.max_signals
        if "scope" not in args:
            plan["next_call"] = dict(name="wave_scopes", arguments=dict(signal=args["signal"]))
        elif "start" in args:
            retry = planned_call(wave, plan, args)
            if retry:
                plan["next_call"] = dict(name="wave_read", arguments=retry)
        return plan
    auto = None
    read_plan = plan
    warning = edge_warning(plan, args)
    allow_raw = False
    if automatic:
        allow_raw = not {"clock", "accept", "select"}.intersection(args)
        args, picked, auto = wave_auto.prepare(wave, plan, args, capture)
        if args is None:
            return dict(auto, freshness=plan["freshness"])
        if picked:
            read_plan = dict(plan, signals=picked["select"], _implicit_clock=allow_raw)
    try:
        values, recovery = read_window(wave, read_plan, args)
    except MappingBlocked as exc:
        neighbor = _register_hint(plan, args, exc.blocked)
        if neighbor:
            exc.args = (f"{exc} The target was not read. Inspect registered {neighbor} separately.",)
        raise
    except ReadFailure as exc:
        if (not allow_raw or exc.kind != "dependency_limit" or "clock" not in args
                or any(ref["base"] == args["signal"] for ref in plan.get("indexed", ()))):
            raise
        # Only an implicit sampling suggestion may be dropped. Never turn
        # an explicit request for an edge or a transfer into a raw trace.
        args = {k: v for k, v in args.items() if k not in ("clock", "edge")}
        values, recovery = read_window(wave, dict(plan, signals=[args["signal"]]), args)
        recovery.insert(0, dict(
            reason="physical dependency limit", omitted=read_plan["signals"][1:],
            next="Raw target only. No sampled edge or transfer can be claimed.",
        ))
        auto["selection"] = "raw_target_only"
        auto.pop("accept_hint", None)
    (left, right, unit, waves) = values
    if allow_raw and "clock" in args and args["clock"] not in waves:
        if not any(args["clock"] in item.get("omitted", ()) for item in recovery):
            raise ReadFailure("protocol")
        args = {k: v for k, v in args.items() if k not in ("clock", "edge")}
        auto["selection"] = "raw_without_clock"
        auto["notes"].append("No clock sampled. Use raw transitions only. No transfer is established.")
        auto.pop("accept_hint", None)
    if auto and "accept_hint" in auto and not set(auto["accept_hint"]).issubset(waves):
        auto.pop("accept_hint")
    if auto and "alternates" in auto:
        blocked = {name for step in recovery if step.get("reason") == "mapping_limit"
                   for name in step["omitted"]}
        auto["alternates"] = [group for group in auto["alternates"] if not blocked.intersection(group)]
        if not auto["alternates"]:
            del auto["alternates"]
    clock = args.get("clock")
    # A managed refresh or edit can happen while the SDK is active. Re-open the
    # short source snapshot, without keeping a SQL transaction across the read.
    current = source(params)
    remaining()
    if current != plan:
        raise ValueError("RTL plan changed during the read. Refresh and retry wave_plan.")
    origin = dict(
        module=params["module"],
        signal=params["signal"],
        file=plan["file"],
        lines=[row["line"] for row in plan["evidence"][:8]],
        partial=plan["coverage"]["partial"],
        basis="inferred",
        scope_verified=False,
    )
    extra = dict(source=origin, freshness=plan["freshness"])
    if auto:
        origin.update(_evidence(plan))
        if auto["window"]["basis"] == "bound_log" and not capture.fresh():
            raise ValueError("Failure log changed during wave_read. Rebind the capture.")
        extra["auto"] = auto
    if isinstance(wave, Fsdb):
        extra["capture_id"] = wave.capture_id()
    if warning:
        extra["edge_warning"] = warning
    if recovery:
        extra["recovery"] = recovery
    budget = min(11800, 14400 - len(json.dumps(extra)))
    result = render(
        args["scope"], left, right, unit, waves, clock, args.get("edge", DEFAULT_EDGE), budget,
        accept=args.get("accept"),
    )
    result.update(extra)
    # Continue only a known, complete prefix. Keep the exact selection, clock
    # and transfer predicate; each new call rechecks its own file and plan.
    if (result.get("status") == "partial" and result.get("timeline")
            and set(result.get("stops", ())) <= {"change_limit", "byte_limit"}
            and left < int(result.get("through_tick", left)) < right):
        next_args = dict(args, start=result["through_tick"], select=list(waves))
        follow = dict(name="wave_read", arguments=next_args)
        if len(json.dumps(dict(result, next_call=follow), separators=(",", ":"))) <= 14400:
            result["next_call"] = follow
    remaining()
    return result
