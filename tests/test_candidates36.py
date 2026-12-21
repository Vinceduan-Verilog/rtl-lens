"""Independent, bounded claims for every candidate in a proposed answer."""

import unittest
from unittest import mock

import assertion_candidates as candidates
import assertion_context
import final_review
import test_submission31


_GOOD = "accepted && busy && !members[id] |=> $stable(count)"
_BAD = "(accepted && busy && live[id]) |-> members[id]"
_LEGAL = {
    "pre": dict(accepted=1, busy=1, live="4'b1100", members="4'b1000", id=2, count=1),
    "next": dict(count=1),
}


def fenced(body, lang="sv"):
    return "~~~" + lang + "\n" + body + "\n~~~"


class CandidateReview(unittest.TestCase):
    def test_valid_primary_does_not_exonerate_inline_alternative(self):
        draft = fenced(_GOOD) + "\n或用 `" + _BAD + "`，结果相同。"
        summary = candidates.review(draft)
        self.assertEqual(summary["checked"], 2)
        self.assertEqual(summary["conflicts"], 0)
        alt = summary["items"][1]
        self.assertEqual(alt["line"], 4)
        self.assertTrue(alt["synthetic"])
        self.assertEqual(alt["scenario"], "concurrent_nonmember")
        self.assertEqual(alt["healthy"], "not_supplied")
        self.assertEqual(summary["status"], "review_required")
        out = test_submission31.Submission().ask(draft=draft, healthy=_LEGAL)
        self.assertEqual(out["semantics"]["healthy"], "satisfied")
        self.assertEqual(out["semantics"]["binding"], "unverified")
        report = out["candidates"]
        self.assertEqual([i["healthy"] for i in report["items"]], ["satisfied", "violated"])
        self.assertEqual(report["conflicts"], 1)
        self.assertEqual(out["status"], "contradicted")
        self.assertIn("candidates", out["submission"]["conflicts"])

    def test_separate_bindings_in_one_or_multiple_fences(self):
        a = "a1: assert property (go |-> ok);"
        b = "a2: assert property (go |=> ok);"
        trace = {"healthy": {"pre": {"go": 1, "ok": 1}, "next": {"ok": 0}}}
        for draft in (fenced(a + " " + b), fenced(a) + "\n" + fenced(b, "systemverilog"),
                      a + "\r\n" + b, "`go |-> ok`，另可 `go |=> ok`"):
            with self.subTest(draft=draft):
                report = candidates.review(draft, trace)
                self.assertEqual(report["total"], 2)
                first, second = report["items"]
                self.assertEqual(first["healthy"], "satisfied")
                self.assertEqual(second["healthy"], "violated")
                self.assertNotEqual(first["sha256"], second["sha256"])

    def test_local_property_and_named_binding_are_one_candidate(self):
        body = """// comment mentioning bad |-> foo
property p;
  @(posedge clk)
  go |-> ok;
endproperty
/* ignored
assert property (a |-> b);
*/
a: assert property (p) else $error("oops |-> ;", code);
b: assert property (stop |-> zero);"""
        report = candidates.review(fenced(body))
        self.assertEqual([i["line"] for i in report["items"]], [3, 11])
        self.assertEqual(report["checked"], 2)
        self.assertNotIn("oops", str(report))
        duplicate = candidates.review(fenced(body + "\nproperty p; a |-> b; endproperty"))
        self.assertGreaterEqual(duplicate["unchecked"], 2)
        self.assertEqual(duplicate["checked"], 1)

    def test_explicit_binding_does_not_transfer_time_or_health(self):
        good = "@(posedge c) go |-> ok"
        other = "@(posedge c) go |-> !ok"
        draft = fenced("go |-> !ok;\n" + other + ";\n@(negedge c) go |-> !ok;\n" + good)
        out = test_submission31.Submission().ask(
            draft=draft, healthy={"go": 1, "ok": 1},
            assertion=dict(line=1, operator="|->", property_text=good),
            raw="ps=1 BUS clock=c edge=posedge scope=x sample=pre go=1 ok=0\n",
        )
        report = out["candidates"]
        self.assertEqual(report["checked"], 4)
        self.assertEqual([i["healthy"] for i in report["items"]],
                         ["unknown", "violated", "unknown", "satisfied"])
        self.assertEqual(report["items"][1]["binding"], "different_text")
        self.assertEqual(report["items"][3]["binding"], "same_expression")
        self.assertEqual(out["semantics"]["binding"], "unverified")
        self.assertNotIn("evaluation_time", str(report))

    def test_assumptions_reset_enable_and_scope(self):
        draft = fenced("disable iff (!rn) go |-> ok;\ngo |-> ok;\n!go |-> ok")
        report = candidates.review(draft, {"healthy": dict(go=1, ok=0), "assume_enabled": True})
        self.assertEqual([i["healthy"] for i in report["items"]],
                         ["unknown", "violated", "vacuous"])
        self.assertEqual(report["items"][0]["conditional_healthy"], "violated")
        self.assertEqual(report["conflicts"], 1)
        report = candidates.review(draft, {"healthy": dict(go=1, ok=0, rn=0)})
        self.assertEqual(report["items"][0]["healthy"], "disabled")

    def test_clock_mismatch_cannot_certify_or_reject_a_healthy_trace(self):
        scope = dict(active="go", clock="pclk", edge="posedge")
        for clock in ("posedge aclk", "negedge pclk"):
            for ok in (0, 1):
                for reset in ("", "disable iff (!rn) "):
                    text = "assert property (@(" + clock + ") " + reset + "go |-> ok);"
                    out = test_submission31.Submission().ask(
                        draft=text, healthy=dict(go=1, ok=ok), scope=scope, assume_enabled=True,
                    )
                    self.assertEqual(out["assertion_scope"]["clock"], "mismatch")
                    self.assertEqual(out["semantics"]["healthy"], "unknown")
                    self.assertEqual(out["semantics"]["status"], "unknown")
                    self.assertNotIn("conditional_healthy", out["semantics"])
                    self.assertNotIn("supplied_result", out["examples"])
                    self.assertEqual(out["candidates"]["items"][0]["healthy"], "unknown")
                    self.assertEqual(out["status"], "review_required")

    def test_scope_takes_precedence_over_clock_of_first_candidate(self):
        draft = fenced("assert property (@(posedge aclk) go |-> ok);\n"
                       "assert property (@(posedge pclk) go |-> ok);")
        out = test_submission31.Submission().ask(
            draft=draft, healthy=dict(go=1, ok=0),
            scope=dict(active="go", clock="pclk", edge="posedge"),
        )
        first, second = out["candidates"]["items"]
        self.assertEqual((first["healthy"], second["healthy"]), ("unknown", "violated"))
        self.assertEqual(out["candidates"]["conflicts"], 1)

    def test_content_identity_ignores_format_and_order(self):
        before = candidates.review("go |-> ok; go |=> !p;")["items"]
        after = candidates.review(fenced(
            "assert property (go |=> (!p));\nproperty q; (go) |-> ok; endproperty"
        ))["items"]
        self.assertEqual([i["sha256"] for i in before], [i["sha256"] for i in after[::-1]])
        self.assertNotEqual(before[0]["sha256"],
                            candidates.review("@(posedge clk) go |-> ok")["items"][0]["sha256"])

    def test_incomplete_unsupported_unbound_examples_and_limits(self):
        for draft in (fenced("go |-> ##3 ok"), "~~~sv\ngo |-> ok", "assert property (p);",
                      fenced("go |-> ok", "python"), "反例 `go |-> ok`", "go |-> (", "assert (ok);",
                      "go |-> " + "a" * 1024):
            with self.subTest(draft=draft):
                item, = candidates.review(draft, {"healthy": dict(go=1, ok=0)})["items"]
                self.assertEqual(item["status"], "unknown")
                self.assertEqual(item["healthy"], "unknown")
        self.assertFalse(candidates.review(fenced("// a |=> b\n/* c |-> d */")))
        out = test_submission31.Submission().ask(draft=fenced("assert property (x |-> y);\n" * 70))
        record = out["candidates"]
        self.assertEqual(record["checked"], 8)
        self.assertEqual(record["total"], 70)
        self.assertEqual(record["omitted"], 62)
        self.assertEqual(record["unchecked"], 62)
        self.assertTrue(any("omitted" in i for i in out["submission"]["actions"]))

    def test_negative_example_is_not_a_recommended_property(self):
        out = test_submission31.Submission().ask(
            draft="错误写法：\n\n" + fenced("go |-> ok"),
            healthy=dict(go=1, ok=0),
        )
        self.assertEqual(out["candidates"]["unchecked"], 1)
        self.assertEqual(out["status"], "review_required")
        self.assertEqual(out["semantics"]["healthy"], "unknown")

    def test_wrapped_reference_cannot_ignore_outer_disable_or_clock(self):
        declaration = "property p; go |-> ok; endproperty"
        binding = "assert property (@(posedge c) disable iff (rst) p);"
        for draft in [declaration + "\n" + binding, fenced(declaration + "\n" + binding),
                      fenced(declaration) + "\n" + fenced(binding)]:
            with self.subTest(draft=draft):
                out = test_submission31.Submission().ask(
                    draft=draft, healthy=dict(go=1, ok=0, rst=1),
                )
                self.assertEqual(out["status"], "review_required")
                self.assertEqual(out["candidates"]["conflicts"], 0)
                self.assertEqual(out["candidates"]["checked"], 0)
                self.assertEqual(out["semantics"]["healthy"], "unknown")

    def test_inline_rejected_alternative_does_not_clear_good_primary(self):
        for prefix in ("不要写成", "不应写成", "不能这么写"):
            for primary in ("主断言 `go |-> ok`，", fenced("go |-> ok") + "\n"):
                draft = primary + prefix + " `go |-> !ok`"
                out = test_submission31.Submission().ask(draft=draft, healthy=dict(go=1, ok=1))
                first, second = out["candidates"]["items"]
                self.assertEqual(first["healthy"], "satisfied")
                self.assertTrue(second["excluded"])
                self.assertEqual(out["status"], "review_required")
                if primary.startswith("~"):
                    self.assertEqual(out["semantics"]["healthy"], "satisfied")
                    self.assertEqual(out["semantics"]["binding"], "draft")

    def test_negative_or_quoted_example_before_positive_does_not_choose_clock(self):
        example = "@(negedge clk) go |-> ok"
        good = fenced("@(posedge clk) go |-> !ok")
        for intro in ("不要写成 `" + example + "`", "反例：\n" + fenced(example),
                      "不能这么写：\n" + fenced(example + " " * 1100 + "&& go"),
                      "> 反例 `" + example + "`", "反例：\n`" + example + "`"):
            with self.subTest(intro=intro[:20]):
                out = test_submission31.Submission().ask(
                    draft=intro + "\n" + good, healthy=dict(go=1, ok=1),
                )
                self.assertEqual(out["semantics"]["healthy"], "violated")
                self.assertEqual(out["candidates"]["items"][-1]["healthy"], "violated")
                self.assertEqual(out["candidates"]["conflicts"], 1)

    def test_operators_in_prose_do_not_displace_candidates(self):
        text = "上升沿后检查（`|=>`），也可以测试 `go |-> ok`。"
        report = candidates.review(text, {"healthy": dict(go=1, ok=0)})
        self.assertEqual(report["total"], 1)
        self.assertEqual(report["conflicts"], 1)
        text = "备选一： go |-> ok\n备选二： go |-> !ok"
        self.assertEqual(candidates.review(text)["checked"], 2)

    def test_many_negative_examples_do_not_crowd_out_primary(self):
        draft = "反例：\n" + fenced("assert property (go |-> !ok);\n" * 12)
        draft += "\n" + fenced("go |-> ok")
        out = test_submission31.Submission().ask(draft=draft, healthy=dict(go=1, ok=1))
        report = out["candidates"]
        self.assertEqual(report["total"], 13)
        self.assertEqual(report["excluded"], 12)
        self.assertEqual(report["omitted"], 5)
        self.assertEqual(report["items"][-1]["healthy"], "satisfied")
        self.assertEqual(out["semantics"]["binding"], "draft")
        self.assertEqual(out["status"], "review_required")

    def test_one_module_snapshot_for_all_candidates(self):
        args = dict(draft=fenced(_GOOD) + "\n`" + _BAD + "`", module="u")
        with mock.patch.object(assertion_context, "_resolve", return_value={
            "text": "module u; logic busy, accepted; logic [3:0] members, live; endmodule",
            "file": "unit.sv",
        }) as resolve:
            out = {}
            final_review.check(args, out, [], [], "ns", project=object())
            resolve.assert_called_once()
            self.assertEqual(out["candidates"]["checked"], 2)

    def test_no_cross_application_of_synthetic_witness(self):
        out = candidates.review(fenced(_BAD) + "\n" + fenced(_GOOD))
        self.assertTrue(out["items"][0]["synthetic"])
        self.assertEqual(out["items"][1]["healthy"], "not_supplied")
        self.assertEqual(out["conflicts"], 0)

    def test_cdc_conflict_triggers_submission_revision(self):
        out = {"cdc_edges": {"conflicts": 1, "checked": 2, "issues": []}}
        final_review.summarize({}, out)
        self.assertEqual(out["submission"]["conflicts"], ["cdc_edges"])
        self.assertEqual(out["status"], "contradicted")

    def test_apb_read_denial_prompts_recheck(self):
        out = {"readback": {"status": "contradicted"}}
        final_review.summarize({}, out)
        self.assertIn("readback", out["submission"]["conflicts"])
        self.assertIn("accepted APB read", out["submission"]["actions"][0])
