"""Check edited evidence independently of line IDs, field matches and prose."""

import unittest

import answer_audit
import final_review
import review_digest
import review_focus
import test_edge_handoffs37 as edges
import test_preserve_sample_times as stamps
import test_submission31


class PreserveEvidence(unittest.TestCase):
    def test_defaulted_flag_is_still_discoverable_in_brief(self):
        site = dict(file="check.svh", line=7, task_line=3, callers=[
            dict(file="run.sv", line=10, text="never copy", arguments={"verify": "1"},
                 defaulted=["verify"])])
        out = review_digest.shorten(dict(final_checks=dict(sites=[site])))
        brief = out["final_checks"]["sites"][0]
        self.assertEqual(brief["task_line"], 3)
        self.assertEqual(brief["callers"], [dict(file="run.sv", line=10, defaulted=["verify"])])
        self.assertIn("arguments", site["callers"][0])

    def compare(self, before, after, rows=stamps._ROWS):
        return edges.LocalEdges().run_audit(after, *rows, previous=before)

    def test_same_citations_changed_phase_or_deleted_timestamp(self):
        original = stamps._DRAFT
        for change in ("261", "280", "待核"):
            updated = original.replace("260", change)
            out = self.compare(original, updated)
            delta = out["revision"]
            self.assertEqual(delta["missing_pre_times"], [1])
            self.assertNotIn(1, delta["lost_references"])
            self.assertNotEqual(delta["recommendation"], "manual_review")
            decision = answer_audit._hook(out, False, True)
            self.assertNotIn("decision", decision)
            self.assertIn("L1 的沿前时刻", decision["systemMessage"])
            self.assertNotIn("ready", decision["systemMessage"])

    def test_split_pair_and_unit_changes_preserve_the_timing(self):
        original = stamps._DRAFT
        for after in (original, original.replace("L1/L2", "L1"),
                      original.replace("时刻(ps)/域", "时刻(ns)").replace("260", "0.26")
                      .replace("280", "0.280")):
            self.assertNotIn("missing_pre_times", self.compare(original, after)["revision"])
        for text in ("~~~\n" + original + "\n~~~", "## 修复后预测\n" + original,
                     original.replace("260", "261").replace("280", "299")):
            self.assertNotIn("missing_pre_times", self.compare(text, "无时刻")["revision"])

    def test_survives_brief_mcp_format(self):
        changed = stamps._DRAFT.replace("280", "未知")
        result = test_submission31.Submission().ask(
            raw="\n".join(stamps._ROWS) + "\n", draft=changed, previous_draft=stamps._DRAFT,
            brief=True)
        self.assertEqual(result["revision"]["missing_pre_times"], [3])
        self.assertIn("missing_pre_times", str(result["submission"]))
        self.assertEqual(result["revision"]["recommendation"], "compare_evidence")

    def test_combined_citation_retains_only_a_matching_event(self):
        joined = ("| 日志行@时刻(ps) | 事件 |\n|---|---|\n"
                  "| L1@260 BUS | fire=1 |\n| L3@280 NEXT | ready=1 |")
        before = stamps._DRAFT
        self.assertNotIn("missing_pre_times", self.compare(before, joined)["revision"])
        wrong = joined.replace("NEXT", "BUS")
        self.assertEqual(self.compare(before, wrong)["revision"]["missing_pre_times"], [3])

    def test_different_passing_test_is_not_confirmation(self):
        original = "验证方案 address=8 length_bytes=4 beat_bytes=8 awaddr=[8] guard_bytes=[7,12]"
        for amended, why in (("方案待定", "not_compared"),
                             (original.replace("length_bytes=4", "length_bytes=2"), "setup"),
                             (original.replace(" awaddr=[8]", ""), "coverage"),
                             (original.replace("[7,12]", "[13,12]"), "guards")):
            result = self.compare(original, amended)
            self.assertEqual(result["revision"]["changed_test"], why)
            self.assertEqual(result["revision"]["recommendation"], "compare_evidence")
            self.assertEqual(result["conflicts"], 0)
            self.assertIn("保护字节", answer_audit._hook(result, False, True)["systemMessage"])
        for unchanged in (original + " gap_bytes=0 frames=1",
                          original + " gap_bytes=-256",
                          original.replace("[7,12]", "[0xc,7,13]").replace("address=8", "address=0x8")):
            self.assertNotIn("changed_test", self.compare(original, unchanged)["revision"])
        invalid = original.replace("[7,12]", "[9]")
        self.assertNotIn("changed_test", self.compare(invalid, original)["revision"])

    def test_stalled_changes_and_turns_need_a_later_failure(self):
        item = dict(kind="blocked_change", line=2, turns=dict(same_choice=[2, 3], missing=[3]))
        result = {"early_state": {"items": [item]}}
        self.assertFalse(review_focus.earlier_gap(result))
        item["later_line"] = 10
        self.assertFalse(review_focus.earlier_gap(result))
        item["turns"]["changed_choice"] = [3, 4]
        self.assertTrue(review_focus.earlier_gap(result))
        item["turns"]["missing"] = []
        self.assertFalse(review_focus.earlier_gap(result))

    def test_consumption_hints_use_only_checkable_coordinates(self):
        row = "ps={} BUS scope=private clock=c sample=pre awvalid=1 awready={}"
        rows = [row.format(10, 0), row.format(20, 1)]
        out = edges.LocalEdges().run_audit("L1 AW 已握手。", *rows)
        hint = "".join(final_review._edge_hints(out))
        for expected in ("L1", "门控", "总线握手", "L2", "候选"):
            self.assertIn(expected, hint)
        self.assertNotIn("private", hint)
        self.assertIn("门控", answer_audit._hook(out, True, True, remaining=2)["reason"])
        for key, value in (("kind", "private"), ("action", "private"), ("line", True),
                           ("candidate_line", "private")):
            issue = dict(out["handoffs"]["corrections"][0], **{key: value})
            bad = {"handoffs": {"corrections": [issue]}}
            self.assertNotIn("private", "".join(final_review._edge_hints(bad)))
