"""Offline acceptance test for an unpacked kit. Does not register a server."""

import os
from pathlib import Path
import sys
import tempfile
import unittest

HOME = Path(__file__).resolve().parent
sys.path.insert(0, str(HOME))


def main():
    if sys.version_info < (3, 8):
        sys.exit("Python >= 3.8 required")
    try:
        import sqlite3
    except ImportError:
        sys.exit("This Python installation lacks the sqlite3 module")
    from mcp_bench import Stdio

    print(
        "Python",
        sys.version.split()[0],
        "SQLite",
        sqlite3.sqlite_version,
        "OS",
        sys.platform,
        flush=True,
    )
    if sqlite3.sqlite_version_info < (3, 8, 2):
        sys.exit("SQLite >= 3.8.2 required")
    with tempfile.TemporaryDirectory(prefix="rtl-lens-") as tmp, tempfile.TemporaryFile() as log:
        db = Path(tmp) / "demo.db"
        cmd = [
            sys.executable,
            "-I",
            "-B",
            str(HOME / "lens.py"),
            "serve",
            "--root",
            str(HOME / "example"),
            "--db",
            str(db),
            "-f",
            "design.f",
            "--scripts",
            "scripts",
        ]
        c = Stdio(cmd, log)
        try:
            init = c.initialize()
            print("MCP", init, flush=True)
            if init["tools"] != 17 or c.call("index_status")["state"] != "empty":
                raise RuntimeError("Unexpected tools or initial state")
            c.build("index_refresh", 60)
            diag = c.call("debug_start", symptom="Downstream backpressure stalls the pipeline")
            if not any("ready" in item["signal"] for item in diag["signals"]):
                raise RuntimeError("Missing handshake entry point")
            if not any(
                item["line"] == 18
                for item in c.call("debug_start", symptom="UVM_FATAL [CFG]")["evidence"]
            ):
                raise RuntimeError("Missing UVM report location")
            if sum(row["files"] for row in c.call("overview")["sources"]) != 5:
                raise RuntimeError("Incomplete example index")
            for module in ("stream_top", "byte_stage"):
                c.build("index_focus", 60, module=module, tier="full")
            sig = c.call("signal", module="stream_top", signal="in_ready", depth=7)["steps"]
            uvm = c.call("uvm", scope="stream_env", kind="connect")["items"]
            scripts = c.call("origin", module="byte_stage")["script_sites"]
            if (
                [s["detail"] for s in sig if s["kind"] == "bind"]
                != ["in_ready", "mid_ready", "mid_ready", "out_ready"]
                or [s["target"] for s in uvm] != ["sb.observed"]
                or sorted(s["target"] for s in scripts) != ["read", "write"]
            ):
                raise RuntimeError("Unexpected RTL, UVM or script evidence")
            if not c.call("search_file", file="rtl/stream_top.sv", text="mid_ready")["items"]:
                raise RuntimeError("Missing source match")
            print(
                "PASS  in_ready -> mid_ready -> out_ready | mon.ap -> sb.observed | Ruby + Perl",
                flush=True,
            )
        finally:
            c.close()
        c = Stdio(cmd + ["--profile", "lean"], log)
        try:
            init = c.initialize()
            if init["tools"] != 16 or c.call("index_status")["state"] != "ready":
                raise RuntimeError("Lean connection failed to reuse the existing index")
            if (
                c.call("signal", module="stream_top", signal="in_ready", depth=7)["steps"] != sig
                or c.call("uvm", scope="stream_env", kind="connect")["items"] != uvm
                or c.call("origin", module="byte_stage")["script_sites"] != scripts
            ):
                raise RuntimeError("Lean connection changed RTL, UVM or script evidence")
            print("PASS  lean | same index and identical RTL, UVM and script results", flush=True)
        finally:
            c.close()
    if "--all" in sys.argv[1:]:
        os.chdir(str(HOME))
        suite = unittest.defaultTestLoader.discover("tests")
        if not unittest.TextTestRunner().run(suite).wasSuccessful():
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
