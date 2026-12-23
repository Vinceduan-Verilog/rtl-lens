"""Changes in review cost must not erase conflicts, covered lines or independent checks."""

import copy
import unittest

import debug_excerpts
import protocol
import review_time
import test_compact_feedback
import test_debug_selection
from test_time39 import decide


class ShortReview(unittest.TestCase):
    def grounded(self):
        out = test_compact_feedback.repeated()
        # The missing control and a transfer are leads. They cannot certify
        # duplicate events. Preserve the unresolved sites in the warning.
        out["anchors"] = {"lines": [1, 2, 3, 8]}
        out["edit_plan"]["characters"] = 3300
        out["segments"]["precompute"]["steps"][2]["roles"].append("later_state")
        out["segments"]["stages"] = [{"stage": "transfers", "missing": [5]}]
        return out

    def test_long_rewrite_policy_keeps_the_warning(self):
        report = self.grounded()
        original = copy.deepcopy(report)
        self.assertEqual(decide(report, 180)["decision"], "block")
        out = decide(report, 120)
        self.assertNotIn("decision", out)
        for ref in ("L4", "L5", "保留首稿"):
            self.assertIn(ref, out["systemMessage"])
        self.assertEqual(original, report)
        for key, value in (("anchors", {"lines": [3]}), ("checker_anchors", {}),
                           ("edit_plan", {"characters": 800})):
            self.assertEqual(decide({**report, key: value}, 120)["decision"], "block")

    def test_no_advisory_downgrade_for_hard_errors_or_stage_gaps(self):
        r = self.grounded()
        for field, value in (
            ("conflicts", 1), ("compilation", {"status": "failed"}),
            ("assertion_preflight", {"risks": 1}), ("mapping_hint", "核实时钟"),
            ("handoffs", {"check_lines": [3]}), ("index_claims", {"conflicts": 1}),
        ):
            with self.subTest(field=field):
                item = {**r, field: value}
                self.assertFalse(review_time._advisory_only(item, 118))
                self.assertEqual(decide(item, 120)["decision"], "block")
        for role in ("transfer", "start", "lookahead", "later_state", "new_role"):
            changed = copy.deepcopy(r)
            changed["segments"]["precompute"]["steps"][3]["roles"] = [role]
            self.assertEqual(decide(changed, 120)["decision"], "block")
        r["segments"]["stages"].append({"stage": "visible_blocked", "missing": [14]})
        self.assertEqual(decide(r, 120)["decision"], "block")

    def test_compact_turn_keeps_locations_and_clock_corrections(self):
        report = self.grounded()
        report["conflicts"] = 1
        report["issues"] = [{"line": 12, "log_lines": [9], "kind": "field"}]
        out = decide(report, 120)
        self.assertEqual(out["decision"], "block")
        for term in ("L12", "L9", "L4", "L5", "不再调用"):
            self.assertIn(term, out["reason"])
        self.assertNotIn("decision", decide(report, 120, retry=False))


class Excerpts(unittest.TestCase):
    project = test_debug_selection.Selection.project
    source = """module fifo_count(input logic clk,push,output logic [7:0] count);
    always_ff @(posedge clk)
        if(push)
            count <= count + 1;
endmodule
"""

    def test_mcp_adds_verified_lines_without_displacing_other_evidence(self):
        self.project({"fifo.sv": self.source})
        args = {"symptom": "count counter increment wrong", "module": "fifo_count"}
        base = protocol.invoke(self.reader, "debug_start", args)
        self.assertNotIn("excerpts", base)
        out = protocol.invoke(self.reader, "debug_start", dict(args, excerpts=True))
        self.assertLessEqual(len(protocol.encode(out).encode()), protocol.MAX_BYTES)
        windows = out.pop("excerpts")
        self.assertEqual(out, base)
        self.assertEqual(windows[0]["file"], "fifo.sv")
        self.assertIn("4              count <= count + 1;", windows[0]["text"])
        with self.assertRaises(ValueError):
            protocol.invoke(self.reader, "debug_start", dict(args, excerpts="yes"))

    def test_partial_global_freshness_does_not_approve_changed_source(self):
        self.project({"pipe.sv": self.source, "check.svh": "probe\n" * 18})
        sites = [{"file": "check.svh", "line": n} for n in (9, 11)]
        report = dict(signals=[dict(file="pipe.sv", line=3)],
                      final_checks={"sites": [{"callers": sites}]}, freshness={"status": "partial"})
        (self.reader.root / "pipe.sv").write_text("moved", encoding="utf8")
        packets = debug_excerpts.collect(self.reader, report)
        debug_excerpts.attach(report, packets, 12)
        self.assertNotIn("excerpts", report)
        debug_excerpts.attach(report, packets, 2300)
        self.assertEqual(report["freshness"]["status"], "partial")
        self.assertEqual([p["file"] for p in report["excerpts"]], ["check.svh"])
        debug_excerpts.attach(other := {"freshness": {"status": "stale"}}, packets, 2300)
        self.assertNotIn("excerpts", other)
