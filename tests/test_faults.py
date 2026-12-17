"""Public integration tests. Create a fresh index and check both stdio and local queries."""

from contextlib import closing
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from mcp_bench import Stdio
from navigate import Reader
import protocol


HOME = Path(__file__).resolve().parents[1]
RTL = """module pump(input logic clk, refill, vent, heat, rst_n,
    output logic [3:0] alarm_code, warning_code);
    localparam logic [7:0] HIGH = 8'h21,
                           LOW = 8'h32;
    wire hazard = heat && !vent;
    always_ff @(posedge clk)
        if (!rst_n) alarm_code <= 0;
        else if (hazard) alarm_code <= HIGH;
        else if (refill) alarm_code <= LOW;
    always_ff @(posedge clk)
        if (vent) warning_code <= 4'd3;
        else if (refill) warning_code <= 4'd4;
endmodule
"""


class FaultTools(unittest.TestCase):
    def build(self, source=RTL, tier="full", duplicate=False):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / "index.db"
        self.src = self.root / "unit.sv"
        self.src.write_text(source, encoding="utf8")
        if duplicate:
            (self.root / "copy.sv").write_text(source, encoding="utf8")
        self.cmd = [sys.executable, "-I", "-B", str(HOME / "lens.py")]
        subprocess.check_output(
            [*self.cmd, "index", "--db", str(self.db), "--root", str(self.root), "--mode", tier]
        )
        self.reader = Reader(self.db)
        self.addCleanup(self.reader.db.close)

    def ask(self, name="alarm_code", module="pump", **kw):
        d = protocol.invoke(self.reader, "fault_trace", dict(module=module, signal=name, **kw))
        self.assertLessEqual(len(protocol.encode(d).encode("utf8")), protocol.MAX_BYTES)
        return d

    def snippet(self, n, context=0):
        return protocol.invoke(
            self.reader, "snippet", dict(file="unit.sv", line=n, context=context)
        )

    def test_typed_word_guard_and_sample(self):
        self.build()
        d = self.ask(observed="0x2")
        self.assertEqual(d["destination"], dict(bits=4, line=2))
        self.assertEqual([w["match"] for w in d["routes"]], ["different", "different", "same"])
        self.assertEqual(d["routes"][-1]["encoded"], "0x2")
        self.assertTrue(d["routes"][-1]["narrowed"])
        self.assertIn(["else", "!( hazard )"], d["routes"][-1]["guards"])
        self.assertEqual(d["evidence"][0]["name"], "hazard")
        self.assertEqual(self.ask(observed="2", limit=1)["routes"][0]["line"], 9)
        self.assertTrue(self.ask(observed="2", limit=1)["partial"])
        self.assertNotIn("match", self.ask()["routes"][0])
        self.assertIn("observed_out_of_range", self.ask(observed="0x12")["stops"])

    def test_context_focus_and_no_implicit_observation(self):
        self.build()
        near = self.snippet(8)
        self.assertEqual(near["fault_hint"]["signal"], "alarm_code")
        self.assertIn(9, near["fault_hint"]["outside_excerpt"])
        self.assertNotIn("fault_hint", self.snippet(1))
        self.assertEqual(self.snippet(12, 12)["fault_hint"]["signal"], "warning_code")
        out = protocol.invoke(
            self.reader,
            "debug_start",
            dict(symptom="错误码异常", module="pump", terms="warning_code"),
        )
        self.assertEqual(out["fault_hint"]["signal"], "warning_code")
        self.assertNotIn("observed", out["fault_hint"]["next"])
        self.assertTrue(all("match" not in r for r in out["fault_hint"]["branches"]))
        self.assertIn(
            "fault_hint", protocol.invoke(self.reader, "debug_start", dict(symptom="错误码异常"))
        )

    def test_missing_ambiguous_and_stale(self):
        self.build(tier="units")
        self.assertEqual(self.ask()["status"], "needs_full")
        self.assertEqual(self.ask(module="typo")["status"], "missing")
        self.build(duplicate=True)
        self.assertEqual(self.ask()["status"], "ambiguous")
        self.assertNotIn("fault_hint", self.snippet(8))
        self.build()
        self.assertEqual(self.ask("absent")["status"], "no_local_driver")
        self.src.write_text(RTL + "// revised\n", encoding="utf8")
        d = self.ask(observed="3")
        self.assertEqual((d["status"], d["routes"], d["evidence"]), ("stale", [], []))
        self.assertNotIn("destination", d)

    def test_bit_and_compound_assignment_are_not_whole_writes(self):
        self.build("""module pump(input logic clk,a,b, output logic [3:0] alarm_code, output wire err);
        wire [1:0] valid;
        assign valid[0] = a;
        assign err = valid[1] || b;
        always_ff @(posedge clk) begin
          if (a) alarm_code[1] <= 1;
          if (b) alarm_code |= 1;
        end
        endmodule
        """)
        self.assertEqual([r["match"] for r in self.ask(observed="1")["routes"]], ["unknown"] * 2)
        self.assertEqual(self.ask("err")["evidence"], [])
        self.assertIn("unverified_lhs", self.ask("err")["stops"])

    def test_constant_scope_and_signedness(self):
        self.build("""module pump(input logic a, output wire alarm_code, output wire [3:0] err);
        if (1) begin : block_a
          localparam CODE = 1'b1;
        end
        wire CODE = a;
        assign alarm_code = CODE;
        localparam logic signed [1:0] S = 2'b11; // localparam S = 3
        assign err = S;
        endmodule
        """)
        d = self.ask(observed="0")
        self.assertIn("shadowed_constant", d["stops"])
        self.assertEqual(d["routes"][0]["match"], "unknown")
        self.assertEqual(self.ask("err", observed="3")["routes"][0]["match"], "unknown")

    def test_incomplete_guard_or_unit(self):
        self.build(RTL.replace("if (hazard)", "if (heat) " * 10 + "if (hazard)"))
        self.assertIn("guard_limit", self.ask()["stops"])
        self.assertNotIn("fault_hint", self.snippet(8))
        self.build(RTL.replace("endmodule", ""))
        self.assertIn("unit_end_unverified", self.ask()["stops"])
        self.assertNotIn("fault_hint", self.snippet(8))

    def test_output_limit_does_not_claim_missing_driver(self):
        guard = 'if (in_value == "' + "甲" * 215 + '")\n'
        self.build(
            "module pump(input logic in_value,output logic alarm_code);\nalways_comb\n"
            + guard * 6
            + "alarm_code = 1;\nendmodule\n"
        )
        d = self.ask()
        self.assertEqual(d["status"], "output_limit")
        self.assertEqual(d["write_lines"], [9])
        self.assertTrue(d["partial"])

    def test_arguments_and_stdio(self):
        self.build()
        for kw in ({"limit": 0}, {"observed": 2}, {"name": "x[1]"}, {"module": "h.sub"}):
            with self.assertRaises(ValueError):
                self.ask(**kw)
        cmd = [
            *self.cmd,
            "serve",
            "--db",
            str(self.root / "managed.db"),
            "--root",
            str(self.root),
            "--detail",
            "unit.sv",
        ]
        with closing(Stdio(cmd, subprocess.DEVNULL)) as c:
            self.assertEqual(c.initialize()["tools"], 17)
            c.build("index_refresh", 30)
            d = c.call("fault_trace", module="pump", signal="alarm_code", observed="1")
            self.assertEqual(d["routes"][1]["match"], "same")
            self.assertEqual(d["freshness"]["status"], "verified")
