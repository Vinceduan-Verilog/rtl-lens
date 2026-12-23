"""Counterexamples to merging unrelated FIFO events and sampled conditions."""

from copy import deepcopy
import unittest

import assertion_candidates
import cdc_identity
import final_review
import review_digest
import review_focus
from test_cdc_identity40 import samples, write, read, EMPTY
from test_time39 import decide
import test_budget38


class CandidatePaths(unittest.TestCase):
    def test_two_supported_reads_do_not_borrow_one_anothers_waits(self):
        rows = samples(write(1), read(2, gates=EMPTY),
                       "ns=2.5 DATA scope=elsewhere clock=dst sample=pre flag=1",
                       read(3, gates=EMPTY), read(5), write(6, 3), read(7, 3))
        shown = cdc_identity.review(rows, "L5 L7")
        self.assertEqual(shown["status"], "ambiguous")
        self.assertNotIn("state", shown)
        self.assertNotIn("write", shown)
        self.assertEqual(shown["routes"], [
            dict(write=1, read=5, blocked=dict(first=2, last=4, samples=2)),
            dict(write=6, read=7),
        ])
        self.assertEqual(cdc_identity.review(rows, "L5")["consume"], 5)
        self.assertNotIn("routes", cdc_identity.review(rows, "L7"))
        for line in ("L1", "L2", "L4", "L5"):
            self.assertIn(line, cdc_identity.hint(shown))
        self.assertNotIn("L3", cdc_identity.hint(shown))
        self.assertTrue(review_focus.guidance({"cdc_identity": shown}))
        self.assertFalse(review_focus.guidance({"cdc_identity": shown}, soft=False))
        # A row without a sampling context is a barrier, not a harmless peer.
        rows[2]["text"] = "ns=2.5 MARK scope=elsewhere flag=1"
        self.assertEqual(cdc_identity.review(rows, "L5 L7")["consume"], 7)

    def test_conflict_and_budget_never_certify_a_match(self):
        rows = samples(write(1), read(2, 7), write(3), read(4))
        report = cdc_identity.review(rows)
        self.assertEqual(report["routes"][0], dict(read=2, unresolved=True))
        self.assertNotIn("write", report)
        self.assertNotIn("读握手", cdc_identity.hint(report))
        repeated = samples(*(s for i in range(8) for s in (write(i * 2), read(i * 2 + 1))))
        report = cdc_identity.review(repeated)
        self.assertEqual((len(report["routes"]), report["omitted_routes"]), (4, 4))
        attacked = dict(status="ambiguous", routes=[
            {"write": 3, "read": 6, "blocked": {"first": 4, "last": "FAKE"}},
            {"write": True, "read": 3, "blocked": {"first": 2, "last": 2}},
            None,
        ])
        self.assertNotIn("FAKE", cdc_identity.hint(attacked))
        self.assertNotIn("读握手", cdc_identity.hint(attacked))

    def test_fence_cannot_create_a_cross_reset_route(self):
        rows = samples(write(1), read(2, gates=EMPTY), "ns=3 RESET",
                       read(4), write(5), read(6), write(7), read(8))
        answer = cdc_identity.review(rows)
        self.assertEqual([r["write"] for r in answer["routes"]], [5, 7])
        self.assertNotIn("blocked", answer["routes"][0])


class LiveGate(unittest.TestCase):
    body = """~~~sv
property update;
  @(posedge clk) disable iff (!reset_n)
  (fire && !selected[tag]) |=> value == $past(value) + ((fire && selected[tag]) ? 1 : 0);
endproperty
a: assert property (update);
~~~"""

    def test_current_guard_only_warns_about_an_opposite_live_choice(self):
        for prop in (self.body,
                     self.body.replace("selected[tag]", "eligible"),
                     self.body.replace("+", "-"),
                     self.body.replace("$past(value) + ((fire && selected[tag]) ? 1 : 0)",
                                       "((fire && selected[tag]) ? 1 : 0) + $past(value)")):
            section = assertion_candidates.review(prop)
            self.assertEqual(section["conflicts"], 0)
            first = review_digest.candidate_risks(section)[0]
            self.assertIs(first["live_delta_gate"], True)
            report = dict(candidates=section)
            hints = "".join(final_review._assertion_hints(report, soft=True))
            self.assertIn("相邻两沿", hints)
            self.assertNotIn("selected", hints)
            self.assertNotIn("相邻两沿", "".join(final_review._assertion_hints(report)))

    def test_temporal_negative_controls(self):
        for prop in (
            self.body.replace("|=>", "|->"),
            self.body.replace("fire && selected[tag]", "$past(fire && selected[tag])"),
            self.body.replace("fire && selected[tag]", "fire && selected[other]"),
            self.body.replace("!selected", "selected"),
            self.body.replace("!selected[tag]", "(!selected[tag] || flush)"),
            self.body.replace("value == ", "another == "),
            self.body.replace("1 : 0", "1 : 1"),
            "反例\n" + self.body,
        ):
            results = assertion_candidates.review(prop)
            self.assertTrue(results.get("items"), prop)
            for item in results["items"]:
                self.assertNotIn("live_delta_gate", item, prop)

    def test_stop_and_brief_share_advice_but_not_a_new_contradiction(self):
        report = test_budget38.audit(self.body)
        self.assertEqual(0, report["conflicts"])
        self.assertIn("相邻两沿", decide(report, 0, retry=False)["systemMessage"])
        out = {"candidates": report["candidates"]}
        final_review.summarize({}, out)
        self.assertIn("相邻两沿", str(out["submission"]["actions"]))


class ScopeCost(unittest.TestCase):
    def test_only_an_alternate_binding_does_not_spend_a_short_turn(self):
        report = test_budget38.audit("L1")
        report["compilation"] = dict(mode="indexed", status="failed", binding_scope_only=True)
        original = deepcopy(report)
        out = decide(report, 120)
        self.assertNotIn("decision", out)
        self.assertIn("保留首稿", out["systemMessage"])
        self.assertEqual(report, original)
        self.assertEqual(decide(report, 180)["decision"], "block")
        for flag in (None, False, "yes", 1):
            report["compilation"]["binding_scope_only"] = flag
            self.assertEqual(decide(report, 120)["decision"], "block")

    def test_real_discrepancies_and_independent_gaps_remain_actionable(self):
        report = test_budget38.audit("L1")
        report["compilation"] = dict(mode="indexed", status="failed", binding_scope_only=True)
        for key, value in (("conflicts", 1), ("handoffs", {"check_lines": [8]}),
                           ("assertion_preflight", {"risks": 1, "issues": [
                               {"kind": "clock_unverified", "line": 5}]})):
            changed = {**report, key: value}
            self.assertEqual(decide(changed, 120)["decision"], "block")
            self.assertNotIn("decision", decide(changed, 120, retry=False))
