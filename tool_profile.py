"""Choose a stable, project-specific MCP surface. The standalone CLI keeps every query."""

from pathlib import Path


GROUPS = ("scripts", "fault", "transactions", "verification")
_VERIFICATION = ("check", "clock_line", "monitor", "self_check")
_TEXT_VIEWS = ("compact", "timeline", "beats", "lines", "before_line")


def add_options(parser, default):
    group = parser.add_argument_group("MCP tool selection (fixed until reconnect)")
    group.add_argument(
        "--profile", dest="tool_profile", choices=("lean", "full"), default=default,
        help=f"lean selects project tools. full keeps the complete API (default {default})",
    )
    group.add_argument(
        "--enable", dest="tool_groups", action="append", choices=GROUPS, default=[],
        help="Extra lean group. Repeatable. Transactions and verification require a log.",
    )


def validate_options(args, capture):
    groups = set(getattr(args, "tool_groups", ()))
    profile = getattr(args, "tool_profile", "full")
    if profile not in ("lean", "full") or groups.difference(GROUPS):
        raise ValueError("Unknown MCP profile or group.")
    if groups and profile != "lean":
        raise ValueError("--enable requires --profile lean. Full already includes these tools.")
    if groups & {"transactions", "verification"} and (
        capture is None or capture.summary()["format"] == "vcd"
    ):
        raise ValueError("Transactions and verification require a text or JSONL --capture.")


def _has_scripts(reader, args):
    """Use explicit selection or existing index metadata, never crawl a project at startup."""
    import sqlite3

    from input_paths import lang_of

    if getattr(args, "scripts", ()) or any(
        lang_of(Path(p)) in ("ruby", "perl") for p in getattr(args, "source", ())
    ):
        return True
    query = "SELECT 1 FROM src WHERE lang IN ('ruby','perl') LIMIT 1"
    try:
        if hasattr(reader, "call"):
            if not reader.db.is_file():
                return False
            with reader.reader() as indexed:
                return indexed.db.execute(query).fetchone() is not None
        return reader.db.execute(query).fetchone() is not None
    except (sqlite3.Error, OSError, ValueError):
        # An empty or incompatible managed index must still be repairable via index_status.
        return False


def select(reader, args, specs):
    """Build the advertised schemas once. Never mutate the shared full-mode definitions."""
    capture = getattr(reader, "capture", None)
    validate_options(args, capture)
    if getattr(args, "tool_profile", "full") == "full":
        return None
    groups = set(getattr(args, "tool_groups", ()))
    tools = {spec["name"]: spec for spec in specs}
    if "scripts" not in groups and not _has_scripts(reader, args):
        tools.pop("scripts", None)
        tools.pop("origin", None)
    if "fault" not in groups:
        tools.pop("fault_trace", None)

    verify = "verification" in groups
    downstream = verify or "transactions" in groups or hasattr(capture, "chain_rules")
    if not (downstream or hasattr(capture, "event_rules") or hasattr(capture, "store")):
        tools.pop("transaction_trace", None)
        tools.pop("transaction_at", None)
    if not downstream:
        tools.pop("transaction_chain", None)
    if not verify:
        tools.pop("assertion_check", None)

    tools["snippet"] = _snippet_spec(tools["snippet"])
    if "transaction_chain" in tools:
        spec = chain_spec(tools["transaction_chain"], verification=verify)
        if capture.summary()["format"] != "log":
            spec["inputSchema"]["properties"].pop("clock_line", None)
        tools["transaction_chain"] = spec
    if "trace_events" in tools:
        tools["trace_events"] = _trace_spec(tools["trace_events"], capture)
    return tools


def _snippet_spec(spec):
    """Only the windows branch of the full snippet schema applies without also."""
    schema = spec["inputSchema"]
    fields = dict(schema["properties"])
    fields.pop("also")
    fields["context"] = dict(
        fields["context"], description="Radius 0..512; with windows use 0..24."
    )
    return dict(
        spec,
        description=(
            "Read one file/line plus up to seven windows across indexed files. "
            "Check text, sources and truncation."
        ),
        inputSchema=dict(schema, properties=fields, **schema["else"]),
    )


def _trace_spec(spec, capture):
    import evidence

    info = capture.summary()
    fmt = info["format"]
    mapped = hasattr(capture, "chain_rules") or hasattr(capture, "event_rules")
    fields = dict(spec["inputSchema"]["properties"])
    desc = "Read recorded events within inclusive times in raw units. Check partial and confidence."
    if fmt != "log" or mapped:
        for key in _TEXT_VIEWS:
            fields.pop(key)
    elif info["bytes"] > evidence._MAX_BYTES:
        # A byte tail has no absolute line numbers. Keep independent prefix lookups.
        for key in ("lines", "beats", "before_line"):
            fields.pop(key)
        desc += " Byte tail only for timeline/compact. Use time or terms to narrow it."
        fields["timeline"] = dict(
            fields["timeline"], description="Tail samples only. Physical line numbers unavailable."
        )
    else:
        desc += " Use lines alone for known rows or timeline=true to group samples by clock/phase."
    if fmt == "vcd":
        fields.pop("from_line")
        desc = "Read VCD changes in a short time range. A change alone cannot prove edge sampling."
    elif not mapped and not hasattr(capture, "store"):
        fields["from_line"] = dict(
            fields["from_line"],
            description="Physical line in the first window or scanned prefix. Omit tail."
        )
    return dict(spec, description=desc, inputSchema=dict(spec["inputSchema"], properties=fields))


def chain_spec(spec, *, verification=False, full=False):
    """Import specialist schemas only on connections that actually advertise them."""
    fields = dict(spec["inputSchema"]["properties"])
    if full:
        import answer_review

        fields["answer_review"] = answer_review.SCHEMA
    if full or verification:
        from transaction_monitor import MONITOR_SCHEMA
        from transaction_selfcheck import SELF_CHECK_SCHEMA

        fields.update(self_check=SELF_CHECK_SCHEMA, monitor=MONITOR_SCHEMA)
    else:
        for key in _VERIFICATION:
            fields.pop(key, None)
    desc = spec["description"]
    if full or verification:
        desc += (
            " Use check alone for counts, self_check for identities or monitor for an ownership checker."
        )
    if full:
        desc += " For explicit report review only, pass answer_review alone."
    title = "Trace ownership from acceptance to consumption"
    return dict(
        spec,
        title=spec["title"] if full or verification else title,
        description=desc,
        inputSchema=dict(spec["inputSchema"], properties=fields),
    )


def selected(reader):
    """Adapters can proxy arbitrary attributes. Only accept an actual tool table."""
    tools = getattr(reader, "lean_tools", None)
    return tools if isinstance(tools, dict) else None


def check_request(tools, name, args):
    """Apply the same restrictions before validation, argument repair or any side effects."""
    if tools is None:
        return
    if not isinstance(name, str) or name not in tools:
        raise ValueError("Tool unavailable on this connection. Check tools/list.")
    fields = tools[name]["inputSchema"]["properties"]
    if not isinstance(args, dict):
        return  # The shared validator handles malformed input.
    missing = [k for k in tools[name]["inputSchema"]["required"] if k not in args]
    if name == "wave_scopes" and (missing or args.keys() - fields.keys()):
        raise ValueError(
            'Use wave_scopes(signal="leaf") with an exact local name. '
            'Use prefix to narrow instances or scope to list array elements. '
            'Use module only in wave_plan or wave_read.'
        )
    if missing:
        raise ValueError("Missing " + ", ".join(missing) + " for " + name + ".")
    if args.keys() - fields.keys():
        if name == "snippet" and "also" in args:
            raise ValueError('Use windows=[{"line":80}] for additional locations.')
        if name == "transaction_chain" and "answer_review" in args:
            raise ValueError("Use the offline review-answer CLI or a full connection.")
        raise ValueError("Available parameters for " + name + ": " + ", ".join(fields))


def uvm_coverage(db, tools, args, out):
    """An empty fact page cannot rule out a report in an unexpanded source."""
    stale = out.get("freshness", {}).get("status") == "stale"
    if args.get("offset") or out.get("items") != [] or stale:
        return
    path = args.get("file", "")
    row = db.execute(
        "SELECT 1 FROM src WHERE lang='sv' AND tier IN ('units','map') "
        "AND instr(path, ?) > 0 LIMIT 1",
        (path,),
    ).fetchone()
    if not row:
        if path and not db.execute(
            "SELECT 1 FROM src WHERE lang='sv' AND instr(path, ?) > 0 LIMIT 1", (path,)
        ).fetchone():
            out["coverage_note"] = "No indexed HDL path matches this file filter. Check scope."
            leaf = path.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
            valid = leaf.strip() not in ("", ".", "..") and leaf.isprintable()
            if "project_files" in tools and valid:
                out["next_call"] = dict(
                    name="project_files", arguments=dict(contains=leaf, limit=5)
                )
        return
    out["coverage_note"] = (
        "Some HDL files in scope lack full detail. An empty UVM result is inconclusive. "
        "Check the report site and index the relevant verification file at full detail."
    )
    report = args.get("name", "")
    if (
        "search_file" in tools and args.get("kind") == "report" and report.strip()
        and "*" not in report and report.isprintable()
    ):
        params = dict(text=report, context=2, limit=5)
        if path:
            params["contains"] = path
        out["next_call"] = dict(name="search_file", arguments=params)


def scan_advice(capture):
    """Do not send a scoped lookup back to a different, unfiltered ledger."""
    scan = getattr(capture, "transaction_scan", None)
    if scan is None:
        return None
    if scan.resumable or getattr(capture, "focus_search", None) is not None:
        return "Finish the open scan with its own next_call and cursor first."
    ledger = scan.stream.ledger
    if scan.source == "inline" or ledger.slot is not None or ledger.offset or scan.focus_cache:
        return (
            "Keep this connection. For transaction_chain use review=true, the measured time "
            "and the same slot filter. An untimed lookup may switch mappings or owners."
        )
    return None


def guide(tools, capture, name, out):
    """Adapt server advice only. Do not edit any project text, samples or continuations."""
    if "fault_trace" not in tools and "fault_hint" in out:
        hint = out["fault_hint"]
        hint["next"] = dict(tool="signal", module=hint["module"], signal=hint["signal"])
        if "fault_trace" in out.get("next", ""):
            out["next"] = "Inspect the status write guards and compare with the first failure."
    if "index_focus" not in tools:
        if out.get("status") == "needs_full":
            out["next"] = "This read-only index needs full detail for the requested module."
        elif name == "debug_start" and "project_files" in out.get("next", ""):
            out["next"] = "Check overview for scope and coverage. Narrow by exact module or file."
    if capture is None or name not in ("overview", "debug_start", "fault_trace"):
        return
    stale = out.get("freshness", {}).get("status") == "stale"
    if ("state" in out and "coverage" not in out) or stale:
        return
    info = capture.summary()
    if hasattr(capture, "event_rules"):
        info["event_map"] = "configured"
    if hasattr(capture, "chain_rules"):
        info["chain_map"] = "configured"
    if name != "overview":
        advice = scan_advice(capture)
        if advice and "transaction_chain" in tools:
            info["next"] = advice
        elif hasattr(capture, "chain_rules"):
            info["next_call"] = {"name": "transaction_chain", "arguments": {"review": True}}
        elif "transaction_at" in tools:
            info["next"] = "For a known error time use transaction_at. Verify the owner's identity."
        elif "lines" in tools["trace_events"]["inputSchema"]["properties"]:
            info["next"] = "Use trace_events with lines for samples or timeline=true for context."
        elif "timeline" in tools["trace_events"]["inputSchema"]["properties"]:
            info["next"] = "Use trace_events with terms or time. The byte tail lacks absolute lines."
        else:
            info["next"] = "Use trace_events with terms or a narrow time range."
    out["capture"] = info
