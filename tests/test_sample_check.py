"""End-to-end tests for opt-in event and assertion queries."""

from contextlib import closing
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import evidence
from evidence import Source
from mcp_bench import Stdio
import protocol
from sample_check import check


HOME = Path(__file__).resolve().parents[1]
RECORDS = """ns=1 ISSUE id=1 busy=0x2 retire=0b10 old0=x old1=1
ns=2 ISSUE id=0 busy=1 retire=0b10 old0=0 old1=1
ns=3 ISSUE id=1 busy=2 retire=3 old0=1 old1=0
ns=4 ISSUE id=1 busy=0 retire=0 old0=x old1=x
ns=5 ISSUE id=0 busy=1 retire=0x1 old0=x old1=0
ns=6 PREISSUE id=1 busy=1
"""
RULE = "!busy[id] || (retire[0] && old0 == id) || (retire[1] && old1 == id)"


class Sampled(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.path = self.root / "run.log"
        self.path.write_text(RECORDS, encoding="utf8")
        self.source = Source(self.path)

    def ask(self, rule=RULE, **kw):
        return check(self.source, "ISSUE", rule, **kw)

    def test_legitimate_overlap_held_unknown_and_failure(self):
        result = self.ask()
        self.assertEqual(result["status"], "violated")
        self.assertEqual(
            result["counts"],
            dict(events=5, passed=3, failed=1, skipped=0, unknown=1, invalid_rows=0),
        )
        self.assertEqual(result["counterexamples"][0]["line"], 2)
        self.assertEqual(result["unknown_examples"][0]["time"], "5")
        self.assertEqual(self.ask(start="3", end="4")["status"], "holds_on_samples")
        self.assertEqual(self.ask(start="5")["status"], "inconclusive")
        self.assertEqual(self.ask(when="id==2")["status"], "vacuous")
        self.assertEqual(self.ask(start="6")["status"], "vacuous")
        self.assertEqual(self.ask("!busy[id]")["counts"]["failed"], 4)
        self.assertEqual(self.ask("1", when="n")["counts"]["unknown"], 5)

    def test_examples_do_not_limit_counts(self):
        got = self.ask("0", limit=1)
        self.assertEqual(len(got["counterexamples"]), 1)
        self.assertEqual(got["counts"]["failed"], 5)
        with patch.object(evidence, "_MAX_LINES", 2):
            result = self.ask("1")
        self.assertTrue(result["partial"])
        self.assertEqual(result["status"], "inconclusive")

    def test_unsupported_and_duplicate_fields(self):
        for bad in (
            "a = b",
            "0 <= id < 2",
            "0 == id < 2",
            "1 > id != 0",
            "a()",
            "a+1",
            "a < -1",
            "a.b",
            "id[1",
            "!",
            "",
            "1 % 0",
            "0x",
            "!" * 20 + "id",
            "x || " * 41 + "x",
            "1" + "0" * 100,
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.ask(bad)
        self.path.write_text("event=ISSUE tag=0 tag=1 id=0008 word=0xA4\n", encoding="utf8")
        self.source = Source(self.path)
        for expr in ("tag", "word[256]", "word[tag]", "!unknown || tag"):
            self.assertEqual(self.ask(expr)["status"], "inconclusive")
        for expr in (
            "1 || tag && 0",
            "id == 8 && word[2]",
            "(id < 9) == 1",
            "!(tag && 0)",
            "id <= 9 && id >= 7 && id != 0",
            "tag || 1",
        ):
            self.assertEqual(self.ask(expr)["status"], "holds_on_samples")

    def test_json_and_stale(self):
        p = self.root / "sample.jsonl"
        p.write_text(
            '{"event":"ISSUE","time":10,"word":true}\n{"event":"ISSUE","time":11,"word":"0xa"}\n',
            encoding="utf8",
        )
        src = Source(p)
        self.assertEqual(check(src, "ISSUE", "word >= 1")["counts"]["passed"], 2)
        p.write_text("{}\n", encoding="utf8")
        d = check(src, "ISSUE", "word")
        self.assertEqual(d["status"], "stale")
        self.assertNotIn("counts", d)

    def test_replacement_after_first_visit(self):
        # Simulate a failed final identity check portably even on Windows.
        with patch.object(self.source, "_check_path", side_effect=[None, OSError()]):
            self.assertEqual(self.ask()["counterexamples"], [])

    def test_budget_does_not_grant_a_pass(self):
        self.path.write_text("ISSUE ok=1\n" * 30000, encoding="utf8")
        d = check(Source(self.path), "ISSUE", " && ".join(["ok"] * 34))
        self.assertEqual(d["status"], "inconclusive")
        self.assertTrue(d["partial"])

    def test_opt_in_only_and_read_only(self):
        self.assertNotIn("assertion_check", protocol.TOOLS)
        self.assertNotIn("trace_events", protocol.EXTRA)
        client = type("Client", (), {})()

        def request(method, **params):
            return protocol._reply(dict(jsonrpc="2.0", id=8, method=method, params=params), client)

        for name in protocol.OBSERVATION:
            self.assertEqual(request("tools/call", name=name)["error"]["code"], -32602)
        protocol.attach(client, self.path)
        for name in protocol.OBSERVATION:
            r = request("tools/call", name=name, arguments={"file": "differing.log"})
            self.assertTrue(r["result"]["isError"])
        got = request("tools/call", name="trace_events", arguments={"tail": True, "limit": 1})
        self.assertEqual(got["result"]["structuredContent"]["rows"][0]["line"], 6)
        p = self.root / "waves.vcd"
        p.write_text("$timescale 1ns $end\n$enddefinitions $end\n", encoding="utf8")
        protocol.attach(client, p)
        self.assertEqual(len(request("tools/list")["result"]["tools"]), 12)
        self.assertEqual(request("tools/call", name="assertion_check")["error"]["code"], -32602)

    def test_cli_and_stdio(self):
        (self.root / "a.sv").write_text("module a(input wire a); endmodule\n", encoding="utf8")
        cmd = [sys.executable, "-I", "-B", str(HOME / "lens.py")]
        args = ["--db", str(self.root / "a.db")]
        root = ["--root", str(self.root)]
        cap = ["--capture", str(self.path)]
        subprocess.check_output(cmd + ["index"] + args + root)
        r = subprocess.check_output(
            cmd
            + ["query"]
            + args
            + cap
            + ["assertion_check", "event=ISSUE", "predicate=" + RULE, "--json"]
        )
        self.assertEqual(json.loads(r)["counts"]["failed"], 1)
        for config, total in (([], 13), (root, 19)):
            with closing(Stdio(cmd + ["serve"] + args + cap + config, subprocess.DEVNULL)) as cli:
                cli.rpc("initialize", {"protocolVersion": "2025-11-25"})
                cli.rpc("notifications/initialized", {}, notify=True)
                self.assertEqual(len(cli.rpc("tools/list", {})["tools"]), total)
                t = cli.call("trace_events", terms="ns=2")
                self.assertEqual(t["rows"][0]["time"], "2")
                q = cli.call("assertion_check", event="ISSUE", predicate=RULE)
                self.assertEqual(q["counts"]["failed"], 1)
                self.assertEqual(cli.call("overview")["capture"]["format"], "log")
