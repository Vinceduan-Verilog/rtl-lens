"""SVA attempt timing differs from a simulator report, a trigger and a post."""
import json
import unittest
from copy import deepcopy

import assertion_edge as edge
import assertion_witness
from test_assertion_timing37 import draft, row


_ANCHOR = "本断言前件在 100 ps 成立，本次断言在 100 ps 报错。"
_TRACE = [row(1, 100, "cycle=6 take=1 ack=1"), row(2, 110, "cycle=7 take=0 ack=0")]


class AttemptEdge(unittest.TestCase):
    def test_static_single_attempt_without_a_capture(self):
        for sentence in (_ANCHOR, "前件成立的当拍断言失败", "SVA fails on the same edge as the antecedent.",
                         "该断言与前件同一采样沿失败", "断言在前件成立的同一拍就会报错",
                         "断言在 0.100 ns 触发、100 ps 评估失败"):
            with self.subTest(sentence=sentence):
                out = edge.review(draft(sentence), [])
                self.assertEqual(out["status"], "contradicted")
                issue, = out["issues"]
                self.assertEqual((issue["line"], issue["candidate_line"]), (4, 2))
                self.assertEqual(issue["offset_cycles"], 1)
                self.assertIn("第 1 个后续采样沿", edge.hint(out))
                self.assertNotIn("evaluation_time", str(out))
                self.assertFalse(edge.review(draft(sentence, "take |-> ack"), []))

    def test_offset_is_fixed_and_includes_explicit_delay(self):
        assertion = "断言前件成立，下一采样沿报错。"
        for body, cycles in (("take |-> ack", 0), ("take |=> ##1 ack", 2),
                             ("take |-> ##3 ack", 3), ("take |=> ##1024 ack", 1025)):
            issue, = edge.review(draft(assertion, body), [])["issues"]
            self.assertEqual(issue["offset_cycles"], cycles)
        for body in ("take |=> ack", "take |-> ##1 ack", "take |=> ##0 ack"):
            self.assertFalse(edge.review(draft(assertion, body), []))
        for body in ("take |=> ##1025 ack", "take |=> ##[1:3] ack", "take |=> @(posedge b) ack",
                     "take |=> ack ##4 done", "take |=> (a |-> b)", "take |=> $past(ack,2)"):
            self.assertFalse(edge.review(draft(_ANCHOR, body), []))

    def test_verified_or_already_contradicted_by_witness(self):
        for text in ("断言在 100 沿触发、100 ps 评估失败", "断言在 110 ps 失败"):
            d = draft(text)
            replay = assertion_witness.review(d, _TRACE)
            self.assertEqual(replay["checked"], 1)
            self.assertFalse(edge.review(d, _TRACE, witness=replay))

    def test_prior_attempt_can_fail_on_a_new_trigger(self):
        d = draft("断言在 100 ps 失败")
        out = edge.review(d, _TRACE)
        self.assertEqual((out["conflicts"], out["unchecked"]), (0, 1))
        item, = out["items"]
        self.assertEqual(item["kind"], "possible_prior_attempt")
        self.assertEqual(item["conditional_failure_time"], "110")
        self.assertEqual((item["trigger_line"], item["evaluation_line"]), (1, 2))
        prior = [row(1, 90, "cycle=5 take=1 ack=0"), row(2, 100, "cycle=6 take=1 ack=0")]
        self.assertFalse(edge.review(d, prior))

    def test_synthetic_gate_and_cancellation_do_not_date_a_failure(self):
        d = draft("断言在 100 ps 握手时报错。")
        for other in (row(2, 110, "cycle=7 ack=0", sample="post"),
                      row(2, 110, "cycle=7 ack=0", scope="v"),
                      row(2, 110, "cycle=7 ack=0", clk="other"),
                      row(2, 110, "cycle=7 ack=0", edge="negedge"),
                      row(2, 110, "cycle=7 ack=0", truncated=True),
                      row(2, 110, "ack=0"), row(2, 110, "cycle=9 ack=0"),
                      row(2, 110, "cycle=7 ack=0 rst_n=0")):
            report = edge.review(d, [_TRACE[0], other])
            self.assertEqual(report["conflicts"], 0)
            self.assertNotIn("conditional_failure_time", str(report))
        sparse = edge.review(d, [_TRACE[0], row(2, 110, "ack=0")], args={
            "assertion": {"operator": "|=>", "line": 1, "period": 10}})
        self.assertNotIn("conditional_failure_time", str(sparse))

    def test_post_delay_cannot_replace_clock(self):
        rows = [_TRACE[0], row(2, "100.1", "cycle=7 ack=0", sample="post")]
        out = edge.review(draft("断言在 100.1 ps 的 NBA 后态报错。"), rows)
        self.assertEqual(out["items"][0]["kind"], "post_not_sample")
        self.assertNotIn("conditional_failure_time", str(out))

    def test_named_candidates_and_explicit_specs(self):
        block = """~~~sv
property check_a; @(posedge clk) take |-> ack; endproperty
property check_b; @(posedge clk) take |=> ack; endproperty
~~~
"""
        claim = "断言在前件命中的同一沿失败。"
        self.assertFalse(edge.review(block + claim, []))
        self.assertFalse(edge.review(block + "check_a " + claim, []))
        out = edge.review(block + "check_b " + claim, [])
        self.assertEqual(out["issues"][0]["candidate_line"], 3)
        args = {"assertion": {"operator": "|=>", "line": 1,
                              "property_text": "@(posedge clk) take |=> ack"}}
        self.assertFalse(edge.review(draft(claim, "take |-> ack"), [], args=args))
        self.assertEqual(edge.review(claim, [], args=args)["conflicts"], 1)

    def test_quotes_unrelated_failures_and_timing_uncertainty(self):
        for claim in ("> " + _ANCHOR, "~~~txt\n" + _ANCHOR + "\n~~~", "例如：" + _ANCHOR,
                      "断言在前件成立当拍不会失败", "断言前件成立，下一拍评估失败",
                      "断言前件成立，在同拍更新，下一拍报错", "前件在 100 ps 成立，TB 在 100 ps 报错",
                      "前件在 100 ps 成立，另一笔断言在 100 ps 失败", "断言在 100 ps 握手时触发",
                      "下一拍才是断言的报错沿", "前件在 100 ps 成立，计分板在 100 ps 报错",
                      "断言在 100 ps 触发并在下一拍失败", "断言在 100 ps 触发，110 ps 评估失败"):
            self.assertFalse(edge.review(draft(claim), []), claim)

    def test_soft_hints_cannot_mask_a_late_conflict(self):
        d = draft("断言在握手时报错。\n" * 20 + "断言前件成立时立即失败")
        out = edge.review(d, [])
        self.assertEqual(out["conflicts"], 1)
        self.assertEqual(out["issues"][0]["line"], 24)
        self.assertEqual(out["items"][0]["status"], "contradicted")
        self.assertEqual(out["unchecked"], 20)

    def test_multiple_sentences_and_unverified_formulations(self):
        d = draft("断言在 110 ps 失败。断言与前件同拍失败。")
        out = edge.review(d, _TRACE)
        self.assertEqual(out["conflicts"], 1)
        for claim in ("前件成立，断言必须当拍失败吗", "前件在 100ps，100ps 的总线报错只是工具打印",
                      "断言前件在 100 ps 成立，此次断言在 100 ps 失败属于猜测",
                      "断言在前件成立时触发，下一拍检查后件是否失败"):
            self.assertFalse(edge.review(draft(claim), _TRACE), claim)
        for claim in ("断言在 L1→L2 报错", "前件在 100 ps 成立，断言在 100.1 ps 的沿后打印处失败"):
            report = edge.review(draft(claim), _TRACE)
            self.assertEqual(report["conflicts"], 0)
            self.assertEqual(report["unchecked"], 1)
            self.assertNotIn("conditional_failure_time", str(report))

    def test_public_clients_compare_attempts_and_preserve_budget(self):
        from test_submission31 import Submission
        from test_edge_handoffs37 import LocalEdges
        import final_review

        probes = [r["text"] for r in _TRACE]
        before = draft("前件成立的下一拍断言失败。")
        after = draft("前件成立的当拍断言失败。")
        checked = Submission().ask("\n".join(probes)+"\n", draft=after, previous_draft=before)
        self.assertIn("assertion_edge", checked["submission"]["conflicts"])
        self.assertEqual(checked["revision"]["introduced"], 1)
        local = LocalEdges().run_audit(after, *probes, previous=before)
        self.assertEqual(local["revision"]["introduced"], 1)
        self.assertIn("第 1 个后续采样沿", final_review.feedback(local))
        # An unanchored arrival may also be a failure from an older attempt.
        soft = LocalEdges().run_audit(draft("断言在 100 ps 失败"), *probes)
        self.assertEqual(soft["conflicts"], 0)
        self.assertIn("L1 与 L2", edge.hint(soft["assertion_edge"]))
        self.assertFalse(final_review.feedback(soft))

    def test_current_edge_claim_and_rejection_are_distinct(self):
        for sentence in ("前件成立，断言本拍报错。", "前件满足，断言本周期即失败。",
                         "前件在上沿成立，断言本拍报错。"):
            out = edge.review(draft(sentence), [])
            self.assertEqual(out["conflicts"], 1)
            self.assertFalse(edge.review(draft(sentence, "take |-> ack"), []))
        for sentence in ("前件和断言在同一拍报错这一说法有误。",
                         "前件成立断言本拍报错的说法不正确。",
                         "前件成立断言本拍报错，这个结论不成立。",
                         "前件上拍成立，断言本拍报错。",
                         "前件在上一个时钟沿成立，断言本拍报错。",
                         "前件在 100ps 成立，110ps 的本拍报错。"):
            self.assertFalse(edge.review(draft(sentence), []).get("conflicts"), sentence)

    def test_limits_and_sanitization(self):
        before = deepcopy(_TRACE)
        report = edge.review(draft("断言前件成立的同一拍失败。\n" * 40), _TRACE)
        self.assertEqual((report["conflicts"], report["omitted"]), (40, 32))
        self.assertEqual(report["omitted_issues"], 32)
        self.assertTrue(report["partial"])
        self.assertEqual(before, _TRACE)
        self.assertLess(len(json.dumps(report)), 3400)
        self.assertEqual(edge.hint({"issues": [dict(line=True, offset_cycles="SENTINEL")]}), "")
        self.assertIn("L4", edge.hint(report))
