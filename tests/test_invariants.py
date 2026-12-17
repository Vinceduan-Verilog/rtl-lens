"""Exercise allocation-time checks through the public query handlers."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import protocol


PICK = """module choose(input logic [3:0] pool, output logic [1:0] grant);
    always_comb begin
        grant = 0;
        for (int n=3; n>=0; n--) if (pool[n]) grant = n;
    end
endmodule
"""
BANK = """module stations(input clk, rst_n, flush, issue, accept,
    input [1:0] drain, input [1:0] view[2], archived[2]);
    logic [3:0] choices, in_use;
    logic [1:0] chosen, held;
    always_comb begin
        choices = ~in_use;
        for (int i=0; i<2; i++)
            if (drain[i]) choices[view[i]] = 1'b1;
    end
    choose u_choose(.pool(choices), .grant(chosen));
    always_ff @(posedge clk or negedge rst_n)
        if (!rst_n) held <= 0;
        else if (issue) held <= chosen;
    always_ff @(posedge clk or negedge rst_n)
        if (!rst_n) in_use <= '0;
        else if (flush) in_use <= 0;
        else begin
            for (int i=0; i<2; i++)
                if (drain[i]) in_use[archived[i]] <= 0;
            if (accept) in_use[held] <= 1;
        end
endmodule
"""
DIRECT = """module stations(input clk, issue, release_en, input [1:0] view, archived);
    logic [3:0] choices, in_use;
    logic [1:0] chosen;
    always_comb begin
        choices = ~in_use;
        if (release_en) choices[view] = 1;
    end
    choose u_choose(.pool(choices), .grant(chosen));
    always_ff @(negedge clk) begin
        if (release_en) in_use[archived] <= 0;
        if (issue) in_use[chosen] <= 1;
    end
endmodule
"""
HOME = Path(__file__).resolve().parents[1]


class Ownership(unittest.TestCase):
    def build(self, rtl=BANK, child=PICK):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        self.src = folder / "unit.sv"
        self.src.write_text(rtl, encoding="utf8")
        self.child = folder / "child.sv"
        self.child.write_text(child, encoding="utf8")
        db = folder / "facts.db"
        subprocess.check_output(
            [
                sys.executable,
                "-IB",
                str(HOME / "lens.py"),
                "index",
                "--root",
                str(folder),
                "--db",
                str(db),
                "--mode",
                "full",
            ]
        )
        self.reader = protocol.Reader(db)
        self.addCleanup(self.reader.db.close)

    def check(self, signal="choices"):
        result = protocol.invoke(self.reader, "cycle_trace", dict(module="stations", signal=signal))
        self.assertLessEqual(len(protocol.encode(result).encode("utf8")), protocol.MAX_BYTES)
        return result["checks"][0]

    def test_staged_selection_and_simultaneous_retirements(self):
        self.build()
        check = self.check()
        iv = check["invariant"]
        self.assertEqual(iv["kind"], "no_live_reuse")
        self.assertEqual(iv["event"], "issue")
        self.assertEqual(iv["chosen"], "chosen")
        self.assertEqual(iv["lines"], [6, 8, 10, 13, 19, 20])
        self.assertEqual(
            iv["sv"],
            "always @(posedge clk) if (rst_n && !flush && issue) "
            "assert (!in_use[chosen] || (drain[0] && archived[0] == chosen) "
            "|| (drain[1] && archived[1] == chosen));",
        )
        self.assertIn("Do not assert equality", check["check"])
        self.assertNotIn("view", iv["sv"])
        self.assertEqual(self.check("in_use")["invariant"], iv)
        self.assertLessEqual(len(json.dumps(iv)), 1000)
        near = protocol.invoke(self.reader, "snippet", dict(file="unit.sv", line=8, context=0))
        self.assertEqual(near["cycle_context"]["invariant"], iv)
        self.assertIn(13, near["cycle_context"]["outside_excerpt"])
        leads = protocol.invoke(
            self.reader, "debug_start", dict(module="stations", symptom="credits lost")
        )
        self.assertEqual(leads["cycle_hint"]["invariant"], iv)

    def test_direct_allocation_samples_same_edge(self):
        self.build(DIRECT)
        iv = self.check()["invariant"]
        self.assertEqual(
            iv["sv"],
            "always @(negedge clk) if (issue) assert (!in_use[chosen] "
            "|| (release_en && archived == chosen));",
        )

    def test_bound_lane_count_and_event_guard(self):
        rtl = (
            BANK.replace("i<2; i++", "i<3; ++i")
            .replace("input [1:0] drain", "input [2:0] drain")
            .replace("view[2], archived[2]", "view[3], archived[3]")
        )
        self.build(rtl)
        iv = self.check()["invariant"]
        self.assertEqual(len(iv["release"]), 3)
        self.assertIn("(drain[2] && archived[2] == chosen)", iv["sv"])
        self.assertNotIn("accept", iv["sv"])
        self.build(BANK.replace("if (issue)", "if (flush)"))
        self.assertNotIn("invariant", self.check())

    def test_incomplete_units_and_oversize_examples_have_no_assertion(self):
        for rtl, child in [
            (BANK.replace("endmodule", ""), PICK),
            (BANK, PICK.replace("endmodule", "")),
            (BANK.replace("chosen", "n" * 148), PICK),
        ]:
            with self.subTest(rtl=rtl, child=child):
                self.build(rtl, child)
                self.assertNotIn("invariant", self.check())

    def test_unsupported_or_ambiguous_allocation_keeps_index_evidence(self):
        for before, after in [
            ("held <= chosen", "held <= chosen + 1"),
            ("held <= chosen;", "held <= chosen; else held <= other;"),
            ("posedge clk", "negedge clk"),
            ("if (issue)", "if (issue && enabled)"),
            ("in_use[held]", "in_use[held[0]]"),
            ("in_use[held] <= 1;", "in_use[held] <= 1; if (drain[0]) in_use[other] <= 0;"),
            ("in_use[held] <= 1;", "in_use[held] <= 1; if (kill) in_use <= 0;"),
            ("i<2", "i<DEPTH"),
            ("i<2", "i<99"),
            ("i++", "i+=2"),
            ("archived[i]", "archived[j]"),
            ("endmodule", "assign chosen = held;\nendmodule"),
        ]:
            with self.subTest(after=after):
                self.build(BANK.replace(before, after, 1 if before == "posedge clk" else -1))
                self.assertNotIn("invariant", self.check())

    def test_wiring_requires_known_directions_same_instance_and_fresh_child(self):
        for rtl, child in [
            (BANK, PICK.replace("output logic", "input logic")),
            (BANK, PICK + PICK),
            (BANK.replace(".grant(chosen)", ".grant(chosen[0])"), PICK),
            (BANK.replace(".grant(chosen)", ".grant(other)); choose u2(.grant(chosen)"), PICK),
            (BANK.replace("endmodule", "choose u2(.grant(chosen));\nendmodule"), PICK),
        ]:
            with self.subTest(rtl=rtl, child=child):
                self.build(rtl, child)
                self.assertNotIn("invariant", self.check())
        self.build()
        self.child.write_text(PICK + "// edited", encoding="utf8")
        self.assertNotIn("invariant", self.check())

    def test_driver_budget_limits_proposals(self):
        extra = "\n".join(f"wire z{i} = issue;" for i in range(1100))
        self.build(BANK.replace("endmodule", extra + "\nendmodule"))
        self.assertNotIn("invariant", self.check())

    def test_fixed_path_does_not_generate_a_false_mismatch(self):
        self.build(BANK.replace("choices[view[i]]", "choices[archived[i]]"))
        result = protocol.invoke(
            self.reader, "cycle_trace", dict(module="stations", signal="choices")
        )
        self.assertEqual(result["checks"], [])
