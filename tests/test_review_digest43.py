"""Check that a shorter report does not hide an adverse result or invent timing."""
import unittest

import answer_review
import final_review
import protocol
import review_digest
import review_time
import test_submission31 as samples


_CLOCK = samples._CLOCK.replace("clock=clk", "clock=clk edge=posedge")
_SVA = "assert property (@(posedge clk) fire |=> !q);"


def check(draft, **kwargs):
    return samples.Submission().ask(_CLOCK, draft=draft, **kwargs)


class ConciseReview(unittest.TestCase):
    def test_brief_never_hides_failing_claims_or_first_edge(self):
        args = dict(draft="L1 fire=0.\n~~~sv\n" + _SVA + "\n~~~", anchor=1,
                    assertion=dict(line=1, operator="|=>"),
                    healthy=dict(pre=dict(fire=1), next=dict(q=1)),
                    values=[dict(line=1, field="fire", value=0)])
        both = [check(brief=brief, **args) for brief in (False, True)]
        full, short = both
        self.assertEqual(short["view"], "brief")
        self.assertNotIn("view", full)
        self.assertEqual(short["status"], "contradicted")
        self.assertEqual(short["semantics"]["healthy"], "violated")
        first = short["assertion_edge"]["first_sampled"]
        # L2 is a post print at t=101, not the following clock at t=110.
        self.assertEqual((first["trigger_line"], first["evaluation_line"]), (1, 3))
        self.assertEqual(first["conditional_failure_time"], "110")
        for key in ("values", "assertion_edge", "submission", "unverified_lines", "window"):
            self.assertEqual(full[key], short[key])
        self.assertLess(len(protocol.encode(short)), len(protocol.encode(full)))

    def test_ambiguous_binding_cannot_borrow_the_parameter_schedule(self):
        other = _SVA.replace("posedge clk", "negedge other").replace("|=>", "|->")
        timing = dict(line=1, operator="|=>", period=10)
        for draft in ("L1 fire=1\n" + other, "L1 fire=1\n" + chr(96) + other + chr(96),
                      "~~~sv\n" + _SVA + "\n~~~\n~~~sv\n" + other + "\n~~~"):
            out = check(draft, assertion=timing, brief=True)
            self.assertEqual(out["assertion"]["status"], "unknown")
            self.assertNotIn("evaluation_time", out["assertion"])
        explicit = check("L1 fire=1\n~~~sv\n" + other + "\n~~~", assertion=timing, brief=True)
        self.assertEqual(explicit["assertion"]["status"], "contradicted")

    def test_digest_keeps_sample_requirements_and_selector_disagreement(self):
        prop = _SVA.replace("!q", "$stable(mem[idx])")
        result = check("L1 fire=1\n~~~sv\n" + prop + "\n~~~", brief=True, anchor=1,
                       healthy=dict(pre={"fire": 1, "mem[0]": 0, "idx": 0},
                                    next={"mem[1]": 0, "idx": 1}))
        self.assertEqual(result["semantics"]["index_check"]["status"], "changed")
        gap = result["assertion_edge"]["observation_gaps"]
        self.assertIn("indexed_input", gap["codes"])
        self.assertNotIn("first_sampled", result["assertion_edge"])
        self.assertIn("不同元素", "".join(result["submission"]["actions"]))
        self.assertNotIn("decision", final_review.stop_decision(result, False, True))

    def test_unknown_independent_checks_remain_unverified(self):
        self.assertEqual(review_digest.shorten({
            "cdc_edges": dict(status="inconclusive", partial=True, unchecked=4, issues=[]),
        })["summaries"]["cdc_edges"], dict(status="inconclusive", partial=True, unchecked=4))
        for params in ({"brief": True}, {"brief": 1, "lines": [1]}, {"brief": "true"}):
            with self.assertRaises(ValueError):
                answer_review.validate(params)

    def test_transport_retains_per_property_evidence_on_reduction(self):
        data = dict(status="review_required", candidates=dict(
            items=[dict(line=2, status="risk", gate="possible_config_only", detail="x" * 4000),
                   dict(line=3, status="risk", index_check=dict(status="changed")),
                   dict(line=4, status="risk", excluded=True)]),
            assertion_edge=dict(items=["x" * 4096], observation_gaps=dict(codes=["history"])),
            semantics=dict(index_check=dict(status="changed")))
        out = answer_review._bounded(data, 800)
        self.assertEqual([r["line"] for r in out["candidates"]["items"]], [2, 3])
        self.assertEqual(out["candidates"]["items"][0]["gate"], "possible_config_only")
        self.assertEqual(out["assertion_edge"]["observation_gaps"]["codes"], ["history"])
        self.assertLess(len(protocol.encode(out).encode()), 800)

    def test_soft_risk_does_not_trigger_expensive_revision_or_echo_draft(self):
        item = dict(line=9, index_check=dict(status="unverified", prior="never repeat"))
        report = dict(candidates=dict(items=[item]), edit_plan=dict(characters=3600))
        self.assertFalse(final_review.feedback(report))
        self.assertFalse(review_time._decisive(report))
        message = final_review.stop_decision(report, False, True)["systemMessage"]
        self.assertIn("动态下标", message)
        self.assertNotIn("never repeat", message)
        item["index_check"]["status"] = "changed"
        self.assertTrue(review_time._decisive(report))
        self.assertIn("不同元素", final_review.feedback(report))
        for kind, hint in (("negative_offset", "负偏移"), ("carry", "进位")):
            item.clear()
            item.update(line=9, synthetic=True, scenario=kind)
            self.assertIn(hint, final_review.feedback(report))
            self.assertIn("勿当作实测", final_review.feedback(report))
            item["excluded"] = True
            self.assertFalse(final_review.feedback(report))
