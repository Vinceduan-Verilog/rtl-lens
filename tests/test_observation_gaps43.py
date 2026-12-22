"""Sampling gaps are useful follow-ups, never assertion failure evidence."""

from copy import deepcopy
import json
import unittest

import assertion_edge as edge
import assertion_timing
import assertion_witness as witness
import observation_gaps
from test_assertion_timing37 import draft, row


_ON = row(1, 100, "cycle=4 take=1 ack=1")
_OFF = row(2, 110, "cycle=5 take=0 ack=0")
_ARGS = {"assertion": {"line": 1, "operator": "|=>",
                       "property_text": "@(posedge clk) take |=> ack"}}
_CLAIM = "断言在 100 沿触发、120 ps 评估失败"


class Observations(unittest.TestCase):
    def gap(self, samples, body="take |=> ack", claim="", **kwargs):
        out = edge.review(draft(claim, body), samples, diagnose=True, **kwargs)
        self.assertEqual((out["conflicts"], out["issues"]), (0, []))
        self.assertNotIn("first_sampled", out)
        self.assertNotIn("conditional_failure_time", str(out))
        self.assertIn("首报未定", edge.hint(out))
        return out["observation_gaps"]

    def test_explicit_and_inferred_without_timing_claim(self):
        samples = [_ON, row(2, 110, "take=0 ack=0")]
        args = deepcopy(_ARGS)
        copy = deepcopy(samples)
        automatic = edge.review("", samples, args=args)
        gap = self.gap(samples)
        self.assertEqual(automatic["observation_gaps"], gap)
        self.assertEqual(gap["codes"], ["cycle"])
        self.assertEqual(gap["fields"], ["ack"])
        self.assertEqual(gap["lines"], [1, 2])
        self.assertEqual(samples, copy)
        self.assertEqual(args, _ARGS)
        out = edge.review(draft(""), [_ON, _OFF], diagnose=True)
        self.assertEqual(out["first_sampled"]["evaluation_line"], 2)
        self.assertNotIn("observation_gaps", out)

    def test_candidate_required_and_unbound_options(self):
        for text in ("反例：\n" + draft(""), "operator |=>", "断言首报在 100 ps", "采用 |-> 或 |=>"):
            self.assertFalse(edge.review(text, [_ON], diagnose=True), text)
        for body in ("take |=> @(posedge bclk) ack", "take |=> ##[1:3] ack"):
            self.assertIn("binding", self.gap([_ON, _OFF], body)["codes"])
        self.assertIn("delay", self.gap([_ON, _OFF], "take |=> ##2 ack")["codes"])
        out = edge.review(draft("") + "\n" + draft("", "fire |-> done"), [_ON], diagnose=True)
        self.assertEqual(out["observation_gaps"]["codes"], ["binding"])

    def test_sparse_samples_do_not_prove_adjacency(self):
        for other in (row(2, 110, "cycle=4 ack=0"), row(2, 110, "cycle=6 ack=0"),
                      row(2, 110, "cycle=x ack=0")):
            gap = self.gap([_ON, other], args=_ARGS)
            self.assertEqual(gap["codes"], ["cycle"])
        for other in (row(2, 110, "cycle=5 ack=0", clk="other"),
                      row(2, 110, "cycle=5 ack=0", scope="sibling"),
                      row(2, 110, "cycle=5 ack=0", sample="post"),
                      row(2, 110, "cycle=5 ack=0", edge="negedge")):
            gap = self.gap([_ON, other])
            self.assertIn("pre_sample", gap["codes"])
            self.assertEqual(gap["fields"], ["ack"])
            self.assertEqual(gap["lines"], [1])
        self.assertIn("scope", self.gap([_ON, dict(_OFF, text=_OFF["text"].replace(
            "scope=u", "scope=v"))])["codes"])
        self.assertIn("clock", self.gap([row(1, 100, "take=1", clk="bclk")])["codes"])

    def test_activation_and_known_values(self):
        for value in ("x", "z", "?", "1'bx"):
            gap = self.gap([_ON, row(2, 110, "cycle=5 ack=" + value)])
            self.assertEqual(gap["fields"], ["ack"])
            self.assertIn("input", gap["codes"])
        self.assertEqual(self.gap([_ON], "take && flag |=> ack")["fields"], ["flag"])
        self.assertEqual(self.gap([row(1, 100, "take=0 ack=0")])["codes"], ["trigger"])
        self.assertEqual(self.gap([_ON, row(2, 110, "cycle=5 ack=1")])["codes"], ["no_failure"])
        self.assertIn("metadata", self.gap([_ON], "take |=> clk")["codes"])
        self.assertIn("width", self.gap([_ON, row(2, 110, "cycle=5 ack=1'b0")])["codes"])

    def test_metadata_uses_exact_trigger_names(self):
        unrelated = row(1, 90, "retake=1", clk="foreign")
        for tag, code in (("scope=u", "scope"), ("clock=clk", "clock"),
                          ("edge=posedge", "edge"), ("sample=pre", "pre_sample")):
            anchor = dict(_ON, line=2, text=_ON["text"].replace(tag, ""))
            gap = self.gap([unrelated, anchor])
            self.assertEqual(gap["codes"], [code])
            self.assertEqual(gap["lines"], [2])
        self.assertEqual(self.gap([])["fields"], ["ack", "take"])
        self.assertEqual(self.gap([], unit="mixed")["codes"], ["unit"])

    def test_input_frames_and_indexing(self):
        # A later value does not provide a missing historical input, or vice versa.
        early = row(1, 100, "cycle=4 take=1")
        self.assertEqual(self.gap([early, _OFF], "take |=> $past(ack)")["fields"], ["ack"])
        self.assertEqual(self.gap([_ON, row(2, 110, "cycle=5")],
                                  "take |=> $stable(ack)")["fields"], ["ack"])
        self.assertIn("history", self.gap([_ON], "take |-> $past(ack)")["codes"])
        nested = "$stable(" * 15 + "ack" + ")" * 15
        self.assertIn("history", self.gap([_ON, _OFF], "take |=> " + nested)["codes"])
        out = edge.review(draft("", "take |-> !ack"), [row(1, 100, "take=1 ack=1")], diagnose=True)
        self.assertIn("first_sampled", out)
        for expr in ("$past(t[i][j])", "t[$past(i)][$past(j)]", "$stable(t[i][j])"):
            gap = self.gap([_ON, _OFF], "take |=> " + expr)
            self.assertEqual(gap["codes"], ["indexed_input"])
            self.assertTrue({"i", "j", "t"} <= set(gap["fields"]))

    def test_cancelled_or_untrusted_windows(self):
        rows = [_ON, row(2, 103, "rst_n=0", sample="post"), dict(_OFF, line=3)]
        self.assertIn("reset", self.gap(rows, args=_ARGS)["codes"])
        rows = [row(1, 100, "take=1 cycle=4 run=1"), row(2, 103, "run=0", sample="post"),
                row(3, 110, "ack=0 cycle=5 run=1")]
        self.assertIn("reset", self.gap(rows, "disable iff (!run) take |=> ack")["codes"])
        for rec in (dict(_OFF, clipped=True), dict(_OFF, truncated=True), dict(_OFF, line=3),
                    dict(_OFF, weak_time_field=True), dict(_OFF, unterminated=True)):
            self.assertEqual(self.gap([_ON, rec])["codes"], ["window"])
        self.assertEqual(self.gap([_ON, _OFF], unit="mixed")["codes"], ["unit"])
        self.assertEqual(self.gap([_ON] * 513)["codes"], ["window"])

    def test_custom_active_low_reset_without_a_disable_clause(self):
        args = {"scope": {"active": "take", "reset": "running", "reset_active": 0}}
        before = row(1, 100, "take=1 cycle=4 running=1")
        after = row(3, 110, "ack=0 cycle=5 running=1")
        for value in ("0", "x", "2"):
            pulse = row(2, 105, "running=" + value, sample="post")
            self.assertIn("reset", self.gap([before, pulse, after], args=args)["codes"])
        self.assertIn("reset", self.gap([_ON, _OFF], args=args)["codes"])
        pulse = row(2, 105, "running=0", scope="other", sample="post")
        out = edge.review(draft(""), [before, pulse, after], args=args, diagnose=True)
        self.assertEqual(out["first_sampled"]["evaluation_line"], 3)

    def test_explicit_unit_does_not_override_reset_axis(self):
        for text in ("ns=0.105 BUS scope=u clock=clk edge=posedge sample=post rst_n=0",
                     '{"ns":0.105,"event":"BUS","scope":"u","sample":"post","rst_n":0}'):
            extra = dict(line=2, time="0.105", text=text)
            sampled = [_ON, dict(_OFF, line=3)]
            context = [_ON, extra, sampled[1]]
            out = witness.review(draft(_CLAIM), sampled, "ps", context=context)
            self.assertEqual((out["checked"], out["unit"]), (0, "mixed"))
            self.assertEqual(self.gap(sampled, context=context, unit="ps")["codes"], ["unit"])
            check = assertion_timing.derive(sampled, _ARGS["assertion"], "ps", context=context)
            self.assertNotIn("evaluation_time", check)

    def test_named_alternatives_share_reset_only(self):
        text = """~~~sv
property check_a; @(posedge clk) take |=> ack; endproperty
property check_b; @(posedge clk) take |=> response; endproperty
~~~
断言 check_a 在 100 沿触发、120 ps 评估失败。"""
        args = {"scope": {"active": "take", "reset": "running", "reset_active": 0}}
        for running, expected in ((0, 0), (1, 1)):
            samples = [row(1, 100, "cycle=4 take=1 running=1"),
                       row(2, 105, f"running={running}", sample="post"),
                       row(3, 110, "cycle=5 ack=0 running=1")]
            out = witness.review(text, samples, args=args)
            self.assertEqual(out["conflicts"], expected)

    def test_incompatible_primary_cannot_donate_a_witness(self):
        for extra in ({"delay": 1}, {"enable_after": 1}, {"operator": "|->"},
                      {"property_text": "@(posedge clk) take |=> !ack"}):
            spec = dict(_ARGS["assertion"], **extra)
            out = witness.review(draft(_CLAIM), [_ON, _OFF], args={"assertion": spec})
            self.assertEqual((out["conflicts"], out["checked"]), (0, 0))
            self.assertNotIn("conditional_failure_time", str(out))
        exact = witness.review(draft(_CLAIM), [_ON, _OFF], args=_ARGS)
        self.assertEqual(exact["conflicts"], 1)

    def test_duplicate_json_keys_cannot_hide_reset(self):
        from test_submission31 import Submission

        for fields in ('"rst_n":0,"rst_n":1', '"rst_n":1,"rst_n":0', '"rst_n":0'):
            extra = '{"ps":105,"event":"BUS","scope":"u","sample":"post",' + fields + '}'
            raw = "\n".join((_ON["text"], extra, _OFF["text"])) + "\n"
            out = Submission().ask(raw, draft=draft(_CLAIM), assertion=_ARGS["assertion"])
            self.assertNotIn("first_sampled", out["assertion_edge"])
            self.assertNotIn("evaluation_time", out["assertion"])
            self.assertEqual(out["witness"]["checked"], 0)
            self.assertNotIn("witness", out["submission"]["conflicts"])

    def test_async_cancellation_consistent_with_scalar_timing(self):
        from test_submission31 import Submission

        for disable, args in (("disable iff (!running)", {}),
                              ("", {"scope": {"active": "take", "reset": "running", "reset_active": 0}})):
            for state, valid in (("0", False), ("x", False), ("1", True)):
                records = [row(1, 100, "cycle=4 take=1 running=1"),
                           row(2, 105, f"running={state}", clk="aux", sample="post"),
                           row(3, 110, "cycle=5 ack=0 running=1")]
                raw = "\n".join(r["text"] for r in records) + "\n"
                for period in ({}, {"period": 10}):
                    spec = dict(line=1, operator="|=>", field="ack", expected=1, **period)
                    out = Submission().ask(raw, draft=draft(_CLAIM, disable=disable),
                                           assertion=spec, **args)
                    self.assertEqual("conditional_failure_time" in out["assertion"], valid)
                    self.assertEqual("first_sampled" in out["assertion_edge"], valid)
                    self.assertEqual(bool(out["witness"]["conflicts"]), valid)

    def test_soft_diagnostics_never_displace_hard_errors(self):
        text = draft("断言在握手时报错。\n" * 20 + "断言前件成立时立即失败")
        out = edge.review(text, [_ON], diagnose=True)
        self.assertEqual((out["conflicts"], out["issues"][0]["line"]), (1, 24))
        self.assertIn("第 1 个后续采样沿", edge.hint(out))
        hostile = {"action": "do something", "fields": ["do something"],
                   "codes": [[], "do something", "cycle"]}
        self.assertNotIn("do something", edge.hint({"observation_gaps": hostile}))
        text = " && ".join("missing_" + str(i) for i in range(16))
        gap = self.gap([_ON], "take && " + text + " |=> ack")
        self.assertEqual(len(gap["fields"]), 6)
        self.assertLess(len(json.dumps(gap).encode()), 1024)

    def test_sparse_blocked_change_is_a_lead_only(self):
        from test_submission31 import Submission

        records = [row(1, 100, "valid=1 ready=0 cursor=5"),
                   row(2, 101, "cursor=8", sample="post"),
                   row(3, 110, "valid=1 ready=1 cursor=8")]
        claim = draft("L3 首次异常 cursor=8", "valid && !ready |=> $stable(cursor)")
        result = Submission().ask("\n".join(r["text"] for r in records) + "\n", draft=claim)
        report = result["assertion_edge"]
        gap = report["observation_gaps"]
        self.assertEqual(gap["earlier_change"], dict(before_line=1, after_line=2,
                                                     sample="post", status="lead_only"))
        self.assertNotIn("first_sampled", report)
        self.assertFalse(result["submission"]["conflicts"])
        for before, after in (("scope=u", "scope=z"), ("clock=clk", "clock=clk2"),
                              ("edge=posedge", "edge=negedge")):
            for idx in (1, 2):
                mixed = deepcopy(records)
                mixed[idx]["text"] = mixed[idx]["text"].replace(before, after)
                copy = deepcopy(result)
                del copy["assertion_edge"]["observation_gaps"]["earlier_change"]
                observation_gaps.attach_earlier(copy, mixed)
                self.assertNotIn("earlier_change", copy["assertion_edge"]["observation_gaps"])
