"""Exercise the CLI and MCP surfaces together on public synthetic samples."""

import json
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import cli_views
import protocol
from transaction_monitor import DEFAULT_BINDINGS, emit_monitor

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "dev" / "ownership"


class TransactionTools(unittest.TestCase):
    def setUp(self):
        self.reader = SimpleNamespace()
        protocol.attach(self.reader, DEMO / "path.txt")
        self.proposed = json.loads((DEMO / "path.json").read_text(encoding="utf8"))

    def ask(self, **options):
        result = protocol.invoke(self.reader, "transaction_chain", options)
        self.assertLessEqual(len(protocol.encode(result).encode("utf8")), protocol.MAX_BYTES)
        return result

    def test_generated_source_is_not_a_verdict(self):
        args = dict(DEFAULT_BINDINGS, busy="held", flush="flush", pause="freeze")
        args["retire"] = [{"fire": f"take[{i}]", "slot": f"slot[{i}]"} for i in range(4)]
        for supplied in ({}, args):
            out = self.ask(monitor=supplied)
            self.assertEqual(out["status"], "generated")
            self.assertEqual(out["timeline"], [])
            self.assertEqual(out["freshness"]["checked"], 0)
            self.assertEqual(out["monitor"], emit_monitor(supplied))
        self.assertFalse(hasattr(self.reader.capture, "transaction_scan"))

    def test_cli_with_and_without_binding(self):
        cmd = [sys.executable, "-IB", str(ROOT / "lens.py"), "monitor"]
        self.assertEqual(
            subprocess.check_output(cmd).decode().splitlines(),
            emit_monitor()["source"].splitlines(),
        )
        supplied = dict(DEFAULT_BINDINGS, slots=7)
        out = subprocess.check_output([*cmd, "-", "--json"], input=json.dumps(supplied).encode())
        self.assertEqual(json.loads(out), self.ask(monitor=supplied)["monitor"])
        for raw in (b"null", b"[]", b"[" * 2000, b" " * 16385):
            bad = subprocess.run([*cmd, "-"], input=raw, capture_output=True)
            self.assertNotEqual(bad.returncode, 0)
            self.assertNotIn(b"Traceback", bad.stderr)
            self.assertFalse(bad.stdout)

    def test_invalid_parameters_never_scan(self):
        for args in (
            dict(monitor={}, cursor="x"),
            dict(monitor=None),
            dict(monitor={}, self_check=[]),
            dict(monitor={"clock": "clk"}),
            dict(self_check=self.proposed["self_check"], review=True),
            dict(self_check=self.proposed["self_check"], slot=0),
        ):
            with self.assertRaises(ValueError):
                self.ask(**args)
        self.assertFalse(hasattr(self.reader.capture, "transaction_scan"))

    def test_path_with_cli_anchor(self):
        reader = self.reader
        direct = self.ask(**self.proposed)
        self.assertEqual(direct["status"], "consistent_on_samples")
        # Emulate a far-away three-line selection without shipping a large log.
        with patch("evidence._MAX_LINES", 2):
            sample = [dict(line=3, event="DONE", role="source", time="30", fields={"ok": 1})]
            out = cli_views._query_capture(
                reader, "transaction_chain", {"self_check": sample}, True
            )
        self.assertEqual(out["timeline"][0]["time"], "30")
        self.assertEqual(out["status"], "inconclusive")
        self.assertEqual(out["freshness"]["status"], "verified")
        self.assertIn("consume", out["missing"])

    def test_checked_window_is_independent_of_unrelated_suffix(self):
        protocol.attach(self.reader, DEMO / "path.txt")
        original = self.reader.capture.segment
        seen = []

        def segment(byte, line, visit, unit):
            def observe(row):
                seen.append(row["line"])
                return visit(row)

            return original(byte, line, observe, unit)

        path = self.proposed["self_check"][:1]
        with patch.object(self.reader.capture, "segment", segment):
            out = self.ask(self_check=path)
        self.assertEqual(seen, [1, 2])
        self.assertEqual(out["window"]["last"], 1)
        self.assertFalse(out["window"]["truncated"])
        self.assertEqual(out["status"], "inconclusive")

    def test_supported_claim_does_not_imply_checked_path(self):
        protocol.attach(self.reader, DEMO / "crossing.txt", chain_map=DEMO / "chain.map")
        for review in (False, True):
            partial = self.ask(review=review, claims={"accept_time": 18})["completeness"]
            self.assertEqual(partial["claim_status"], "supported")
            check = partial["timing_audit"]
            self.assertEqual(check["status"], "unchecked")
            self.assertEqual(check["unchecked_count"], len(partial["untested_times"]))
            self.assertNotIn("current_accept_time", partial["untested_times"])
            conflict = self.ask(review=review, claims={"consume_time": 20})["completeness"]
            self.assertEqual(conflict["timing_audit"]["status"], "contradicted")
            self.assertIn("consume_time", conflict["contradicted"])
