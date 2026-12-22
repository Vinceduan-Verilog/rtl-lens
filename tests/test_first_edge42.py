"""Draft period arithmetic and earlier observed failing attempts."""

from copy import deepcopy
from decimal import Decimal
import unittest

import assertion_edge as edge
import assertion_witness
from test_assertion_timing37 import draft, row


_PERIOD = "clk 周期 0.014 ns。"
_PAIR = "前件末沿 E = L2（103 ps），后件在下一 clk 采样沿 243 ps 检查。"
_TRACE = [
    row(1, 100, "cycle=7 take=1 ack=1"),
    row(2, 110, "cycle=8 take=0 ack=0"),
    row(3, 120, "cycle=9 take=1 ack=1"),
    row(4, 130, "cycle=10 take=0 ack=0"),
]
_ARGS = {"assertion": {"operator": "|=>", "line": 3,
                       "property_text": "@(posedge clk) take |=> ack"}}


class PeriodArithmetic(unittest.TestCase):
    def test_later_symptom_is_not_an_assertion_evaluation(self):
        prefix = "clk 周期 10 ns。前件末沿 E=100 ns，"
        for tail in ("原测试台在 170 ns 报错。", "软件在 170 ns 读回失败。",
                     "软件在 100 ns 读回失败。", "终端在 170 ns 报错。",
                     "后件未记录，终端在 170 ns 报错。"):
            self.assertFalse(edge.review(draft(prefix + tail), []), tail)
        for tail in ("后件在 170 ns 检查。", "本次断言在 170 ns 失败。"):
            issue, = edge.review(draft(prefix + tail), [])["issues"]
            self.assertEqual((issue["kind"], issue["expected_time"]), ("period_arithmetic", "110"))

    def test_draft_clock_units_and_hint(self):
        out = edge.review(draft("bclk 周期 99 ns。\n" + _PERIOD + _PAIR), [])
        issue, = out["issues"]
        self.assertEqual(issue["kind"], "period_arithmetic")
        self.assertEqual(issue["basis"], "draft_arithmetic")
        self.assertEqual((issue["line"], issue["candidate_line"]), (5, 2))
        self.assertEqual((issue["expected_time"], issue["claimed"]), ("117", "243"))
        self.assertEqual(issue["formula"], "103 + 1 * 14 = 117")
        self.assertIn("103 + 1 * 14 = 117 ps", edge.hint(out))
        self.assertNotIn("evaluation_time", issue)
        self.assertNotIn("conditional_failure_time", issue)
        issue["formula"] = "SENTINEL"
        self.assertNotIn("SENTINEL", edge.hint(out))
        fixed = edge.review(draft(_PERIOD + _PAIR.replace("243 ps", "0.117 ns")), [])
        self.assertEqual((fixed["checked"], fixed["conflicts"]), (1, 0))
        self.assertEqual(edge.hint(fixed), "")

    def test_no_claim_does_not_count_as_checked(self):
        for body, cycles in (("take |-> ack", 0), ("take |=> ack", 1),
                             ("take |=> ##2 ack", 3), ("take |-> ##3 ack", 3)):
            out = edge.review(draft(_PERIOD + "前件在 100 ps 成立。", body), [])
            item, = out["items"]
            self.assertEqual(item["offset_cycles"], cycles)
            self.assertEqual(Decimal(item["expected_time"]), 100 + cycles*14)
            self.assertNotIn("claimed", item)
            self.assertNotIn("first_sampled", out)
            self.assertEqual((out["checked"], out["conflicts"]), (0, 0))

    def test_in_sentence_period_and_log_units(self):
        bare = "前件末沿 E=120（L3），后件检查沿=130（L4 pre 采样），周期 10 ps。"
        self.assertFalse(edge.review(draft(bare), []))
        out = edge.review(draft(bare), [], "ps")
        self.assertEqual(out["checked"], 1)
        self.assertEqual(out["items"][0]["expected_time"], "130")
        exact = "clk周期 1 fs。前件在 100000000000000000.001 ps 成立，后件在 100000000000000000.003 ps 检查"
        out = edge.review(draft(exact), [])
        self.assertEqual(out["issues"][0]["expected_time"], "100000000000000000.002")

    def test_do_not_borrow_untrusted_or_unrelated_clock(self):
        for text in (_PAIR, "周期 10 ps。" + _PAIR, "bclk 周期 10 ps。" + _PAIR,
                     "假设" + _PERIOD + _PAIR, "clk周期 10 ps 或 12 ps。" + _PAIR,
                     "clk周期 12 ps ~ 24 ps。" + _PAIR,
                     _PERIOD + _PAIR.replace("下一 clk", "下一 bclk_i"),
                     "clk 周期 11 ps。" + _PERIOD + _PAIR, _PERIOD + "假如" + _PAIR,
                     _PERIOD + _PAIR.replace("下一 clk", "下一 bclk"),
                     _PERIOD + _PAIR.replace("后件", "后件 NBA 后态"),
                     _PERIOD + "前件为 data=123，后件在 130 ps 采样。",
                     _PERIOD + "前件在 120 ps 成立，后件在 130 ps 或 140 ps 检查。",
                     _PERIOD + "“" + _PAIR.rstrip("。") + "”"):
            self.assertFalse(edge.review(draft(text), []), text)
        self.assertFalse(edge.review(draft(_PERIOD + _PAIR), [], "mixed"))
        self.assertFalse(edge.review(draft(_PERIOD + _PAIR, "take |=> @(posedge bclk) ack"), []))

    def test_public_clients(self):
        import final_review
        from test_submission31 import Submission
        from test_edge_handoffs37 import LocalEdges

        probes = [r["text"] for r in _TRACE]
        before = draft(_PERIOD + _PAIR.replace("243", "117"))
        after = draft(_PERIOD + _PAIR)
        checked = Submission().ask("\n".join(probes) + "\n", draft=after, previous_draft=before)
        self.assertIn("assertion_edge", checked["submission"]["conflicts"])
        self.assertEqual(checked["revision"]["introduced"], 1)
        local = LocalEdges().run_audit(after, *probes, previous=before)
        self.assertEqual(local["revision"]["introduced"], 1)
        self.assertIn("103 + 1 * 14 = 117 ps", final_review.feedback(local))
        result = Submission().ask("\n".join(probes) + "\n", draft=draft("断言首次在 130 ps 失败。"),
                                  **_ARGS)
        self.assertEqual(result["assertion_edge"]["first_sampled"]["evaluation_line"], 2)
        self.assertIn("assertion_edge", result["submission"]["conflicts"])


class FirstSampled(unittest.TestCase):
    def test_observed_edge_wins_over_a_stated_period(self):
        claim = "前件在 100 ps 成立，后件在 120 ps 检查。"
        for prefix in ("", "clk 周期 20 ps。"):
            out = edge.review(draft(prefix + claim), _TRACE)
            issue, = out["issues"]
            self.assertEqual(issue["kind"], "sampled_evaluation")
            self.assertEqual(issue["basis"], "sampled_pre_edges")
            self.assertEqual(issue["expected_time"], "110")
            self.assertIn("110 ps", edge.hint(out))
            self.assertIn("L1 与 L2", edge.hint(out))
        # A silent or successful consequent still has an evaluation time.
        for bit in ("x", "1"):
            rows = [_TRACE[0], row(2, 110, "cycle=8 take=0 ack=" + bit)]
            out = edge.review(draft(claim), rows)
            self.assertEqual(out["issues"][0]["expected_time"], "110")
            self.assertNotIn("conditional_failure_time", str(out))
        self.assertFalse(edge.review(draft(claim), [_TRACE[0], _TRACE[3]]))
        self.assertFalse(edge.review(draft(claim), _TRACE, context=[_TRACE[0], _TRACE[3]]))
        for qualifier in ("若", "跨域", "未命中", "复位期间", "后态", "NBA 后", "bclk_i "):
            self.assertNotIn("issues", edge.review(draft(qualifier + claim), _TRACE))
        for assertion in ("前件在 100 ps 成立，后件为 0。", "前件为 1，后件为 0。"):
            self.assertFalse(edge.review(draft(assertion), _TRACE))

    def test_local_first_failure_is_not_a_global_claim(self):
        for phrase in ("仅针对 L3，", "目标事务的", "本次尝试的", "这笔传输的"):
            text = draft(phrase + "断言首次在 130 ps 失败。")
            for args in (_ARGS, {}):
                out = edge.review(text, _TRACE, "ps", args)
                self.assertEqual(out["conflicts"], 0)
                self.assertEqual(out["first_sampled"]["evaluation_line"], 2)
                self.assertEqual(assertion_witness.review(text, _TRACE, "ps", args)["conflicts"], 0)

    def test_replay_before_selected_line_without_manufacturing_a_report(self):
        original = deepcopy(_TRACE)
        given = deepcopy(_ARGS)
        out = edge.review(draft("核对这条断言。"), _TRACE, "ps", _ARGS)
        sample = out["first_sampled"]
        self.assertEqual((sample["trigger_line"], sample["evaluation_line"]), (1, 2))
        self.assertEqual(sample["conditional_failure_time"], "110")
        self.assertEqual(sample["status"], "conditional")
        self.assertEqual(out["conflicts"], 0)
        self.assertEqual(_TRACE, original)
        self.assertEqual(_ARGS, given)
        # A selected later attempt genuinely fails, but cannot be the first.
        text = draft("断言首次在 130 ps 失败。")
        proof = assertion_witness.review(text, _TRACE, "ps", _ARGS)
        self.assertEqual(proof["items"][0]["status"], "conditional")
        out = edge.review(text, _TRACE, "ps", _ARGS, witness=proof)
        self.assertEqual(out["issues"][0]["kind"], "earlier_sampled_failure")
        self.assertIn("L1 与 L2", edge.hint(out))
        self.assertEqual(edge.review(draft("断言在 130 ps 失败。"), _TRACE, "ps", _ARGS)["conflicts"], 0)
        # Unanchored witness already reported this, don't count it twice.
        self.assertEqual(assertion_witness.review(text, _TRACE)["conflicts"], 1)
        self.assertEqual(edge.review(text, _TRACE)["conflicts"], 0)

    def test_current_reset_epoch_only(self):
        rows = [_TRACE[0], _TRACE[1], row(3, 115, "cycle=9 rst_n=0 take=1 ack=0"),
                row(4, 120, "cycle=10 rst_n=1 take=1 ack=1"),
                row(5, 130, "cycle=11 rst_n=1 take=0 ack=0")]
        out = edge.review(draft("断言首报在 130 ps。"), rows)
        self.assertEqual(out["first_sampled"]["trigger_line"], 4)
        self.assertEqual(out["conflicts"], 0)
        gate = draft("断言首报在 110 ps。", disable="disable iff (!run)")
        rows = [row(1, 100, "cycle=7 run=1 take=1 ack=1"),
                row(2, 102, "run=0", sample="post"),
                row(3, 110, "cycle=8 run=1 take=0 ack=0")]
        self.assertNotIn("first_sampled", edge.review(gate, rows))

    def test_sparse_mixed_or_ambiguous_samples(self):
        text = draft("断言首报在 110 ps。")
        for extra in (row(2, 110, "cycle=9 ack=0"), row(2, 110, "ack=0"),
                      row(2, 110, "cycle=8 ack=x"), row(2, 110, "cycle=8 ack=1"),
                      row(2, 110, "cycle=8 ack=0", sample="post"),
                      row(2, 110, "cycle=8 ack=0", scope="sibling"),
                      row(2, 110, "cycle=8 ack=0", clk="clk2"),
                      row(2, 110, "cycle=8 ack=0", edge="negedge"),
                      row(2, 110, "cycle=8 ack=0", clipped=True),
                      row(2, 110, "cycle=8 ack=0", weak_time_field=True),
                      row(3, 110, "cycle=8 ack=0")):
            out = edge.review(text, [_TRACE[0], extra])
            self.assertNotIn("first_sampled", out, extra)
        for rows in (_TRACE[:2] + [row(3, 120, "cycle=8 ack=0")],
                     _TRACE[:2] + [row(3, 120, "cycle=7 take=1 ack=0", scope="sib")]):
            self.assertNotIn("first_sampled", edge.review(text, rows))
        self.assertNotIn("first_sampled", edge.review(text, _TRACE, "ns"))
        self.assertNotIn("first_sampled", edge.review(text + "\n" + draft("另一条"), _TRACE))
