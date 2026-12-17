"""Operator opt-in, atomic replacement, invalidation and real restart checks."""

from contextlib import closing, redirect_stdout, redirect_stderr
import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import evidence
from mcp_bench import Stdio
import protocol
import register_claude
from transaction_trace import trace
from writer_lock import WriterLock


HOME = Path(__file__).resolve().parents[1]
LOG = (HOME / "dev/ownership/transactions.txt").read_text(encoding="utf8")


class SnapshotStoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.private = self.root / "private state"
        self.path = self.root / "input.log"
        self.path.write_bytes(LOG.encode())
        self.db = self.root / "index.db"

    def bind(self, config=None):
        reader = SimpleNamespace()
        protocol.attach(reader, self.path, config, self.private)
        return reader.capture

    def test_opt_in_only_and_skip_tool_supplied_mapping(self):
        reader = SimpleNamespace()
        protocol.attach(reader, self.path)
        out = trace(reader.capture)
        self.assertNotIn("snapshot", out["scan"])
        self.assertFalse(self.private.exists())
        with self.assertRaises(ValueError):
            protocol.invoke(reader, "transaction_trace", dict(snapshot_dir=str(self.private)))
        with self.assertRaises(ValueError):
            protocol.attach(reader, None, snapshot_dir=self.private)
        cap = self.bind()
        for args in (dict(mapping="X reset"), dict(slot=2)):
            self.assertEqual(trace(cap, **args)["scan"]["snapshot"]["status"], "skipped")
        self.assertFalse(cap.store.path.exists())
        self.path = self.root / "sample.vcd"
        self.path.write_bytes(b"$enddefinitions $end")
        with self.assertRaises(ValueError):
            self.bind()

    def test_restart_preserves_pending_sample_and_regenerates_cursor(self):
        expected = trace(evidence.Source(self.path))
        with patch.object(evidence, "_MAX_LINES", 3):
            result = trace(self.bind())
            while result["scan"]["resumable"]:
                cap = self.bind()
                previous = result["next_call"]["arguments"]
                now = trace(cap)
                self.assertTrue(now["scan"]["snapshot"]["restored"])
                self.assertTrue(now["scan"]["cache_hit"])
                self.assertEqual(now["examples"], result["examples"])
                self.assertNotEqual(previous, now["next_call"]["arguments"])
                with self.assertRaises(ValueError):
                    trace(cap, **previous)
                result = trace(cap, **now["next_call"]["arguments"])
            self.assertEqual(result["counts"], expected["counts"])
            self.assertEqual(result["witness"], expected["witness"])
            cap = self.bind()
            with patch.object(cap, "segment", side_effect=AssertionError("unnecessary rescan")):
                hot = trace(cap)
            self.assertTrue(hot["scan"]["complete"])
            self.assertTrue(hot["scan"]["snapshot"]["restored"])
            self.assertEqual(hot["counts"], expected["counts"])
            if os.name == "posix":
                self.assertEqual(cap.store.path.stat().st_mode & 0o077, 0)

    def test_changed_mapping_and_file_are_not_reused(self):
        cfg = self.root / "fields.map"
        cfg.write_text("PICK pick slot=slot", encoding="utf8")
        cap = self.bind(cfg)
        self.assertEqual(trace(cap)["counts"]["pick"], 3)
        cfg.write_text("RETIRE reset", encoding="utf8")
        out = trace(self.bind(cfg))
        self.assertEqual(out["scan"]["snapshot"]["previous"], "changed")
        self.assertEqual(out["counts"]["pick"], 0)
        self.assertEqual(out["counts"]["reset"], 3)
        self.path.write_bytes(b"ns=1 RETIRE\n")
        stale = trace(cap)
        self.assertEqual(stale["status"], "stale")
        self.assertFalse(stale["counts"])
        out = trace(self.bind(cfg))
        self.assertFalse(out["scan"]["cache_hit"])
        self.assertEqual(out["counts"]["reset"], 1)

    def test_corruption_rebuilds_without_stale_evidence(self):
        cap = self.bind()
        expected = trace(cap)
        name = cap.store.path
        data = name.read_bytes()
        for broken in (
            data[:7],
            data + b"trailing",
            bytes(len(data)),
            data[:-1] + bytes([data[-1] ^ 1]),
        ):
            name.write_bytes(broken)
            got = trace(self.bind())
            self.assertEqual(got["scan"]["snapshot"]["previous"], "invalid")
            self.assertFalse(got["scan"]["cache_hit"])
            self.assertEqual(got["counts"], expected["counts"])
            self.assertTrue(trace(self.bind())["scan"]["snapshot"]["restored"])

    def test_lock_and_disk_failure_keep_previous_good_checkpoint(self):
        with patch.object(evidence, "_MAX_LINES", 2):
            cap = self.bind()
            prefix = trace(cap)
            path = cap.store.path
            saved = path.read_bytes()
            with WriterLock(path):
                second = trace(cap, **prefix["next_call"]["arguments"])
            self.assertEqual(second["scan"]["snapshot"]["status"], "busy")
            self.assertEqual(path.read_bytes(), saved)
            with patch("snapshot_store.os.replace", side_effect=OSError("disk full")):
                third = trace(cap, **second["next_call"]["arguments"])
            self.assertEqual(third["scan"]["snapshot"]["status"], "unavailable")
            self.assertEqual(path.read_bytes(), saved)
            self.assertEqual(list(self.private.glob("*.tmp")), [])
            self.assertEqual(trace(self.bind())["scan"]["lines"], 2)

    def test_slower_writer_cannot_move_progress_backwards(self):
        with patch.object(evidence, "_MAX_LINES", 2):
            a, b = self.bind(), self.bind()
            first = trace(a)
            second = trace(b)
            end = trace(b, **dict(second["next_call"]["arguments"], segments=8))
            self.assertTrue(end["scan"]["complete"])
            old = trace(a, **first["next_call"]["arguments"])
            self.assertEqual(old["scan"]["snapshot"]["status"], "newer_on_disk")
            self.assertTrue(trace(self.bind())["scan"]["complete"])

    def test_dry_run_does_not_create_snapshot_files(self):
        options = [
            "--dry-run",
            "--db",
            str(self.db),
            "--root",
            str(self.root),
            "--snapshot-dir",
            str(self.private),
        ]
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            register_claude.main(options)
        out = io.StringIO()
        with redirect_stdout(out):
            register_claude.main(options + ["--capture", str(self.path)])
        cmd = shlex.split(out.getvalue().splitlines()[-1])
        self.assertEqual(cmd[-2:], ["--snapshot-dir", str(self.private)])
        self.assertFalse(self.private.exists())

    def test_real_mcp_and_cli_restart(self):
        self.path.write_bytes(b"note\n" * 119987 + LOG.encode())
        (self.root / "x.sv").write_text("module x; endmodule", encoding="utf8")
        cmd = [sys.executable, "-IB", str(HOME / "lens.py")]
        db = ["--db", str(self.db)]
        capture = ["--capture", str(self.path), "--snapshot-dir", str(self.private)]
        subprocess.check_output(cmd + ["index", "--root", str(self.root)] + db)

        def query(*options):
            return json.loads(
                subprocess.check_output(cmd + ["query"] + db + capture + list(options) + ["--json"])
            )

        first = query("transaction_trace")
        self.assertFalse(first["scan"]["complete"])
        self.assertEqual(first["scan"]["snapshot"]["status"], "saved")
        final = query("--scan-all", "transaction_trace")
        self.assertTrue(final["scan"]["complete"])
        self.assertTrue(final["scan"]["snapshot"]["restored"])
        self.assertEqual(final["counts"]["replay_early"], 1)
        with closing(Stdio(cmd + ["serve"] + db + capture, subprocess.DEVNULL)) as cli:
            cli.rpc("initialize", {"protocolVersion": "2025-11-25"})
            cli.rpc("notifications/initialized", {}, notify=True)
            found = cli.call("transaction_at", time="21")
            self.assertTrue(found["scan"]["snapshot"]["restored"])
            self.assertEqual(found["candidates"][0]["kind"], "replay_early")
            self.assertEqual(found["candidates"][0]["line"], 120000)
            self.assertTrue(cli.call("transaction_at", time="21")["window"]["cache_hit"])
            self.assertEqual(cli.call("trace_events", from_line=120000)["rows"][0]["time"], "20")
        selected = query("--scan-all", "transaction_at", "time=21", "slot=2", "limit=1")
        self.assertEqual(selected["candidates"], found["candidates"][:1])
