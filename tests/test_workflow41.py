"""Exercise the shipped workflow and compare edits across review paths."""

import json
from pathlib import Path
import re
import unittest

from answer_audit import compare_drafts
from test_assertion_timing37 import draft
from test_revision_guard41 import md, sample
import test_submission31
import test_time39 as budget


class WorkflowTests(unittest.TestCase):
    def test_skill_example_and_negative_control(self):
        path = Path(__file__).resolve().parents[1] / "skills/rtl-lens/references/verification.md"
        example = re.search(r'^\{"answer_review":.*$', path.read_text("utf8"), re.M)
        params = json.loads(example[0])["answer_review"]
        ask = test_submission31.Submission().ask
        result = ask(**params)["verification_plan"]
        self.assertEqual(result["checked"], 6)
        self.assertEqual(result["status"], "matched")
        self.assertEqual([i["first_wstrb"] for i in result["items"]],
                         ["0x1e00", "0x1e", "0x1e00"])
        params["verification_plan"]["wstrb"][1] = "0x1e00"
        result = ask(**params)
        self.assertEqual(result["verification_plan"]["conflicts"], 1)
        self.assertIn("verification_plan", result["submission"]["conflicts"])

    def test_keep_weak_warnings_local_without_dropping_hard_findings(self):
        for length in (1199, 1200):
            report = budget.test_budget38.audit("文" * length)
            report.update(packed_hint="复核位宽", packed_unresolved=[2])
            self.assertEqual("decision" in budget.decide(report, 120), length < 1200)
            self.assertIn("decision", budget.decide(report, 180))
            report.update(mapping_hint="核实端口")
            self.assertIn("decision", budget.decide(report, 120))

    def test_same_observation_reformatted(self):
        for changed in ("L7 ptr=0x9", md("9", header="ptr")):
            report = compare_drafts("L7 ptr=9", changed, [sample()], lambda x: None)
            self.assertEqual((report["introduced"], report["retained"]), (0, 1))
        ask = test_submission31.Submission().ask
        report = ask(previous_draft="L1 fire=1", draft="L1 fire=0")
        self.assertEqual(report["revision"]["introduced"], 1)

    def test_moving_a_candidate_is_not_a_new_timing_mistake(self):
        text = draft("断言前件与断言同拍报错")
        for current, expected in (("\n" + text, (0, 1)),
                                  (text.replace("ack", "done"), (1, 0))):
            report = compare_drafts(text, current, [], lambda x: None)
            self.assertEqual((report["introduced"], report["retained"]), expected)
