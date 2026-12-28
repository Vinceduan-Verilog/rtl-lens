"""Register RTL Lens as a local Claude Code stdio server for one project.

Registration does not run the indexer. Use --dry-run to inspect the command
without invoking Claude or writing any files.
"""

import argparse
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import tool_profile
import wave_tools
from input_paths import validate_input_dirs

_REPEAT = (
    ("-f", "--filelist"),
    ("--source",),
    ("--scripts",),
    ("-I", "--incdir"),
    ("--exclude",),
    ("--structure",),
    ("--detail",),
)
_NUMERIC = ("--checkpoint", "--max-mib", "--focus-mib", "--debug-budget", "--call-budget")


def _argument(value):
    if not value or value.startswith("-") or not value.isprintable():
        raise argparse.ArgumentTypeError(
            "Expected a path or pattern; prefix leading dashes with ./"
        )
    return value


def _wave_options(args):
    path, reader, supplied = wave_tools.options(args)
    if path is None:
        return []
    from fsdb_reader import Fsdb

    path = Path(path).expanduser()
    reader = Path(reader).expanduser()
    # Check the original file and absolute executable before resolving links.
    # Construction verifies file identity and limits without launching the reader.
    Fsdb(path, reader, **{wave_tools.LIMITS[key]: value for key, value in supplied.items()})
    options = [
        "--fsdb",
        str(path.resolve(strict=True)),
        "--fsdb-reader",
        str(reader.resolve(strict=True)),
    ]
    for key, value in supplied.items():
        options.extend(["--" + key.replace("_", "-"), str(value)])
    return options


def _build(args):
    root = args.root.expanduser().resolve(strict=True)
    db = args.db.expanduser().resolve()
    tool = Path(__file__).resolve().with_name("lens.py")
    if not root.is_dir() or not tool.is_file():
        raise ValueError("Expected an existing project directory and lens.py next to this script")
    if db.suffix not in (".db", ".sqlite", ".sqlite3") or (db.exists() and not db.is_file()):
        raise ValueError("Expected a .db, .sqlite or .sqlite3 file path")
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_-]*", args.name):
        raise ValueError("Use letters, digits, underscore or internal dashes in --name")
    validate_input_dirs(root, args.scripts, args.incdir, args.filelist, args.source)
    # Retain the interpreter path inside a virtual environment, including symlinks.
    command = [
        "claude",
        "mcp",
        "add",
        "--scope",
        "local",
        "--transport",
        "stdio",
        args.name,
        "--",
        os.path.abspath(sys.executable),
        "-I",
        "-B",
        str(tool),
        "serve",
        "--db",
        str(db),
        "--profile",
        args.tool_profile,
        "--root",
        str(root),
    ]
    for group in dict.fromkeys(args.tool_groups):
        command.extend(["--enable", group])
    for options in _REPEAT:
        for value in getattr(args, options[-1][2:]):
            if options[0] != "--exclude":
                try:
                    (root / value).resolve().relative_to(root)
                except ValueError:
                    raise ValueError(f"{options[0]} path outside --root: {value!r}") from None
            command.extend([options[0], value])
    if args.paths:
        command.extend(["--paths", args.paths])
    command.extend(_wave_options(args))
    if args.event_map is not None and args.capture is None:
        raise ValueError("--event-map requires --capture")
    if args.snapshot_dir is not None and args.capture is None:
        raise ValueError("--snapshot-dir requires --capture")
    if args.chain_map is not None and args.capture is None:
        raise ValueError("--chain-map requires --capture")
    source = None
    if args.capture is not None:
        # Bind a single explicit file. Claude can re-open this path on a future start.
        from evidence import Source

        path = args.capture.expanduser()
        if path.suffix.lower() == ".fsdb":
            raise ValueError(
                "Use --fsdb and --fsdb-reader for FSDB. --capture is for logs and VCD."
            )
        source = Source(path)
        path = path.resolve(strict=True)
        if path == db:
            raise ValueError("Select a simulation capture separate from the index")
        command.extend(["--capture", str(path)])
        if args.event_map is not None:
            from transaction_trace import load_map

            config = args.event_map.expanduser()
            load_map(source, config)
            command.extend(["--event-map", str(config.resolve(strict=True))])
        if args.chain_map is not None:
            from transaction_chain import load_stages

            config = args.chain_map.expanduser()
            load_stages(source, config)
            command.extend(["--chain-map", str(config.resolve(strict=True))])
        if args.snapshot_dir is not None:
            from snapshot_store import directory

            if source.summary()["format"] == "vcd":
                raise ValueError("Snapshots require a sampled text or JSONL log")
            command.extend(["--snapshot-dir", str(directory(args.snapshot_dir))])
    tool_profile.validate_options(args, source)
    if args.no_uvm_auto:
        command.append("--no-uvm-auto")
    if args.auto_refresh:
        command.append("--auto-refresh")
    for option in _NUMERIC:
        value = getattr(args, option[2:].replace("-", "_"))
        if value is not None:
            minimum = 0 if option in ("--checkpoint", "--debug-budget", "--call-budget") else 1
            if option in ("--debug-budget", "--call-budget") and value > 10000:
                raise ValueError(f"{option} must be between 0 and 10000")
            if value < minimum:
                raise ValueError("{} must be at least {}".format(option, minimum))
            command.extend([option, str(value)])
    if args.hard_call_limit:
        if args.call_budget == 0:
            raise ValueError("--hard-call-limit requires a positive --call-budget")
        command.append("--hard-call-limit")
    return root, command


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    tool_profile.add_options(parser, default="lean")
    wave_tools.add_options(parser)
    parser.add_argument(
        "--chain-map", type=Path, help="Downstream transfer, transform and report event map"
    )
    parser.add_argument(
        "--snapshot-dir", type=Path, help="Private directory for transaction checkpoints"
    )
    parser.add_argument(
        "--event-map", type=Path, help="Operator-selected field mapping for a sampled log"
    )
    parser.add_argument(
        "--capture",
        type=Path,
        help="Share one completed simulation capture with this project's model on every launch",
    )
    parser.add_argument(
        "--root", type=Path, default=Path.cwd(), help="Project directory (default: cwd)"
    )
    parser.add_argument(
        "--db", type=Path, required=True, help="Database path, relative to cwd or absolute"
    )
    parser.add_argument(
        "--name", default="rtl-lens", help="Local MCP server name (default: rtl-lens)"
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="Preview only, no Claude installation needed"
    )
    group = parser.add_argument_group("Optional server settings (source paths relative to --root)")
    for options in _REPEAT:
        group.add_argument(*options, type=_argument, action="append", default=[], help="Repeatable")
    group.add_argument("--paths", choices=("root", "list"))
    group.add_argument("--no-uvm-auto", action="store_true", help="Disable automatic UVM discovery")
    group.add_argument(
        "--auto-refresh",
        action="store_true",
        help="Check for changes on queries and refresh the local index automatically",
    )
    for option in _NUMERIC:
        help_text = None
        if option == "--call-budget":
            help_text = "Advisory tool calls per connection (default 20). Set 0 to disable."
        group.add_argument(option, type=int, help=help_text)
    group.add_argument(
        "--hard-call-limit",
        action="store_true",
        help="Stop executing tools after --call-budget requests per connection (default budget 20)",
    )
    args = parser.parse_args(argv)
    try:
        root, command = _build(args)
        if args.dry_run:
            print("Project directory", shlex.quote(str(root)))
            print(shlex.join(command))
            return 0
        # Resolve before changing cwd. Never trust a project's ./claude via a
        # relative or empty PATH entry.
        dirs = [p for p in os.get_exec_path() if os.path.isabs(p)]
        executable = shutil.which("claude", path=os.pathsep.join(dirs)) if dirs else None
        if not executable or not os.path.isabs(executable):
            raise ValueError("Claude Code CLI (claude) not found on the absolute PATH")
        command[0] = executable
        return subprocess.run(command, cwd=str(root), shell=False, check=False).returncode
    except (ValueError, OSError, RuntimeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    sys.exit(main())
