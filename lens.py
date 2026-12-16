"""Offline RTL navigation for Claude Code MCP and shell clients."""

import argparse
import sys
from pathlib import Path

if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import catalog


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest="action", required=True)
    for action in ("index", "query", "serve"):
        p = sub.add_parser(action)
        p.add_argument("--db", required=True)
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
                    help="units: locations only; map: add ports and instances; full: include connectivity and UVM",
                )
                p.add_argument("--rebuild", action="store_true")
                p.add_argument("--verify", action="store_true")
            else:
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
            p.add_argument("tool")
            p.add_argument("arguments", nargs="?", default="{}", help="JSON object")
    args = cli.parse_args()
    if args.action == "index":
        from writer_lock import WriterLock

        with WriterLock(args.db):
            catalog.index(args)
    else:
        import protocol

        protocol.start(args)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, catalog.sqlite3.Error) as err:
        sys.exit("RTL Lens: " + str(err))
