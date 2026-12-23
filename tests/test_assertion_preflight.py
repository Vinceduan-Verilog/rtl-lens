"""Candidate-only structural checks, shared by live review and the Stop hook."""

import unittest
from unittest.mock import patch

import answer_audit
import assertion_preflight as preflight
import test_edge_handoffs37
import test_submission31
import test_budget38


_DIRECT = "a: assert property (disable iff (!rst_n) take |=> $stable(x));"
_CLOCKED = _DIRECT.replace("(disable", "(@(negedge clk) disable")
_GEN = """generate
  for (genvar i=0; i<N; ++i) begin : row
    for (genvar j=0; j<N; ++j) begin : col
      assert property (@(posedge clk) take[i][j] |-> ready[i][j]);
    end : col
endgenerate"""


def module(body):
    return "module guard(input clk, rst_n, take, x);\n" + body + "\nendmodule : guard"


def fenced(text):
    return "~~~systemverilog\n" + text + "\n~~~"


class Preflight(unittest.TestCase):
    def test_collapsing_repeated_advice_cannot_demote_a_real_regression(self):
        text = fenced(module(_DIRECT + "\n" + _DIRECT.replace("a:", "b:")))
        report = test_budget38.audit(text + "\n1 ns = 2 ps", previous=text + "\n1 ns = 1000 ps")
        self.assertEqual(report["revision"]["introduced"], 1)
        response = answer_audit._hook(report, False, True)
        self.assertIn("暂缓采用修订", response["systemMessage"])
        self.assertIn("采样事件", response["systemMessage"])

    def test_complete_fenced_checker_has_its_own_sampling_event(self):
        assertion = 'assert property (take |=> q == $past(data)) else $fatal(1, "bad sample");'
        for label in ("", "p_check: "):
            text = fenced("// use @(posedge c)\n" + label + assertion)
            report = preflight.review(text)
            self.assertEqual(report["issues"], [dict(line=3, kind="clock_unverified")])
            self.assertEqual(report["conflicts"], 0)
            self.assertFalse(preflight.review(text.replace("(take", "(@(posedge c) take")))
            self.assertFalse(preflight.review("反例\n" + text))
        for snippet in (assertion[:-1], assertion + " x();", assertion.replace("take |=>", ""),
                        assertion.replace("$fatal", "check"), "always @(posedge c) " + assertion,
                        "assert property (q |-> b);", "assert property (q |-> b) else $error("):
            self.assertFalse(preflight.review(fenced(snippet)))
        self.assertFalse(preflight.review(assertion))

    def test_comment_cannot_supply_clock(self):
        body = "// 按 @(posedge clk) 采样\n/* 时钟\n   @(negedge clk) */\n" + _DIRECT
        d = "候选断言\n" + fenced(module(body))
        out = preflight.review(d)
        self.assertEqual(out["issues"], [dict(line=7, kind="clock_unverified")])
        self.assertEqual(out["conflicts"], 0)
        self.assertIn("答卷 L7", preflight.hint(out))
        self.assertNotIn("rst_n", preflight.hint(out))
        self.assertFalse(preflight.review(d.replace(_DIRECT, _CLOCKED)))
        adjacent = preflight.review(module(_CLOCKED + "\n" + _DIRECT))
        self.assertEqual(adjacent["issues"][0]["line"], 3)
        self.assertTrue(preflight.review(module(_DIRECT.replace("|=>", "|->"))))
        self.assertTrue(preflight.review(module(_DIRECT[:-1] + ' else $error("@(posedge clk)");')))

    def test_defaults_procedural_and_named_properties(self):
        for body in (
            _CLOCKED, _CLOCKED.replace("@(negedge clk)", "@cb"),
            "always @(posedge clk) " + _DIRECT,
            "always_ff @(posedge clk) begin\n" + _DIRECT + "\nend",
            "initial begin @(negedge clk);\n" + _DIRECT + "\nend",
            "default clocking cb @(posedge clk); endclocking\n" + _DIRECT,
            _DIRECT + "\ndefault clocking cb;",
            "property p; @(posedge clk) a |=> b; endproperty\nassert property (p);",
            "assert property (disable iff (!rst_n) named_p(a, b));",
            "assert property (pkg::check_foo |-> valid);",
            "assert (take && x);",
        ):
            self.assertFalse(preflight.review(fenced(module(body))), body)

    def test_generated_pair_and_corrected_sibling(self):
        out = preflight.review(fenced(module(_GEN)))
        self.assertEqual(out["issues"], [dict(kind="generate_end", line=8, generate_line=3,
                                               unmatched=1)])
        self.assertIn("endgenerate", preflight.hint(out))
        self.assertFalse(out["conflicts"])
        fixed = _GEN.replace("endgenerate", "  end : row\nendgenerate")
        self.assertFalse(preflight.review(fenced(module(fixed))))
        self.assertTrue(preflight.review(fenced(_GEN)))
        cover = _GEN.replace("assert property", "cover property")
        self.assertFalse(preflight.review(fenced(cover)))
        # Do not borrow a candidate from another sibling generate region.
        unrelated = fixed + "\ngenerate if (P) begin : spare wire w; endgenerate"
        self.assertFalse(preflight.review(fenced(module(unrelated))))

    def test_ignore_comments_literals_macros_and_fragments(self):
        for text in (
            "// " + _DIRECT, "/* " + _GEN + " */", 'string msg = "' + _DIRECT + '";',
            "`define CHECK " + _DIRECT, "`ifdef ALT\n" + _GEN + "\n`endif",
            "`include \"defaults.svh\"\n" + _DIRECT, "`MY_CLOCK " + _DIRECT,
            "... " + _DIRECT, "… " + _DIRECT, _DIRECT[:-1], _DIRECT.replace("(!rst_n)", "(!rst_n"),
            _GEN.replace("endgenerate", ""),
        ):
            self.assertFalse(preflight.review(fenced(module(text))), text)
        for draft in (
            fenced(_DIRECT), _DIRECT, fenced("begin " + _DIRECT + " end"),
            fenced("module missing;\n" + _DIRECT), fenced(_GEN.split("\n", 1)[1]),
            "反例：\n" + fenced(module(_DIRECT)), "不推荐：\n" + fenced(_GEN),
            "~~~python\n" + module(_DIRECT) + "\n~~~", "~~~sv\n" + module(_DIRECT),
        ):
            self.assertFalse(preflight.review(draft), draft)
        # Fake block closers in diagnostics and comments cannot repair the missing end.
        broken = _GEN.replace("end : col", 'end : col // end\n  string msg = "end";')
        self.assertTrue(preflight.review(fenced(module(broken))))
        fixed = _GEN.replace("endgenerate", 'end /* begin */\nendgenerate')
        self.assertFalse(preflight.review(fenced(module(fixed))))

    def test_bounded_advisory_and_safe_hint(self):
        d = (fenced(module(_DIRECT)) + "\n") * 30 + fenced(_GEN)
        out = preflight.review(d)
        self.assertEqual((out["risks"], out["repeated"]), (31, 29))
        self.assertEqual(len(out["issues"]), 2)
        self.assertIn("endgenerate", preflight.hint(out))
        self.assertFalse(preflight.review(" " * 32768 + d))
        self.assertFalse(preflight.review(fenced(module("x;" * 2048 + _DIRECT))))
        self.assertFalse(preflight.hint(dict(issues=[dict(line="SENTINEL", kind="generate_end")])))

    @patch("assertion_compile.review", return_value={"status": "unavailable"})
    def test_mcp_and_stop_keep_advisory_separate(self, _compiler):
        # A structural suspicion alone must stay advisory when the optional
        # compiler is unavailable. See test_compile_review45 for the real diagnostic.
        draft = fenced(module(_DIRECT + "\n" + _GEN))
        for brief in (False, True):
            out = test_submission31.Submission().ask(draft=draft, brief=brief)
            self.assertEqual(out["status"], "review_required")
            self.assertEqual(out["assertion_preflight"]["risks"], 2)
            self.assertFalse(out["submission"]["conflicts"])
            self.assertIn("采样事件", str(out["submission"]["actions"]))
            self.assertIn("endgenerate", str(out["submission"]["actions"]))
        result = test_edge_handoffs37.LocalEdges().run_audit(
            draft, "ps=10 OBS scope=q clock=clk sample=pre x=1")
        self.assertEqual(result["conflicts"], 0)
        for retry in (True, False):
            response = answer_audit._hook(result, retry, True, remaining=0)
            self.assertNotIn("decision", response)
            self.assertIn("采样事件", response["systemMessage"])
            self.assertIn("endgenerate", response["systemMessage"])
            self.assertNotIn("rst_n", response["systemMessage"])
