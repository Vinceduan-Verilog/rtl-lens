"""Public review, Stop and offline CLI checks using an indexed DUT and an independent child."""

import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

import answer_audit
import assertion_compile
import compile_review
import evidence
import protocol
import test_assertion_compile45 as compiler
import test_source_windows45 as projects


_HOME = Path(__file__).resolve().parents[1]
_ROOT = """module pipeline(input logic clk, take, output logic q);
  helper stage(.clock(clk),.data(take),.result(q));
endmodule
"""
_CHILD = """module helper(input logic clock, data, output logic result);
  always_ff @(posedge clock) result <= data;
endmodule
"""
_PROP = "assert property (@(posedge clk) take |=> q);"
_BARE = "assert property (take |=> q);"
_STANDALONE = "module standalone(input clk,take,q);\n%s\nendmodule"


def draft(prop):
    return "断言模块 pipeline\n~~~sv\n" + prop + "\n~~~"


class Setup(unittest.TestCase):
    build = projects.SourceBundles.build

    def setUp(self):
        self.build({"pipe.sv": _ROOT, "child.sv": _CHILD}, "full")
        self.db = self.root / "sample.db"
        self.log = self.root / "sim.log"
        self.log.write_bytes(b"ns=1 TAKE scope=pipeline clock=clk sample=pre take=1 q=0\n")
        protocol.attach(self.r, self.log)

    def ask(self, prop, brief=True):
        args = {"answer_review": dict(module="pipeline", draft=draft(prop), brief=brief)}
        out = protocol.invoke(self.r, "transaction_chain", args)
        self.assertLessEqual(len(protocol.encode(out).encode()), protocol.MAX_BYTES)
        return out

    def cli(self, code, *args, minimal=False):
        result = subprocess.run(
            [sys.executable, "-IB", *(["-S"] if minimal else []), str(_HOME / "lens.py"),
             "compile-sva", *args],
            input=code.encode(), capture_output=True, cwd=self.root, timeout=20,
        )
        self.assertFalse(result.stderr, result.stderr)
        return result.returncode, json.loads(result.stdout)


class Limits(Setup):
    def test_isolated_index_context_and_dependencies(self):
        unit = compile_review._sources(self.r, "pipeline")
        self.assertEqual(unit["text"], _ROOT)
        self.assertTrue(unit["dependencies_complete"])
        self.assertEqual(unit["dependencies"], [_CHILD])
        with patch.object(compile_review, "_MAX_FILES", 1):
            unit = compile_review._sources(self.r, "pipeline")
            self.assertFalse(unit["dependencies_complete"])
            self.assertEqual(unit["dependencies"], [])

    def test_unavailable_is_not_a_compiler_pass(self):
        with patch("assertion_compile.importlib.util.find_spec", return_value=None):
            report = self.ask(_PROP)
        self.assertEqual(report["status"], "review_required")
        self.assertEqual(report["compilation"]["status"], "unavailable")
        self.assertFalse(report["compilation"]["simulated"])
        rc, body = self.cli(_STANDALONE % _PROP, minimal=True)
        self.assertEqual((rc, body["status"]), (2, "unavailable"))

    def test_no_binding_from_examples_and_conflicting_headings(self):
        for text in ("~~~sv\n// SVA module pipeline\n" + _PROP + "\n~~~",
                     "断言模块 `pipeline\n" + _PROP, "SVA module pipeline`\n" + _PROP,
                     "SVA module helper\n" + draft(_PROP),
                     "断言模块 pipeline.sv\n" + _PROP):
            with patch.object(compile_review, "_from_index") as run:
                compile_review.audit(text, self.db)
                run.assert_not_called()

    def test_reject_same_size_same_time_dependency_replacement(self):
        path = self.root / "child.sv"
        orig = path.stat()
        path.write_bytes(_CHILD.replace("data;", "1'b0;").encode())
        self.assertEqual(orig.st_size, path.stat().st_size)
        os.utime(path, ns=(orig.st_atime_ns, orig.st_mtime_ns))
        self.assertRaises(ValueError, compile_review._sources, self.r, "pipeline")
        self.assertNotEqual(self.ask(_PROP)["compilation"]["status"], "passed")

    def test_target_argument_and_visible_label_must_agree(self):
        for text in ("断言模块 queue\n" + draft(_PROP), draft(_PROP).replace("pipeline", "queue")):
            r = compile_review.check({"module": "pipeline", "draft": text}, self.r)
            self.assertEqual((r["status"], r["checked"]), ("inconclusive", 0))
            self.assertIn("Conflicting", r["reason"])

    def test_change_during_compilation_invalidates_positive_and_negative_diagnostics(self):
        child = self.root / "child.sv"
        def worker(*args, **kwargs):
            st = child.stat()
            child.write_bytes(_CHILD.replace("data;", "1'b0;").encode())
            os.utime(child, ns=(st.st_atime_ns, st.st_mtime_ns))
            return dict(status=status, mode="indexed", checked=1,
                        diagnostics=[{"severity": "error", "code": "WrongLine"}])

        for status in ("passed", "failed"):
            st = child.stat()
            child.write_bytes(_CHILD.encode())
            os.utime(child, ns=(st.st_atime_ns, st.st_mtime_ns))
            with patch.object(assertion_compile, "review", side_effect=worker):
                result = compile_review.check(dict(module="pipeline", draft=draft(_PROP)), self.r)
                self.assertEqual(result["status"], "inconclusive")
                self.assertIn("changed during compilation", result["reason"])
                self.assertFalse(result["diagnostics"])


@unittest.skipUnless(compiler._installed(), "requires optional pyslang 11")
class IndexedCompiler(Setup):
    def test_pass_bound_to_full_module_without_claiming_simulation(self):
        out = self.ask(_PROP)
        c = out["compilation"]
        self.assertEqual((c["status"], c["mode"], c["source_files"]), ("passed", "indexed", 2), c)
        self.assertFalse(c["simulated"])
        self.assertEqual(out["status"], "review_required")
        c = self.ask(_STANDALONE % _PROP)["compilation"]
        self.assertEqual(c["mode"], "module")
        self.assertIn("independent", c["binding"])
        self.assertNotIn("source_files", c)

    def test_diagnostic_triggers_one_revision_even_without_numeric_conflicts(self):
        out = self.ask(_BARE)
        self.assertEqual(out["compilation"]["status"], "failed")
        self.assertIn("compilation", out["submission"]["conflicts"])
        self.assertEqual(out["status"], "contradicted")
        result = answer_audit.audit(draft(_BARE), evidence.Source(self.log), checker_db=self.db)
        self.assertEqual(result["conflicts"], 0)
        self.assertEqual(result["compilation"]["status"], "failed")
        block = answer_audit._hook(result, True, True, remaining=0)
        self.assertEqual(block["decision"], "block")
        self.assertIn("AssertionNoClock", block["reason"])
        self.assertNotIn(_BARE, block["reason"])
        warning = answer_audit._hook(result, False, True)
        self.assertNotIn("decision", warning)
        self.assertEqual(warning["systemMessage"].count("采样事件"), 1)

    def test_preflight_risk_and_real_parse_failure_are_distinct(self):
        from test_assertion_preflight import _GEN, _DIRECT, module

        out = self.ask(module(_DIRECT + "\n" + _GEN), brief=False)
        self.assertEqual(out["assertion_preflight"]["risks"], 2)
        self.assertIn("compilation", out["submission"]["conflicts"])
        self.assertEqual(out["compilation"]["status"], "failed")

    def test_cli_bind_and_actual_symbol_error(self):
        bind = ("--db", str(self.db), "--module", "pipeline")
        rc, body = self.cli(_PROP, *bind)
        self.assertEqual((rc, body["status"]), (0, "passed"), body)
        rc, body = self.cli(_PROP.replace("take", "missing_enable"), *bind)
        self.assertEqual((rc, body["status"]), (1, "failed"), body)
        self.assertTrue(body["diagnostics"])
        rc, body = self.cli(_PROP)
        self.assertEqual((rc, body["status"]), (2, "inconclusive"), body)
        rc, body = self.cli(_STANDALONE % _PROP, "--db", str(self.db), "--module", "absent")
        self.assertEqual((rc, body["status"]), (2, "inconclusive"), body)
        self.assertEqual(body["standalone_status"], "passed")

    def test_additional_unchecked_block_cannot_inherit_success(self):
        other = _PROP.replace("take", "wrong_select")
        for extra in ("\n~~~sv\n" + other, "\n备选 " + chr(96) + other + chr(96)):
            report = compile_review.audit(draft(_PROP) + extra, self.db)
            self.assertEqual((report["status"], report["checked"], report["omitted"]),
                             ("inconclusive", 1, 1), report)
        report = compile_review.audit(draft(_PROP) + "\n反例：\n~~~sv\n" + other + "\n~~~", self.db)
        self.assertEqual((report["status"], report["blocks"]), ("passed", 1))
