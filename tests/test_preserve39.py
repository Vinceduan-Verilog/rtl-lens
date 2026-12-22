"""Protect comparison evidence and report revision regressions without another retry."""

import unittest

import answer_audit
import final_review
import test_budget38
import test_submission31


_SITE = "最终检查器见 \x60tb/INERT_SENTINEL.svh:17\x60，比对 got !== expected。"
_GOOD = "L1 amount=8"


def audit(first, revised):
    return test_budget38.audit(revised, previous=first)


class Preserve(unittest.TestCase):
    def test_first_stop_only_protects_on_an_existing_rewrite(self):
        clean = test_budget38.audit(_SITE)
        self.assertEqual(clean["checker_anchors"]["lines"], [1])
        self.assertNotIn("decision", answer_audit._hook(clean, True, True))
        first = test_budget38.audit(_GOOD + "\n" + _SITE + "\n1 ns = 4 ps")
        decision = answer_audit._hook(first, True, True)
        self.assertEqual(decision["decision"], "block")
        for note in ("答卷 L2", "检查器", "比较", "日志 L1"):
            self.assertIn(note, decision["reason"])
        for secret in ("INERT_SENTINEL", "expected", "got"):
            self.assertNotIn(secret, str(decision))

    def test_same_filename_is_not_same_site(self):
        for text in (_SITE.replace("tb/", "other/"), _SITE.replace("tb/", ""),
                     _SITE.replace(":17", ":170"), _SITE.replace(":17", ":27"),
                     _SITE.replace("!==", "==="), _SITE.replace("got", "other"),
                     _SITE.replace("，比对 got !== expected", ""), "不确定"):
            with self.subTest(text=text):
                report = audit(_SITE, text)
                delta = report["revision"]
                self.assertEqual(delta["introduced"], 0)
                self.assertEqual(delta["status"], "inspect")
                self.assertEqual(delta["recommendation"], "compare_evidence")
                self.assertEqual(delta["missing_checker_count"], 1)
                self.assertEqual(delta["missing_checkers"][0]["source_line"], 17)
                last = answer_audit._hook(report, False, True)
                self.assertNotIn("decision", last)
                self.assertIn("首稿 L1", last["systemMessage"])
                self.assertNotIn("INERT_SENTINEL", str(last))

    def test_harmless_format_changes_and_duplicate_mentions(self):
        for text in (_SITE.replace("tb/", "./tb/").replace(" !== ", "!=="),
                     _SITE.replace("tb/", "tb\\").replace(":17", "#L17"),
                     _SITE.replace(":17", " 第 17 行"),
                     _SITE.replace(":17", ":16–17"), _SITE + "\n" + _SITE):
            self.assertEqual(audit(_SITE, text)["revision"]["status"], "compared")
        extra = audit(_SITE, _SITE + "\n" + _SITE.replace("!==", "==="))
        self.assertEqual(extra["revision"]["missing_checkers"][0]["reason"], "operator")

    def test_changed_enable_and_indexed_coordinates(self):
        original = "检查器 tb/results.svh:7 if (enabled && found != target) $fatal"
        swapped = original.replace("enabled", "!enabled")
        self.assertEqual(audit(original, swapped)["revision"]["status"], "inspect")
        compressed = original.replace("if (enabled && found != ", "if(enabled&&found!=")
        self.assertEqual(audit(original, compressed)["revision"]["status"], "compared")
        self.assertEqual(audit(original, original.replace("7 if", "7if"))["revision"]["status"],
                         "inspect")
        report = test_budget38.audit(original + "\n1 ns = 2 ps")
        report["final_checks"] = test_budget38.site()
        report["final_checks"]["draft_reference"] = "exact"
        report["final_checks"]["sites"] = [
            dict(file="tb/results.svh", line=8, condition_line=7, text="SENTINEL")]
        hint = final_review.feedback(report)
        self.assertIn("results.svh:8", hint)
        self.assertIn("条件行 7", hint)
        self.assertNotIn("SENTINEL", hint)
        report["final_checks"]["priority"] = "tentative"
        self.assertNotIn("results.svh:8", final_review.feedback(report))

    def test_grouped_guards_and_indexed_comparisons_survive_rewording_only(self):
        prefix = "检查器见 foo.sv:1 "
        for left, right in (
            ("if (en && (a !== b))", "if (!en && (a !== b))"),
            ("assert (ok || (ready && (got == expected)))",
             "assert (ok || (!ready && (got == expected)))"),
            ("got[0] != expected[0]", "got[0] == expected[0]"),
            ("got[slot] != expected[id]", "got[slot] != expected[next_id]"),
            ("got[7:0] != expected[0]", "got[15:8] != expected[0]"),
        ):
            with self.subTest(left=left):
                out = audit(prefix + left, prefix + right)
                self.assertEqual(out["revision"]["status"], "inspect")
                self.assertEqual(out["revision"]["missing_checker_count"], 1)
                self.assertEqual(out["revision"]["introduced"], 0)
                last = answer_audit._hook(out, False, True)
                self.assertNotIn("decision", last)
                self.assertIn("检查器", last["systemMessage"])
                self.assertNotIn("expected", last["systemMessage"])
                # A separate assertion fingerprint can change with whitespace.
                compact = audit(prefix + left, prefix + left.replace(" ", ""))["revision"]
                self.assertNotIn("missing_checker_count", compact)
                if not left.startswith("assert"):
                    self.assertEqual(compact["status"], "compared")
        self.assertEqual(audit(prefix + "a [ 7 : 0 ] == data [ i ]",
                               prefix + "a[7:0]==data[i]")["revision"]["status"], "compared")

    def test_only_compare_relevant_locations(self):
        for text in ("RTL 见 data.sv:7。", "控制逻辑在 page.sv:5",
                     "示例 " + _SITE, "不是 " + _SITE,
                     "> " + _SITE, "~~~sv\n" + _SITE + "\n~~~",
                     "检查器 ../test.sv:14", "检查器 score.sv:0"):
            self.assertNotIn("checker_anchors", test_budget38.audit(text), text)
        before = "检查器见 test.svh:26 组装参考值及 \x60:32\x60 的比较。"
        result = audit(before, "检查器见 test.svh:26 组装参考值。")["revision"]
        self.assertEqual([p["source_line"] for p in result["missing_checkers"]], [32])
        for annotation in ("[7:0]", "12:35", "题号:25", "值为:23"):
            self.assertEqual(audit(_SITE + annotation, _SITE)["revision"]["status"], "compared")

    def test_loss_and_new_conflict_are_independent(self):
        first = _GOOD + "\n" + _SITE
        report = audit(first, "L1 amount=0x9")
        self.assertEqual(report["revision"]["recommendation"], "hold_revision")
        self.assertEqual(report["revision"]["missing_checker_count"], 1)
        alert = answer_audit._hook(report, False, True)
        self.assertNotIn("decision", alert)
        for tip in ("新增", "日志 L1", "首稿 L2"):
            self.assertIn(tip, alert["systemMessage"])

    def test_appended_value_despite_retaining_original(self):
        before = "日志 L1：amount=0x8"
        out = audit(before, _GOOD + "\n" + _GOOD.replace("8", "9"))
        delta = out["revision"]
        self.assertEqual(delta["changed_claims"], [dict(line=2, log_line=1, field="amount")])
        self.assertNotEqual(delta["status"], "compared")
        alert = answer_audit._hook(out, False, True)
        self.assertIn("修订稿 L2", alert["systemMessage"])
        self.assertNotIn("decision", alert)
        for extra in ("L1 amount=0x8", "L2 amount=9", "L1 cost=9", "L1 amount=9 - 1",
                      "L1 amount=9（预测）", "假设 L1 amount=9", "L1 amount=9'b1"):
            revised = audit(_GOOD, _GOOD + "\n" + extra)
            self.assertNotIn("changed_claims", revised["revision"], extra)
        self.assertNotIn("changed_claims", audit("L1 amount=7", _GOOD)["revision"])

    def test_clipped_checker_sets_are_unknown(self):
        draft = "\n".join("检查器见 record.sv:%d" % n for n in range(1, 63))
        for first, last in ((draft, _SITE), (_SITE, draft)):
            delta = audit(first, last)["revision"]
            self.assertTrue(delta["checker_limited"])
            self.assertNotIn("missing_checker_count", delta)
            self.assertEqual(delta["recommendation"], "inconclusive")

    def test_actual_mcp_path_and_numeric_replacement(self):
        ask = test_submission31.Submission().ask
        for suffix in ("", "\n1 ns = 4 ps"):
            result = ask(previous_draft=_SITE, draft="另一个检查器在 tb/test.svh:17" + suffix)
            self.assertEqual(result["revision"]["missing_checker_count"], 1)
            self.assertIn("comparison site", " ".join(result["submission"]["actions"]))
            self.assertEqual(result["status"], "contradicted" if suffix else "review_required")

    def test_trusted_local_hints_still_bound_and_do_not_loop(self):
        result = dict(mapping_hint="端口" + "甲" * 150, packed_hint="位宽" + "乙" * 150)
        for retry in (True, False):
            outcome = final_review.stop_decision(result, retry, True, remaining=0)
            self.assertEqual("decision" in outcome, retry)
            text = outcome["reason" if retry else "systemMessage"]
            self.assertIn("端口", text)
            self.assertIn("位宽", text)
            self.assertNotIn("甲", text)
            self.assertNotIn("乙", text)
