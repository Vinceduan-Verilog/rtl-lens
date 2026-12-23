"""Source-bound diagnostics and conservative checks for a missing generate wrapper."""

import json
import subprocess
import unittest
from unittest.mock import patch

import assertion_compile as compiler
import compile_review
import final_review
import test_assertion_compile45 as fixtures


_DUT = """module target(input ck,en, input [1:0] q);
// 取样
generate
  for (genvar i=0; i<2; ++i) begin : rows
    for (genvar j=0; j<2; ++j) begin : cols
      wire sample = q[i] & q[j];
    end
  end
endgenerate
endmodule"""
_LOOP = "assert property (@(posedge ck) en |=> q[i] && q[j] && q[i] && q[j]);"
_LOCAL = """property hold;
  logic saved;
  @(posedge ck) (en, saved = q) |=> q == saved;
endproperty
assert property (hold)
  else $error("INERT_SENTINEL %d", /* 动作 */ saved);"""


class Boundaries(unittest.TestCase):
    def test_untrusted_reports_cannot_supply_stop_text(self):
        entry = dict(where="draft", line=4, column=6, code="UndeclaredIdentifier",
                     message="INERT_SENTINEL", identifier="FORGED", severity="error",
                     scope="property_local_action")
        for values in ({}, {"line": True}, {"code": "INERT_SENTINEL"}, {"code": []},
                       {"code": "UndeclaredIdentifier\nFORGED"}, {"where": "source"}):
            result = dict(status="failed", diagnostics=[dict(entry, **values)])
            text = final_review.feedback(dict(compilation=result), remaining=0)
            self.assertIn("静态编译", text)
            for term in ("FORGED", "INERT_SENTINEL", "局部变量"):
                self.assertNotIn(term, text)
        result = dict(status="failed", diagnostics=[])
        self.assertIn("修正静态编译错误", final_review.feedback(dict(compilation=result)))

    def test_worker_coordinates_must_match_the_entire_candidate_token(self):
        source = fixtures._CHECK.replace("en", "missing_flag")
        col = source.index("missing_flag") + 1
        entry = dict(where="property_text", line=1, column=col, code="TypoIdentifier",
                     message="INERT_SENTINEL", identifier="missing_flag", severity="error")
        for changed in (dict(line=2), dict(column=True), dict(column=2 ** 80),
                        dict(where="draft"), dict(identifier="missing"),
                        dict(identifier="flag", column=col + 8), dict(identifier="FORGED")):
            fake = dict(status="failed", checked=1, diagnostics=[dict(entry, **changed)])
            with patch("importlib.util.find_spec", return_value=True), patch.object(
                    compiler, "_run", return_value=fake):
                result = compiler.review(dict(property_text=source))
            self.assertNotIn("identifier", result["diagnostics"][0])
            self.assertNotIn("INERT_SENTINEL", compiler.hint(result))

    def test_source_change_clears_scope_claim(self):
        report = dict(status="failed", binding_scope_only=True, binding_scope_analyzed=1,
                      diagnostics=[{"line": 3}])
        compile_review._uncertain(report, "changed")
        self.assertFalse(report.get("binding_scope_only"))
        self.assertNotIn("binding_scope_analyzed", report)
        self.assertFalse(compiler.hint(report))

    def test_interrupted_probe_keeps_only_a_completed_initial_failure(self):
        payload = dict(blocks=[{}])
        failure = dict(status="failed", mode="indexed", checked=1,
                       diagnostics=[dict(line=2, severity="error", code="UndeclaredIdentifier")])

        def checkpoint(result):
            return b"failed:" + json.dumps(result).encode("ascii") + b"\n"

        primary = checkpoint(failure)
        interrupted = primary + b'{"status":"passed"}'
        self.assertIsNone(compiler._decode(interrupted, payload, interrupted=False))
        for exit_event in (subprocess.TimeoutExpired([], 3, output=interrupted),
                           subprocess.CompletedProcess([], 1, interrupted)):
            with patch("subprocess.run", side_effect=[exit_event]) as run:
                self.assertEqual(compiler._run(payload), failure)
                run.assert_called_once()
        for raw in (primary[:-1], primary + b" " * 16384, b'{"status":"failed"}',
                    checkpoint(dict(failure, binding_scope_only=True)),
                    checkpoint(dict(failure, status="passed"))):
            timeout = subprocess.TimeoutExpired([], 3, output=raw)
            with patch("subprocess.run", side_effect=timeout):
                self.assertEqual(compiler._run(payload)["status"], "inconclusive")


@unittest.skipUnless(fixtures._installed(), "requires optional pyslang 11")
class SourceBoundDiagnostics(unittest.TestCase):
    def test_action_uses_local_variable_and_original_utf8_coordinates(self):
        draft = "检查答卷\r\n" + fixtures._fence(_LOCAL).replace("\n", "\r\n")
        result = compiler.review(dict(module="target", draft=draft),
                                 prepared=(dict(text=fixtures._SOURCE), {}))
        self.assertEqual(result["status"], "failed", result)
        item = result["diagnostics"][0]
        self.assertEqual((item["line"], item["column"], item["identifier"], item["scope"]),
                         (8, draft.splitlines()[7].index("saved") + 1, "saved",
                          "property_local_action"))
        self.assertFalse(result.get("binding_scope_only"))
        for retry, key in ((True, "reason"), (False, "systemMessage")):
            reply = final_review.stop_decision(dict(compilation=result), retry, True, remaining=0)
            text = reply[key]
            self.assertEqual(text.count("「saved」"), 1)
            for term in ("L8", "动作块", "property 局部变量", "属性内"):
                self.assertIn(term, text)
            for term in ("$error", "INERT_SENTINEL", "目标模块", "核实采样时钟"):
                self.assertNotIn(term, text)
        # Replayed, user-editable JSON has no trusted origin.
        self.assertNotIn("saved", compiler.hint(json.loads(json.dumps(result))))
        fixed = _LOCAL.replace('"INERT_SENTINEL %d", /* 动作 */ saved', '"failed"')
        self.assertEqual(fixtures._indexed(fixed)["status"], "passed")

    def test_unrelated_property_or_expression_never_claims_a_local_action(self):
        original = "assert property (hold)"
        unrelated = _LOCAL.replace(original, "assert property (@(posedge ck) en |=> q)")
        other = _LOCAL.replace(original, "property alt; @(posedge ck) en |=> q; endproperty\n"
                               "assert property (alt)")
        for prop in (unrelated, other, _LOCAL.replace("saved);", "saved_other);")):
            result = fixtures._indexed(prop)
            self.assertEqual(result["status"], "failed", result)
            self.assertNotIn("局部变量", compiler.hint(result))
            self.assertNotIn("scope", result["diagnostics"][0])

    def test_suggested_spelling_escaped_and_overlong_names_never_reach_stop(self):
        source = fixtures._SOURCE.replace("en,", "enable_flag,")
        prop = fixtures._CHECK.replace("en", "enable_flg")
        result = fixtures._indexed(prop, source)
        self.assertEqual(result["diagnostics"][0]["code"], "TypoIdentifier")
        text = compiler.hint(result)
        self.assertIn("「enable_flg」", text)
        self.assertNotIn("enable_flag", text)
        for token in ("\\INERT_SENTINEL ", "INERT_SENTINEL$rest", "INERT_SENTINEL" + "a"*40):
            result = fixtures._indexed(fixtures._CHECK.replace("en", token))
            self.assertEqual(result["status"], "failed", result)
            self.assertNotIn("identifier", result["diagnostics"][0])
            self.assertNotIn("INERT_SENTINEL", compiler.hint(result))

    def test_only_unique_active_loops_pass_the_secondary_binding_before_clipping(self):
        result = fixtures._indexed(_LOOP, _DUT)
        self.assertEqual((result["status"], result["analyzed"], result["checked"]),
                         ("failed", 1, 1), result)
        self.assertTrue(result.get("binding_scope_only"), result)
        self.assertFalse(result["simulated"])
        self.assertEqual(result["diagnostics_omitted"], 1)
        self.assertEqual([d["identifier"] for d in result["diagnostics"]], ["i", "j", "i"])
        self.assertTrue(all(d["scope"] == "generate_index" for d in result["diagnostics"]))
        text = compiler.hint(result)
        for term in ("模块末", "generate", "外层循环"):
            self.assertIn(term, text)
        self.assertNotIn("RTL 未声明", text)

    def test_action_can_block_initial_analysis_but_every_trial_site_must_be_analyzed(self):
        prop = 'assert property (@(posedge ck) en |=> q[i] && q[j]) else $error("%d,%d", i, j);'
        result = fixtures._indexed(prop, _DUT)
        self.assertEqual((result["status"], result["analyzed"]), ("failed", 0), result)
        self.assertTrue(result.get("binding_scope_only"), result)
        self.assertEqual(result["binding_scope_analyzed"], 1)
        hidden = fixtures._indexed(prop + "\nif (0) begin:g " + _LOOP + " end", _DUT)
        self.assertEqual(hidden["assertions"], 2, hidden)
        self.assertFalse(hidden.get("binding_scope_only"), hidden)
        self.assertNotIn("binding_scope_analyzed", hidden)

    def test_explicit_loop_path_must_match_the_real_order_and_labels(self):
        source = _DUT.replace("endgenerate",
                              "for(genvar i=0;i<2;++i) begin:g end endgenerate")
        for path in ("rows[i].cols[j]", "g[i].cols[j]", "cols[j].rows[i]",
                     "rows[i].typo[j]", "rows[i]", "rows[i].cols[i]", "rows[0].cols[j]"):
            result = fixtures._indexed("// generate: " + path + "\n" + _LOOP, source)
            self.assertEqual(result["status"], "failed", result)
            self.assertEqual(bool(result.get("binding_scope_only")), path == "rows[i].cols[j]", result)

    def test_one_explicit_markdown_loop_path_only_on_the_attached_fence(self):
        source = _DUT.replace("endgenerate",
                              "for(genvar i=0;i<2;++i) begin:g end endgenerate")
        one = "In \x60rows(i)\x60/\x60cols(j)\x60"
        for pre in (one, one + " or " + one, one + "\nunrelated", one + "/\x60other(k)\x60"):
            draft = pre + "\n\n" + fixtures._fence(_LOOP)
            result = compiler.review(dict(module="target", draft=draft),
                                     prepared=(dict(text=source), {}))
            self.assertEqual(result["status"], "failed", result)
            self.assertEqual(bool(result.get("binding_scope_only")), pre == one, result)

    def test_warning_at_alternate_site_cannot_downgrade_primary_failure(self):
        import review_time
        prop = "assert property (@(posedge ck) (q == 2'(i)) |=> q[j]);"
        result = fixtures._indexed(prop, _DUT)
        self.assertEqual(result["status"], "failed", result)
        self.assertEqual(result.get("binding_scope_analyzed"), 1, result)
        self.assertIn("SignCompare", result["binding_scope_warnings"]["codes"])
        self.assertFalse(result.get("binding_scope_only"))
        self.assertTrue(review_time._decisive(dict(compilation=result)))
        self.assertIn("编译警告", compiler.hint(result))
        compile_review._uncertain(result, "changed")
        self.assertFalse(any(key.startswith("binding_scope_") for key in result))

    def test_no_downgrade_for_hidden_errors_missing_context_or_failed_probe(self):
        duplicate = _DUT.replace("endgenerate", "for(genvar i=0;i<2;++i) begin:g end endgenerate")
        other = _DUT.replace("module target", "module other") + "\n" + fixtures._SOURCE
        disabled = _DUT.replace("i<2", "i<0")
        extra = _LOOP.replace("&& q[j]);", "&& q[missing]);")
        limit = _LOOP.replace("q[i] && q[j] && q[i] && q[j]", " && ".join(["q[i]"]*34))
        for prop, source in (
            (_LOOP, duplicate), (_LOOP, other), (_LOOP, disabled), (extra, _DUT),
            (limit, _DUT), (_LOOP.replace("q[j]", "q[j+10]"), _DUT),
            (_LOOP, "`ifndef ALT\n" + _DUT + "\n`endif"),
        ):
            result = fixtures._indexed(prop, source)
            self.assertNotEqual(result["status"], "passed", result)
            self.assertFalse(result.get("binding_scope_only"), result)
            self.assertNotIn("编译通过", compiler.hint(result))
        incomplete = fixtures._indexed(_LOOP, _DUT, dependencies_complete=False)
        self.assertEqual(incomplete["status"], "inconclusive", incomplete)
        self.assertFalse(compiler.hint(incomplete))
        draft = fixtures._fence(_LOOP) + "\n~~~sv\n" + fixtures._CHECK
        omitted = compiler.review(dict(module="target", draft=draft),
                                  prepared=(dict(text=_DUT), {}))
        self.assertEqual(omitted["omitted"], 1)
        self.assertFalse(omitted.get("binding_scope_only"))
        self.assertNotIn("编译通过", compiler.hint(omitted))
