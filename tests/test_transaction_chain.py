"""Public demo, source integrity and cold/restarted MCP and CLI paths."""

from contextlib import closing, redirect_stdout, redirect_stderr
import io
import json
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from mcp_bench import Stdio
import protocol
import register_claude
from transaction_chain import chain
from transaction_trace import trace


HOME = Path(__file__).resolve().parents[1]
EXAMPLE = HOME / "dev" / "ownership"
RULES = EXAMPLE / "chain.map"
DEMO = (EXAMPLE / "chain.txt").read_text(encoding="utf8")


class TransactionChainTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.log = self.root / "log with space.txt"
        self.log.write_bytes(DEMO.encode())
        self.state = self.root / "snapshot"
        self.db = self.root / "tmp.db"

    def open_reader(self, mapping=RULES, store=None):
        reader = SimpleNamespace()
        protocol.attach(reader, self.log, chain_map=mapping, snapshot_dir=store)
        return reader

    def check_demo(self, out):
        self.assertEqual(out["status"], "found")
        self.assertTrue(out["consume_observed"])
        timeline = {evt["action"]: evt for evt in out["timeline"]}
        self.assertEqual(timeline["previous_return"]["data"], "0x7b")
        self.assertEqual(timeline["previous_retire"]["time"], "20")
        self.assertEqual(timeline["return"]["data"], "0x42")
        self.assertEqual(timeline["consume"]["time"], "22")
        self.assertEqual(timeline["transform"]["key"], 8)
        self.assertEqual(timeline["report"]["addr"], "0x180")
        release = out["release_context"]
        self.assertTrue(release["same_as_previous_return"])
        self.assertEqual(release["released"]["addr"], "0x100")
        self.assertEqual(release["remaining"]["addr"], "0x240")
        self.assertEqual(out["first_observations"]["overlap"]["line"], 4)
        self.assertLessEqual(len(protocol.encode(out).encode()), protocol.MAX_BYTES)

    def test_cache_isolation_slots_and_raw_jump(self):
        reader = self.open_reader()
        cold = protocol.invoke(reader, "transaction_chain", {})
        self.check_demo(cold)
        self.assertFalse(cold["partial"])
        hop = cold["next_call"]
        cold["timeline"].clear()
        warm = protocol.invoke(reader, "transaction_chain", {})
        self.check_demo(warm)
        self.assertTrue(warm["chain_cache_hit"])
        row = protocol.invoke(reader, hop["name"], hop["arguments"])["rows"][0]
        self.assertEqual(row["line"], 13)
        self.assertEqual(chain(reader.capture, slot=1)["status"], "no_match")
        self.check_demo(chain(reader.capture, time="22", slot=2))
        report = chain(reader.capture, time="24")
        self.check_demo(report)
        self.assertFalse(report["partial"])
        self.assertEqual(report["range"], "in_range")
        self.assertEqual(report["ownership_range"], "after_last")
        self.assertTrue(chain(reader.capture, time="25")["partial"])
        self.assertEqual(chain(reader.capture, time="19")["status"], "no_match")
        self.assertEqual(trace(reader.capture)["counts"]["replay_mismatch"], 1)
        self.log.write_bytes(b"replacement\n")
        stale = chain(reader.capture)
        self.assertEqual((stale["status"], stale["timeline"]), ("stale", []))

    def test_map_is_required_for_consume_and_reread_across_sessions(self):
        reader = self.open_reader(store=self.state)
        self.check_demo(chain(reader.capture))
        bare = chain(self.open_reader(None, self.state).capture)
        self.assertTrue(bare["scan"]["snapshot"]["restored"])
        self.assertFalse(bare["consume_observed"])
        self.assertTrue(bare["partial"])
        self.assertIn("retire", [x["action"] for x in bare["timeline"]])
        other = self.root / "other.map"
        other.write_text("TAKE consume stream=4 slot=bank data=word", encoding="utf8")
        rerun = chain(self.open_reader(other, self.state).capture)
        self.assertTrue(rerun["scan"]["snapshot"]["restored"])
        self.assertFalse(rerun["consume_observed"])

    def test_no_inference_from_absent_or_healthy_records(self):
        for text in (
            "",
            "ns=1 RESET\n",
            DEMO.replace("ns=21 RETURN id=4 slot=2 data=0x42\n", ""),
            DEMO.replace(
                "ns=20 REPLAY stream=0 slot=2 data=0x7b", "ns=21 REPLAY stream=0 slot=2 data=0x42"
            ),
        ):
            with self.subTest(text=text):
                self.log.write_bytes(text.encode())
                out = chain(self.open_reader().capture)
                self.assertEqual((out["status"], out["timeline"]), ("no_match", []))
                self.assertFalse(out["consume_observed"])

    def test_mcp_and_registration_contract(self):
        cap = self.open_reader()
        for args in (
            dict(chain_map="elsewhere"),
            dict(time="12ns"),
            dict(slot=-1),
            dict(segments=9),
            dict(cursor="bad"),
            dict(time=""),
        ):
            with self.assertRaises(ValueError):
                protocol.invoke(cap, "transaction_chain", args)
        with self.assertRaises(ValueError):
            protocol.attach(SimpleNamespace(), None, chain_map=RULES)
        self.log = self.root / "wave.vcd"
        self.log.write_text("#1\n", encoding="utf8")
        with self.assertRaises(ValueError):
            self.open_reader()
        args = [
            "--dry-run",
            "--root",
            str(self.root),
            "--db",
            str(self.db),
            "--chain-map",
            str(RULES),
        ]
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            register_claude.main(args)
        text = io.StringIO()
        with redirect_stdout(text):
            register_claude.main(args + ["--capture", str(EXAMPLE / "chain.txt")])
        cmd = shlex.split(text.getvalue().splitlines()[-1])
        self.assertEqual(cmd[-2:], ["--chain-map", str(RULES)])

    @patch("evidence._MAX_LINES", 5)
    def test_resumed_chain_and_changed_mapping(self):
        reader = self.open_reader(store=self.state)
        out = chain(reader.capture)
        self.assertEqual(out["status"], "indexing")
        next_args = out["next_call"]["arguments"]
        reader = self.open_reader(store=self.state)
        with self.assertRaises(ValueError):
            chain(reader.capture, **next_args)
        for _ in range(8):
            out = chain(reader.capture, **({} if _ == 0 else out["next_call"]["arguments"]))
            if out["status"] == "found":
                break
            self.assertEqual(out["next_call"]["name"], "transaction_chain")
        self.check_demo(out)
        self.assertTrue(out["scan"]["snapshot"]["restored"])

    def test_sparse_segments_stdio_and_cli(self):
        lines = DEMO.splitlines()
        for index in (15, 12):
            lines.insert(index, "note\n" * 120000)
        self.log.write_bytes("\n".join(lines).encode())
        cmd = [sys.executable, "-IB", str(HOME / "lens.py")]
        db = ["--db", str(self.db)]
        opts = db + [
            "--capture",
            str(self.log),
            "--chain-map",
            str(RULES),
            "--snapshot-dir",
            str(self.state),
        ]
        subprocess.check_output(
            cmd + ["index", "--root", str(EXAMPLE), "--source", "slots.sv"] + db
        )
        first = json.loads(
            subprocess.check_output(cmd + ["query"] + opts + ["transaction_chain", "--json"])
        )
        self.assertEqual(first["status"], "indexing")
        self.assertNotIn("next_call", first)
        full = json.loads(
            subprocess.check_output(
                cmd + ["query"] + opts + ["--scan-all", "transaction_chain", "--json"]
            )
        )
        self.check_demo(full)
        with closing(Stdio(cmd + ["serve"] + opts, subprocess.DEVNULL)) as client:
            client.rpc("initialize", {"protocolVersion": "2025-11-25"})
            client.rpc("notifications/initialized", {}, notify=True)
            restored = client.call("transaction_chain")
            self.assertTrue(restored["scan"]["snapshot"]["restored"])
            self.assertEqual(restored["timeline"], full["timeline"])
            self.assertTrue(client.call("transaction_chain")["chain_cache_hit"])
