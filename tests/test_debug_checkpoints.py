"""Exercise evidence preservation and advisory progress on actual stdio connections."""

import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import protocol
from mcp_bench import Stdio
from navigate import Reader
from workflows import Diagnosis

HOME = Path(__file__).resolve().parents[1]
EXAMPLE = """module serializer;
logic [143:0] pool;
wire [4:0] used = take;
wire [7:0] left = total - used;
wire [143:0] rest = pool[71:0] >> (used*8);
endmodule
"""


class DiagnosisTests(unittest.TestCase):
    def test_no_state_for_unrelated_calls_and_disabled_mode(self):
        evidence = {"caution": "source"}
        for budget in (0, 1, 20):
            state = Diagnosis(budget)
            self.assertIsNone(state.observe("overview", evidence))
            self.assertIsNone(state.observe("debug_start", {"state": "running"}))
            self.assertIsNone(state.observe("snippet", evidence))
            self.assertIsNone(state.observe("debug_start", evidence))
            self.assertIsNone(state.observe("index_status", {}))
            self.assertIsNone(state.observe("find", {"state": "running"}))
            self.assertEqual(state.reads, 0)
            if budget == 0:
                self.assertIsNone(state.observe("snippet", evidence))
                self.assertEqual(state.reads, 0)

    def test_resets_and_expiry(self):
        evidence = {"caution": "source"}
        state = Diagnosis(1)
        for name, out in [
            ("index_focus", {}),
            ("index_refresh", {}),
            ("index_cancel", {}),
            ("index_status", {"freshness": {"status": "stale"}}),
            ("signal", {"freshness": {"status": "stale"}, **evidence}),
        ]:
            state.observe("debug_start", evidence)
            self.assertIsNone(state.observe(name, out))
            self.assertIsNone(state.observe("overview", evidence))
        with patch("workflows.time.monotonic", side_effect=[200.0, 2000.0]):
            state.observe("debug_start", evidence)
            self.assertIsNone(state.observe("find", evidence))

    def test_full_response_preserves_exact_cursor_and_text(self):
        reader = type("Stub", (), {"diagnosis": Diagnosis(1)})()
        reader.diagnosis.observe("debug_start", {"caution": "static"})
        result = {"next_offset": 6, "caution": "static", "text": "x" * (protocol.MAX_BYTES - 80)}
        with patch("protocol.invoke", return_value=result):
            rpc = protocol.handle({"method": "tools/call", "params": {"name": "find"}}, reader)
        self.assertEqual(rpc["structuredContent"], result)
        self.assertEqual(json.loads(rpc["content"][0]["text"]), result)


class CheckpointIntegration(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name).resolve()
        self.db = self.folder / "sample.db"
        self.cmd = [sys.executable, "-I", "-B", str(HOME / "lens.py")]
        self.source = self.folder / "ser.sv"
        self.source.write_text(EXAMPLE + ("// end\n" * 80) + "assign v = z[39:0] >> k;\n")
        subprocess.check_output(
            self.cmd + ["index", "--db", str(self.db), "--root", str(self.folder)]
        )

    def open_client(self, *flags):
        client = Stdio(self.cmd + ["serve", "--db", str(self.db), *flags], subprocess.DEVNULL)
        self.addCleanup(client.close)
        client.rpc(
            "initialize",
            {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "checkpoints", "version": "1"},
            },
        )
        client.rpc("notifications/initialized", {}, notify=True)
        return client

    def test_default_timing_and_opt_out(self):
        first = self.open_client()
        other = self.open_client("--debug-budget", "0")
        first.call("debug_start", symptom="Remaining bytes become zero after packing")
        other.call("debug_start", symptom="Remaining bytes become zero after packing")
        events = []
        for i in range(1, 24):
            result = first.call("snippet", file="ser.sv", line=5)
            hint = result.pop("debug_checkpoint", None)
            if hint:
                events.append((i, hint["reads_after_start"], hint["advisory_budget"]))
            self.assertEqual(result, other.call("snippet", file="ser.sv", line=5))
            self.assertEqual(result["width_hint"]["slice_bytes"], 9)
        self.assertEqual(events, [(8, 8, 20), (14, 14, 20), (18, 18, 20)])

    def test_restart_and_error_accounting(self):
        client = self.open_client("--debug-budget", "3")
        for _ in range(2):
            client.call("debug_start", symptom="missing bytes")
            invalid = client.rpc("tools/call", {"name": "snippet", "arguments": {"line": 1}})
            self.assertTrue(invalid["isError"])
            self.assertNotIn("debug_checkpoint", client.call("overview"))
            hint = client.call("snippet", file="ser.sv", line=5)["debug_checkpoint"]
            self.assertEqual(hint["reads_after_start"], 2)

    def test_only_returned_lines_and_no_stale_hint(self):
        reader = Reader(self.db)
        with closing(reader.db):

            def query(**kwargs):
                return protocol.invoke(reader, "snippet", dict(file="ser.sv", **kwargs))

            self.assertNotIn("width_hint", query(line=1, context=0))
            hint = query(line=1, also=[5], context=0)["width_hint"]
            self.assertEqual((hint["target"], hint["line"]), ("rest", 5))
            self.assertEqual([d["line"] for d in hint["declarations"]], [5])
            self.assertNotIn("related", hint)
            with patch("freshness.changed", return_value=True):
                result = query(line=5)
                self.assertEqual(result["freshness"]["status"], "stale")
                self.assertNotIn("width_hint", result)

    def test_clipped_and_omitted_lines_are_not_candidates(self):
        self.source.write_text(
            "assign v = q[23:0] >> k; //"
            + "c" * 450
            + "\n"
            + ("//" + "a" * 300 + "\n") * 60
            + "assign x = e[11:0] >> k;\n"
        )
        subprocess.check_output(
            self.cmd + ["index", "--db", str(self.db), "--root", str(self.folder), "--verify"]
        )
        client = self.open_client()
        for anchors in ({}, {"also": [15]}):
            page = client.call("snippet", file="ser.sv", line=1, context=24, **anchors)
            self.assertTrue(page["truncated"])
            self.assertNotIn("width_hint", page)
        page = client.call("snippet", file="ser.sv", line=1, context=200)
        self.assertLess(page["end_line"], 62)
        self.assertNotIn("width_hint", page)


if __name__ == "__main__":
    unittest.main()
