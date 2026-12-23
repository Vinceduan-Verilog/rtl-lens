"""FSDB tools are opt-in and usable alongside a sampled event log."""

import json

from fsdb_reader import (
    TIME, Fsdb, ReadFailure, read_budget, read_deadline, remaining, valid_leaf, valid_scope,
)
from wave_recovery import DEFAULT_EDGE, ReadHint, edge_warning, planned_call, read_window
from wave_view import render

GUIDANCE = (
    " For FSDB, locate a suspect assignment first. Prefer wave_plan and wave_read over "
    "repeated raw event searches. Use wave_scopes if the instance is unknown. "
    "Follow next_call or retry in a short window. Specify clock and edge. For transfers, "
    "set accept to the active-high handshake nets and verify their before values. "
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
REQUIRED = ("module", "signal", "scope")
SPECS = {
    "wave_info": (
        "Check FSDB time and limits",
        "Read time unit, recorded range if available and operator limits. No signal values.",
        {},
        (),
    ),
    "wave_scopes": (
        "Find dumped instances",
        "Find up to 16 scopes for one exact leaf, optionally under a scope prefix. "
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
        "Recheck the local source plan, then read just its selected nets for [start,end]. "
        "For a transfer, use clock, edge and accept, e.g. [\"valid\",\"ready\"] or [\"fire\"]. "
        "Omitted edge defaults to posedge. Check edge_warning before inferring transfers. "
        "Only all-high before an edge counts. Check through_tick, stops and recovery. "
        "Metadata, retries and array probes can start multiple helpers under one time limit. "
        "Unindexed arrays may return a sample. Choose exact words to prove identity. "
        "Raw values cannot establish simulator scheduling regions.",
        dict(
            PLAN,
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
                description="Active-high scalar conditions, ANDed before clock edges. Exclude clock.",
            ),
            clock=LEAF,
            edge=dict(type="string", enum=["posedge", "negedge"],
                      description="Defaults to posedge. Verify wave_plan.sampling first."),
        ),
        (*REQUIRED, "start", "end"),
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
        break
    return hint


def invoke(wave, name, args, source):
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
            return _planned(wave, name, args, source)
    return _planned(wave, name, args, source)


def _planned(wave, name, args, source):
    params = _params(wave, args)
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
    (left, right, unit, waves), recovery = read_window(wave, plan, args)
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
    warning = edge_warning(plan, args)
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
    return result
