"""Exercise first and repeated Stop events with and without spare MCP calls."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import answer_audit
import evidence
import final_review
import test_feedback34
import test_precompute37
from call_budget import CallBudget

_DATA = "ns=5 BUS scope=a clock=k sample=pre amount=8"
_RISK = """~~~sv
assert property (@(posedge k) disable iff (!rst_n)
    (accepted && busy && live[id]) |-> members[id]);
~~~"""


def audit(text, *rows, previous=None):
    with TemporaryDirectory() as folder:
        log = Path(folder) / "sample.log"
        log.write_text("\n".join(rows or [_DATA]) + "\n", encoding="utf8")
        return answer_audit.audit(text, evidence.Source(log), previous=previous)


def site(**kwargs):
    candidate = dict(file="tb/records.svh", line=45, condition_line=43,
                     condition="INERT_SENTINEL", text="INERT_SENTINEL")
    candidate.update(kwargs)
    return dict(sites=[candidate], status="static_candidates", draft_reference="missing",
                priority="specific")


class Feedback(unittest.TestCase):
    def test_changed_input_only_property_cannot_silently_pass(self):
        original = "L1 amount=8。\n" + _RISK
        report = audit(original + "\n1 ns = 2 ps", previous=original)
        self.assertEqual(report["revision"]["introduced"], 1)
        retry = answer_audit._hook(report, True, True, remaining=0)
        self.assertEqual(retry["decision"], "block")
        self.assertIn("答卷 L3", retry["reason"])
        self.assertIn("$stable", retry["reason"])
        self.assertIn("并发", retry["reason"])
        self.assertIn("不再调用工具", retry["reason"])
        self.assertNotIn("members", str(retry))
        after = answer_audit._hook(report, False, True)
        self.assertNotIn("decision", after)
        self.assertIn("新增", after["systemMessage"])
        self.assertIn("并发", after["systemMessage"])
        self.assertIn("暂缓", after["systemMessage"])

    def test_remaining_risk_without_numeric_issues(self):
        report = audit(_RISK, previous=_RISK)
        self.assertEqual(report["conflicts"], 0)
        alert = answer_audit._hook(report, False, True)
        self.assertIn("暂缓", alert["systemMessage"])
        self.assertNotIn("decision", alert)
        plain = answer_audit._hook(report, True, False)
        self.assertNotIn("decision", plain)
        self.assertIn("concurrent", plain["systemMessage"])
        report = audit(_RISK.replace(") |-> members[id]", " && !members[id]) |=> $stable(total)"))
        self.assertNotIn("decision", answer_audit._hook(report, True, True))

    def test_cli_does_not_spend_calls_it_does_not_have(self):
        case = test_feedback34.Feedback()
        case.setUp()
        self.addCleanup(case.doCleanups)

        def run(draft, n):
            return case.cli(draft, "--close-loop", "--remaining-calls", str(n))

        draft = "L1 写入。\nL3 消费。"
        self.assertIn("最多补查一次", run(draft, 1)["reason"])
        self.assertNotIn("decision", run(draft, 0))
        conflict = "L1 写入。\nL2 数据不可见，valid=0。\nL3 已接纳。"
        self.assertIn("不再调用工具", run(conflict, 0)["reason"])
        self.assertIn("并发", run(_RISK, 0)["reason"])

    def test_weak_evidence_only_warns(self):
        # An equal value and a conditional witness cannot prove a contradiction.
        earlier = audit("L2 首次异常 amount=8。", _DATA, _DATA.replace("ns=5", "ns=6"))
        self.assertTrue(earlier["first"]["earlier"])
        witness = audit("~~~sv\nassert property (@(posedge k) go |-> ack);\n~~~\n断言在 5 ns 失败。")
        self.assertTrue(witness["witness"]["unchecked"])
        lookahead = audit("L2 更新",
                          "ns=1 PIPE scope=a clock=c sample=pre ptr=7 next_ptr=18",
                          "ns=2 PIPE scope=a clock=c sample=pre ptr=18")
        self.assertTrue(lookahead["segments"]["precompute"]["missing"])
        for result in earlier, witness, lookahead:
            with self.subTest(result=result):
                self.assertEqual(result["conflicts"], 0)
                reply = answer_audit._hook(result, True, True)
                self.assertNotIn("decision", reply)
                self.assertIn("systemMessage", reply)

    def test_controlled_lookahead_and_limited_window(self):
        result = audit("L5 L10 发生写入。", *test_precompute37.route())
        self.assertIn("预计算", answer_audit._hook(result, True, True)["reason"])
        result["window"]["limited"] = True
        self.assertNotIn("decision", answer_audit._hook(result, True, True))
        result["conflicts"] = 1
        self.assertIn("矛盾", answer_audit._hook(result, True, True)["reason"])

    def test_only_specific_uncovered_checker_prompts_a_revision(self):
        report = audit("L1 amount=8。")
        report["final_checks"] = site()
        reply = answer_audit._hook(report, True, True, remaining=2)
        self.assertEqual(reply["decision"], "block")
        for hint in ("records.svh:45", "条件行 43", "静态候选", "日志 L1", "最多补查一次"):
            self.assertIn(hint, reply["reason"])
        self.assertNotIn("INERT_SENTINEL", str(reply))
        self.assertNotIn("tb/", str(reply))
        self.assertNotIn("decision", answer_audit._hook(report, True, True, remaining=0))
        for mark in (dict(priority="tentative"), dict(needs_refresh=True), dict(draft_reference="exact"),
                     dict(draft_reference="ambiguous"), dict(sites=[])):
            report["final_checks"] = dict(site(), **mark)
            out = answer_audit._hook(report, True, True)
            self.assertNotIn("decision", out)
            if mark.get("draft_reference") != "exact":
                self.assertIn("systemMessage", out)

    def test_only_validated_coordinates_in_hook_text(self):
        report = audit("1 ns = 5 ps")
        for change in (dict(file="x\nINERT_SENTINEL.sv"), dict(file="x.sv;INERT_SENTINEL"),
                       dict(file="a" * 64 + ".sv"), dict(line=True), dict(line="INERT_SENTINEL"),
                       dict(line=2**53), dict(line=0)):
            report["final_checks"] = site(**change)
            reason = answer_audit._hook(report, True, True)["reason"]
            self.assertNotIn("INERT_SENTINEL", reason)
            self.assertNotIn("静态候选", reason)

    def test_remaining_bounds(self):
        for value in (-1, 10001, True, "1"):
            with self.assertRaises(ValueError):
                final_review.feedback({}, remaining=value)

    def test_review_does_not_certify_synthetic_counterexamples(self):
        report = audit(_RISK)
        out = dict(candidates=report["candidates"], final_checks=site())
        final_review.summarize({"draft": _RISK}, out)
        self.assertEqual(out["submission"]["status"], "review")
        self.assertIn("concurrently", out["submission"]["actions"][0])
        self.assertIn("final_checks", " ".join(out["submission"]["actions"]))


class BudgetAdvice(unittest.TestCase):
    def test_feedback_guides_without_extra_notices_or_argument_retention(self):
        asked = {"answer_review": {"draft": "INERT_SENTINEL"}}
        budget = CallBudget()
        notices = []
        for i in range(1, 26):
            self.assertTrue(budget.take())
            asked["answer_review"]["anchor"] = i
            response = {"submission": {"conflicts": ["INERT_SENTINEL"]}} if i == 14 else {"isError": True}
            hint = budget.notice("transaction_chain", asked, response)
            if hint:
                notices.append((i, hint["advice"]))
                budget.sent()
        self.assertEqual([n for n, _ in notices], [14, 18, 20])
        self.assertIn("conflicts", notices[0][1])
        self.assertIn("failed", notices[1][1])
        self.assertIn("revision", notices[2][1])
        self.assertNotIn("INERT_SENTINEL", str(notices) + repr(vars(budget)))

    def test_keep_limits_and_retries_distinct(self):
        budget = CallBudget(10, hard=True)
        for _ in range(7):
            budget.take()
        args = {"answer_review": {"draft": "INERT_SENTINEL"}}
        retry = budget.notice("transaction_chain", args, {"isError": True})
        self.assertIn("shorter draft", retry["advice"])
        budget.sent()
        for _ in range(3):
            self.assertTrue(budget.take())
        final = budget.notice("transaction_chain", args, {"submission": {"conflicts": []}})
        self.assertIn("Hard limit", final["advice"])
        self.assertFalse(budget.take())
