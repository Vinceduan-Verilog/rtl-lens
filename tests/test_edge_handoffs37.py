"""Audit the local transfer, the two bus channels and an assertion as separate facts."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import answer_audit
import evidence
import test_submission31

_IN = "ps=12 CORE scope=core clock=clk edge=posedge sample=pre active=1 valid=1 ready=1 addr=0x8 fence=1"
_AW = "ps=14 BUS scope=bus clock=clk edge=posedge sample=pre awvalid=1 awready=1 wvalid=1 wready=0"
_W = "ps=18 BUS scope=bus clock=clk edge=posedge sample=pre wvalid=1 wready=1"
_CLAIM = "L1 片段，L2 总线。\n~~~sv\nassert property (@(posedge clk) fire |-> ok);\n~~~\n断言在 14.0 ps 失败。"


class LocalEdges(unittest.TestCase):
    def run_audit(self, text, *probes, previous=None):
        with TemporaryDirectory() as folder:
            p = Path(folder, "trace.log")
            p.write_text("\n".join(probes) + "\n", encoding="utf8")
            return answer_audit.audit(text, evidence.Source(p), previous=previous)

    def test_independent_stalls_and_irrelevant_names(self):
        audit = self.run_audit(_CLAIM, _IN + " write_fire=1", _AW, _W)
        hint = audit["handoffs"]
        self.assertEqual(hint["check_lines"], [1, 2])
        self.assertEqual(hint["internal"][0]["channels"], ["default", "write"])
        self.assertEqual([p["channels"] for p in hint["bus"]], [["aw"], ["w"]])
        self.assertFalse(audit["conflicts"])
        feedback = answer_audit._feedback(audit)
        self.assertIn("内部消费", feedback)
        self.assertNotIn("core", feedback)
        self.assertNotIn("0x8", feedback)

    def test_no_cross_boundary_or_backpressure(self):
        for a, b in [
            (_IN.replace("ready=1", "ready=0"), _AW), (_IN + " advance=x", _AW),
            (_IN.replace("pre", "post"), _AW), (_IN, _AW.replace("pre", "post")),
            (_IN, _AW.replace("clk", "acl")), (_IN, _AW.replace("posedge", "negedge")),
            (_IN + " txn=a", _AW + " txn=b"), (_IN, _AW.replace("awready=1", "awready=0")),
            (_IN, _AW.replace("awready=1", "awready=x")), (_IN, _AW.replace("scope=bus", "scope=core")),
        ]:
            with self.subTest(a=a, b=b):
                self.assertNotIn("handoffs", self.run_audit(_CLAIM, a, b))
        for middle in ["ps=13 RESET scope=core clock=clk sample=pre rst_n=0", _IN, "gap"]:
            self.assertNotIn("handoffs", self.run_audit(_CLAIM, _IN, middle, _AW))

    def test_same_timestamp_does_not_imply_a_misplaced_failure(self):
        audit = self.run_audit(_CLAIM, _IN.replace("12", "14"), _AW)
        self.assertFalse(audit["handoffs"]["check_lines"])

    def test_attached_local_claim_nudges_without_a_time_or_property(self):
        audit = self.run_audit("L2 内部消费成功", _IN, _AW)
        self.assertEqual(audit["handoffs"]["check_lines"], [1, 2])
        self.assertFalse(audit["conflicts"])
        self.assertFalse(self.run_audit("L2 并非内部消费", _IN, _AW)["handoffs"]["check_lines"])

    def test_distinct_references_in_one_sentence(self):
        audit = self.run_audit("L1 内部接纳，L2 总线握手。", _IN, _AW)
        self.assertEqual(audit["handoffs"]["check_lines"], [])

    def test_bus_and_local_times_in_mcp(self):
        audit = test_submission31.Submission().ask(_IN + "\n" + _AW + "\n", draft=_CLAIM)
        self.assertEqual(audit["handoffs"]["check_lines"], [1, 2])
        self.assertEqual(audit["witness"]["items"][0]["status"], "unknown")
        self.assertEqual(audit["submission"]["status"], "review")

    def test_no_trigger_anchor_leaves_room_for_a_prior_attempt(self):
        draft = _CLAIM.replace("fire |-> ok", "take |=> ack").replace("14.0", "12")
        audit = self.run_audit(draft, _IN + " cycle=5 take=1 ack=0",
                               _IN.replace("12", "14") + " cycle=6 take=0 ack=0")
        self.assertEqual(audit["witness"]["items"][0]["status"], "unknown")
        self.assertEqual(audit["witness"]["items"][0]["conditional_failure_time"], "14")
        self.assertFalse(audit["conflicts"])

    def test_changed_failure_claim_in_either_client(self):
        probes = [_IN + " cycle=5 take=1 ack=0", _IN.replace("12", "14") + " cycle=6 take=0 ack=0"]
        valid = _CLAIM.replace("fire |-> ok", "take |=> ack").replace("14.0 ps 失败", "12 沿触发、14 ps 评估失败")
        invalid = valid.replace("14 ps", "12 ps")
        results = [self.run_audit(invalid, *probes, previous=valid),
                   test_submission31.Submission().ask("\n".join(probes)+"\n", draft=invalid, previous_draft=valid)]
        for check in results:
            self.assertEqual(check["witness"]["conflicts"], 1)
            self.assertEqual(check["revision"]["recommendation"], "hold_revision")
        self.assertIn("witness", results[1]["submission"]["conflicts"])
