"""EdgeWeave (RTL Lens) for offline RTL navigation in MCP and shell clients."""

import argparse
import sys
from pathlib import Path

if sys.flags.isolated or __package__ == "rtl_lens":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import cli_views


def _run():
    if sys.argv[1:] == ["--version"]:
        from protocol import INFO

        print(INFO["version"])
        return 0
    if sys.argv[1:2] == ["verdi-review"]:
        from verdi_review import main as review_waveforms

        return review_waveforms(sys.argv[2:])
    # Keep the optional experiment off the MCP startup path. The trusted bundle
    # root is supplied by this entry point, never inferred from a case directory.
    if sys.argv[1:2] == ["pair"]:
        root = Path(__file__).resolve().parent
        sys.path.insert(0, str(root / "skills" / "rtl-lens" / "scripts"))
        from rtl_pair import main as run_pair

        return run_pair(sys.argv[2:], root)
    cli = argparse.ArgumentParser(description=__doc__, epilog="Use --version for the installed MCP version.")
    sub = cli.add_subparsers(dest="action", required=True)
    sub.add_parser("pair", help="Check a paused-queue failure or run its paired regression")
    sub.add_parser("verdi-review", help="Open or prepare a local Verdi review from saved FSDB results")
    compile_sva = sub.add_parser("compile-sva", help="Compile a concurrent SV assertion with optional pyslang 11")
    compile_sva.add_argument("source", nargs="?", default="-", help="SV source file within 16 KiB or - for stdin")
    compile_sva.add_argument("--db", help="Existing index to bind the assertion against")
    compile_sva.add_argument("--module", help="Exact module for the assertion fragment, requires --db")
    review = sub.add_parser("review-answer", help="Check a final answer or Claude Code Stop event")
    review.add_argument("answer", nargs="?", default="-", help="UTF-8 answer file, or - for stdin")
    review.add_argument("--capture", required=True, help="Completed operator-selected text or JSONL log")
    review.add_argument("--previous", help="Compare a revision with this saved first draft on the same evidence")
    review.add_argument("--edits", help="Apply exact line replacements from JSON in memory to the answer")
    review.add_argument("--checker-db", help="Search an existing trusted index for static checker candidates")
    review.add_argument("--remaining-calls", type=int, help="Remaining tool calls for this --close-loop review")
    review.add_argument("--review-seconds", type=int,
                        help="Soft time allowance for one --close-loop review, including the local audit")
    review.add_argument("--register-source", help="Local RTL file for checking register addresses (up to 256 KiB)")
    review.add_argument("--register-module", help="Select one module in --register-source")
    review.add_argument("--claude-stop", action="store_true", help="Read a Claude Code Stop event on stdin")
    review.add_argument("--retry", action="store_true", help="Ask once for correction on definite conflicts")
    review.add_argument("--close-loop", action="store_true",
                        help="Request at most one focused correction at Stop for actionable issues")
    doctor = sub.add_parser("doctor", help="Inspect the environment and print stdio settings")
    doctor.add_argument("--db", default="rtl-lens.db", help="Index path (default: rtl-lens.db)")
    doctor.add_argument("--root", help="Include this project root for a managed server")
    doctor.add_argument("--client", choices=["all", *cli_views.CLIENTS], default="all")
    doctor.add_argument("--profile", choices=("lean", "full"), help="Set a profile in printed MCP configs")
    doctor.add_argument("--json", action="store_true", help="Print a single JSON report")
    monitor = sub.add_parser("monitor", help="Print a SystemVerilog ownership checker")
    monitor.add_argument(
        "bindings", nargs="?", default="{}", help="JSON bindings, - for stdin, omit for a template"
    )
    monitor.add_argument("--json", action="store_true", help="Include assumptions and bindings")
    for action in ("index", "query", "serve"):
        p = sub.add_parser(action)
        p.add_argument("--db", required=True)
        if action in ("query", "serve"):
            from wave_tools import add_options

            add_options(p)
            p.add_argument(
                "--chain-map", help="Map downstream transfer and report events. Requires --capture"
            )
            p.add_argument(
                "--snapshot-dir", help="Private directory for persistent sampled transaction state"
            )
            p.add_argument(
                "--capture", help="Expose one trusted, completed event log or VCD to this session"
            )
            p.add_argument(
                "--event-map",
                help="Translate sampled log fields for transaction_trace. Requires --capture",
            )
        if action in ("index", "serve"):
            p.add_argument(
                "--root",
                required=action == "index",
                help="With serve, enable managed indexing for this project",
            )
            p.add_argument(
                "--source",
                action="append",
                default=[],
                help="Relative file or source tree, repeatable",
            )
            p.add_argument("-f", "--filelist", action="append", default=[])
            p.add_argument("--paths", choices=["root", "list"], default="root")
            p.add_argument("-I", "--incdir", action="append", default=[])
            p.add_argument(
                "--scripts", action="append", default=[], help="Extra Ruby/Perl directory"
            )
            p.add_argument(
                "--exclude",
                action="append",
                default=[],
                help="Skip this directory name when scanning",
            )
            if action == "index":
                p.add_argument(
                    "--mode",
                    choices=["units", "map", "full"],
                    default="full",
                    help="units: unit locations and .svh/.vh declarations; map: add ports and instances; full: include connectivity and UVM",
                )
                p.add_argument("--rebuild", action="store_true")
                p.add_argument("--verify", action="store_true")
            else:
                import tool_profile

                tool_profile.add_options(p, default="full")
                p.add_argument(
                    "--debug-budget",
                    type=int,
                    default=20,
                    help="Advisory query count after debug_start. Set 0 to disable checkpoints",
                )
                p.add_argument(
                    "--call-budget", type=int, default=20,
                    help="Advisory tool calls per connection. Set 0 to disable.",
                )
                p.add_argument(
                    "--hard-call-limit", action="store_true",
                    help="Refuse further tool calls once the connection reaches --call-budget.",
                )
                p.add_argument(
                    "--auto-refresh",
                    action="store_true",
                    help="Check for changes on queries and refresh automatically (needs --root)",
                )
                p.add_argument(
                    "--focus-mib",
                    type=int,
                    default=256,
                    help="Source size cap per targeted promotion",
                )
                p.add_argument(
                    "--no-uvm-auto",
                    action="store_true",
                    help="Disable automatic detail for likely verification files",
                )
                p.set_defaults(mode="units", rebuild=False, verify=False)
            p.add_argument(
                "--detail",
                action="append",
                default=[],
                help="Full detail for a relative file, folder or glob",
            )
            p.add_argument(
                "--structure",
                action="append",
                default=[],
                help="At least map detail for file/folder/glob",
            )
            p.add_argument(
                "--checkpoint",
                type=int,
                default=128 if action == "serve" else 0,
                help="Commit progress every N files. Rerun to resume",
            )
            p.add_argument(
                "--max-mib",
                type=int,
                default=None,
                help="Optional single-file cap. By default HDL is streamed, scripts capped at 12 MiB",
            )
        if action == "query":
            p.add_argument(
                "--scan-all",
                action="store_true",
                help="Follow transaction windows in one local process, optionally to an evidence line",
            )
            p.add_argument("tool", help="Read-only query name, e.g. overview or signal")
            p.add_argument("arguments", nargs="*", help="key=value pairs or one JSON object")
            p.add_argument("--json", action="store_true", help="Print compact JSON on one line")
    args = cli.parse_args()
    if args.action == "compile-sva":
        import compile_review

        return compile_review.main(args)
    if args.action == "review-answer":
        import answer_audit

        return answer_audit.main(args)
    if args.action == "doctor":
        return cli_views.doctor(args)
    if args.action == "monitor":
        return cli_views.monitor(args)
    if getattr(args, "event_map", None) is not None and args.capture is None:
        cli.error("--event-map requires --capture")
    if getattr(args, "snapshot_dir", None) is not None and args.capture is None:
        cli.error("--snapshot-dir requires --capture")
    if getattr(args, "chain_map", None) is not None and args.capture is None:
        cli.error("--chain-map requires --capture")
    if args.action == "serve" and not 0 <= args.debug_budget <= 10000:
        cli.error("--debug-budget must be between 0 and 10000")
    if args.action == "serve" and not 0 <= args.call_budget <= 10000:
        cli.error("--call-budget must be between 0 and 10000")
    if args.action == "serve" and args.hard_call_limit and not args.call_budget:
        cli.error("--hard-call-limit requires a positive --call-budget")
    if args.action == "serve" and args.auto_refresh and not args.root:
        cli.error("--auto-refresh requires --root")

    # Keep doctor usable on Python installations missing the SQLite extension.
    try:
        import sqlite3
    except ImportError:
        cli.error("This Python installation lacks the sqlite3 module")

    try:
        if args.action == "index":
            import catalog
            from writer_lock import WriterLock

            with WriterLock(args.db):
                catalog.index(args)
        elif args.action == "query":
            cli_views.query(args)
        else:
            import protocol

            protocol.start(args)
    except sqlite3.Error as err:
        sys.exit("EdgeWeave: " + str(err))


def main():
    try:
        return _run()
    except (ValueError, OSError, KeyError) as err:
        sys.exit("EdgeWeave: " + str(err))


if __name__ == "__main__":
    sys.exit(main())
