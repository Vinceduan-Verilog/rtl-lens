"""Read-only CLI views for local environment checks and bounded index queries."""

import json
import os
import sys
from contextlib import closing
from pathlib import Path

CLIENTS = {
    "claude": ".mcp.json",
    "codex": "config.toml",
    "cursor": ".cursor/mcp.json",
    "gemini": ".gemini/settings.json",
}


def _json(data, compact=False):
    if compact:
        return json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return json.dumps(data, ensure_ascii=False, indent=2)


def _print(text):
    sys.stdout.buffer.write((text + "\n").encode("utf-8", "backslashreplace"))


def monitor(args):
    """Generate source without an index, attached log or simulator."""
    from transaction_monitor import emit_monitor, validate_monitor

    raw = args.bindings
    if raw == "-":
        raw = sys.stdin.buffer.read(16385).decode("utf-8-sig")
    if len(raw.encode("utf8")) > 16384:
        raise ValueError("Monitor bindings exceed 16 KiB.")
    try:
        bindings = json.loads(raw)
    except RecursionError:
        raise ValueError("JSON argument nesting is too deep") from None
    validate_monitor(bindings)
    result = emit_monitor(bindings)
    _print(_json(result, compact=True) if args.json else result["source"].rstrip())


def _options(tokens, properties):
    if len(tokens) == 1 and tokens[0].lstrip().startswith("{"):
        try:
            return json.loads(tokens[0])
        except RecursionError:
            raise ValueError("JSON argument nesting is too deep") from None
    values = {}
    for token in tokens:
        key, sep, value = token.partition("=")
        if not sep or key not in properties or key in values:
            raise ValueError(
                "Expected distinct key=value arguments. Allowed: " + ", ".join(properties)
            )
        # Keep literal strings such as 0007, true and spaces intact. All types
        # and bounds, including those in JSON objects, are checked by invoke.
        # A string/array union uses the JSON object form for arrays.
        expected = properties[key]["type"]
        if "string" not in expected:
            try:
                value = json.loads(value)
            except (ValueError, RecursionError):
                raise ValueError(f"Expected a JSON {expected} for {key}") from None
        values[key] = value
    return values


def _query_capture(reader, name, options, scan_all):
    import protocol

    # Continuations live in a server process. A CLI invocation must advance
    # its own checkpoints, never print a cursor that cannot be used again.
    if (
        name in ("transaction_trace", "transaction_at", "transaction_chain")
        and isinstance(options, dict)
        and "cursor" in options
    ):
        raise ValueError("Cursors require the same MCP session. Use query --scan-all.")
    path_check = (
        name == "transaction_chain" and isinstance(options, dict) and "self_check" in options
    )
    if name in ("transaction_at", "transaction_chain") and not (scan_all and path_check):
        result = protocol.invoke(reader, name, options)
        while result.get("status") in ("indexing", "seeking") and result.get("next_call"):
            if not scan_all:
                result.pop("next_call")
                result["scan"]["resumable"] = False
                result["warnings"] = ["Prefix only. Rerun this local query with --scan-all."]
                break
            result = protocol.invoke(reader, name, result["next_call"]["arguments"])
        return result
    line = options.get("from_line") if isinstance(options, dict) else None
    anchored = name in ("trace_events", "assertion_check") and line is not None
    if path_check:
        protocol.validate(name, options, False, protocol._enabled(reader, name))
        line = min(step["line"] for step in options["self_check"])
        anchored = True
    if scan_all and name != "transaction_trace" and not anchored:
        raise ValueError("--scan-all requires transaction_trace or a log query with from_line")
    if anchored and not scan_all:
        raise ValueError("Use --scan-all to locate from_line in a fresh CLI process")
    if anchored and not path_check:
        protocol.validate(name, options, False, protocol._enabled(reader, name))
    if scan_all:
        request = options if name == "transaction_trace" else {}
        while True:
            result = protocol.invoke(reader, "transaction_trace", request)
            if anchored and result.get("scan", {}).get("lines", 0) >= line:
                return protocol.invoke(reader, name, options)
            if "next_call" not in result:
                if path_check:
                    # Preserve unknown/stale evidence instead of reporting a missing from_line.
                    return protocol.invoke(reader, name, options)
                if anchored:
                    raise ValueError(
                        "Could not reach from_line. Check the transaction scan and mapping."
                    )
                return result
            request = result["next_call"]["arguments"]
    result = protocol.invoke(reader, name, options)
    if name == "transaction_trace" and result.pop("next_call", None):
        result["scan"]["resumable"] = False
        result["warnings"] = [w for w in result["warnings"] if not w.startswith("Prefix only.")]
        result["warnings"].append("Prefix only. Rerun this local query with --scan-all.")
    return result


def query(args):
    import protocol
    from navigate import Reader

    tools = dict(protocol.TOOLS)
    if getattr(args, "capture", None) is not None:
        tools.update(protocol.OBSERVATION)
    if getattr(args, "fsdb", None) is not None:
        tools.update(protocol.WAVE)
    for name in ("project_files", "search_file"):
        tools[name] = protocol.EXTRA[name]
    if args.tool not in tools:
        raise ValueError("Expected a read-only tool: " + ", ".join(tools))
    spec = tools[args.tool]
    if args.tool == "transaction_chain":
        # Key=value and JSON must accept the same set of standalone CLI inputs.
        spec = protocol.tool_profile.chain_spec(spec, full=True)
    options = _options(args.arguments, spec["inputSchema"]["properties"])
    reader = Reader(args.db)
    with closing(reader.db):
        protocol.attach_options(reader, args)
        result = _query_capture(reader, args.tool, options, getattr(args, "scan_all", False))
    if (
        not args.json
        and args.tool == "overview"
        and options.get("format") == "markdown"
        and result.get("markdown")
        and not result.get("stale_files")
        and result.get("freshness", {}).get("status") != "stale"
        and not result.get("error")
    ):
        _print(result["markdown"].rstrip("\n"))
    else:
        _print(_json(result, compact=args.json))


def _configs(client, db, root, profile=None):
    command = os.path.abspath(sys.executable)
    script = str(Path(__file__).resolve().with_name("lens.py"))
    args = ["-I", "-B", script, "serve", "--db", str(db)]
    if profile:
        args.extend(["--profile", profile])
    if root:
        args.extend(["--root", str(root)])
    entry = {"command": command, "args": args}
    configs = {}
    for key in CLIENTS if client == "all" else [client]:
        if key == "codex":
            # Basic TOML strings use the same path escapes as JSON strings.
            configs[key] = (
                "[mcp_servers.rtl-lens]\n"
                f"command = {_json(command, True)}\nargs = {_json(args, True)}"
            )
        else:
            configs[key] = {"mcpServers": {"rtl-lens": entry}}
    return configs


def _lock_api():
    try:
        if os.name == "nt":
            import msvcrt

            return "msvcrt.locking", callable(getattr(msvcrt, "locking", None))
        import fcntl

        return "fcntl.flock", callable(getattr(fcntl, "flock", None))
    except ImportError:
        return None, False


def doctor(args):
    try:
        db = Path(args.db).expanduser().resolve()
        root = Path(args.root).expanduser().resolve() if args.root else None
    except RuntimeError as exc:
        raise ValueError(str(exc)) from exc
    errors, warnings = [], []
    if sys.version_info < (3, 8):
        errors.append("Python >= 3.8 required")
    try:
        import sqlite3

        sqlite = sqlite3.sqlite_version
        if sqlite3.sqlite_version_info < (3, 8, 2):
            errors.append("SQLite >= 3.8.2 required")
    except ImportError:
        sqlite = None
        errors.append("Missing sqlite3 module")
    backend, available = _lock_api()
    if not available:
        (errors if root else warnings).append("Writer lock API unavailable")
    if root and not root.is_dir():
        errors.append("Expected an existing directory for --root")
    if root and db.suffix not in (".db", ".sqlite", ".sqlite3"):
        errors.append("Managed indexes require a .db, .sqlite or .sqlite3 path")
    parent = db.parent
    while not parent.exists() and parent != parent.parent:
        parent = parent.parent
    writable = parent.is_dir() and os.access(parent, os.W_OK | os.X_OK)
    if not parent.is_dir():
        errors.append("Index directory is blocked or inaccessible")
    elif not writable:
        (errors if root else warnings).append("Index directory may be read-only")
    if parent != db.parent:
        warnings.append("Index directory missing. Checked the closest existing ancestor.")
    if db.exists():
        if not db.is_file() or not os.access(db, os.R_OK | (os.W_OK if root else 0)):
            errors.append("Index path is not an accessible file")
    elif not root:
        warnings.append("Build the index before starting a read-only server.")
    report = {
        "ok": not errors,
        "python": sys.version.split()[0],
        "sqlite": sqlite,
        "writer_lock": {"api": backend, "available": available},
        "db": str(db),
        "directory_checked": str(parent),
        "directory_writable": writable,
        "scope": "Permission and API hints only. No writes, lock attempts or client checks.",
        "errors": errors,
        "warnings": warnings,
    }
    configs = _configs(args.client, db, root, getattr(args, "profile", None))
    if args.json:
        _print(_json(dict(report, configs=configs), compact=True))
    else:
        _print(_json(report))
        for key, config in configs.items():
            _print(f"\n{key} ({CLIENTS[key]})")
            _print(config if isinstance(config, str) else _json(config))
    return 0 if report["ok"] else 1
