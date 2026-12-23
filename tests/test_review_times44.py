"""Physical sample times survive edits without transferring pre values to post."""
import unittest

import answer_audit
import register_review
import review_focus
import table_review
import test_preserve_sample_times as stamps


ROWS = [dict(line=n, time=text.split()[0].split("=")[1], text=text)
        for n, text in enumerate(stamps._ROWS, 1)]
ORIGINAL = stamps._DRAFT


class SampleTimeEdits(unittest.TestCase):
    def delta(self, after, before=ORIGINAL):
        return answer_audit.compare_drafts(before, after, ROWS, register_review.for_drafts(samples=ROWS),
                                           "ps", ROWS)

    def test_correct_original_cannot_hide_an_added_single_row_error(self):
        for suffix in ("/域", "/时钟域", ""):
            before = ORIGINAL.replace("/域", suffix)
            for cell in ("282", "282 ps pre", "282 沿前", "282 ps (pre)"):
                delta = self.delta(before + "\n| L3 | " + cell + " | ready=1 |", before)
                self.assertEqual(delta["recommendation"], "hold_revision", (suffix, cell))
                issue, = delta["new_issues"]
                self.assertEqual((issue["kind"], issue["log_lines"]), ("time", [3]))

    def test_phase_spelling_and_mixed_order_preserve_pre(self):
        for cell in ("260 ps pre", "260 沿前", "260 ps (pre)", "260 ps pre/post"):
            revised = ORIGINAL.replace("260", cell)
            self.assertNotIn("missing_pre_times", self.delta(revised), cell)
            self.assertFalse(table_review.check(revised, ROWS)["issues"])
        for words in ("pre fire=1, post count=3", "post count=3, pre fire=1", "沿后/沿前"):
            self.assertFalse(review_focus.lost_times(ORIGINAL, ORIGINAL.replace("fire=1", words), ROWS))
        for cell in ("260 post", "260 ps (post)", "260/261", "260 沿后", "260 ns pre"):
            self.assertEqual(review_focus.lost_times(ORIGINAL, ORIGINAL.replace("260", cell), ROWS), [1])

    def test_post_can_be_valid_without_proving_pre(self):
        for cell in ("261", "261 ps post", "261 沿后", "261 ps (post)"):
            revised = ORIGINAL.replace("260", cell).replace("fire=1", "post count=3")
            self.assertFalse(table_review.check(revised, ROWS)["issues"], cell)
            self.assertEqual(review_focus.lost_times(ORIGINAL, revised, ROWS), [1])
            for ref in ("L2", "L1"):
                report = table_review.check(revised.replace("L1/L2", ref), ROWS)
                self.assertFalse(report["issues"], (ref, cell))
        wrong = ORIGINAL.replace("260", "261 ps pre")
        self.assertEqual(table_review.check(wrong, ROWS)["issues"][0]["log_lines"], [1])

    def test_shared_time_cannot_select_the_wrong_count(self):
        rows = [dict(ROWS[0], text=ROWS[0]["text"] + " count=2"), ROWS[1]]
        for label, time in (("时刻(ps)/域", "260"), ("时刻(ps)", "260 pre/post")):
            draft = f"|日志行|{label}|count|\n|---|---|---|\n|L1/L2|{time}|3|"
            report = table_review.check(draft, rows)
            self.assertFalse(report["issues"])
            self.assertEqual((report["matched"], report["unchecked"]), (1, 1))
