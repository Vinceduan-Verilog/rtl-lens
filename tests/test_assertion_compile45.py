"""Optional native compiler acceptance, including checks syntax parsing alone would miss."""

import importlib.metadata
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import assertion_compile as compiler
import assertion_compiler as worker


_CHECK = "assert property (@(posedge ck) en |=> q);"
_BARE = "assert property (en |=> q);"
_SOURCE = "module target(input ck,en,q); endmodule"
_ARGS = dict(module="target", assertion={"property_text": _CHECK})


def _installed():
    try:
        return importlib.metadata.version("pyslang").split(".", 1)[0] == "11"
    except importlib.metadata.PackageNotFoundError:
        return False


def _fence(text):
    return "~~~sv\n" + text + "\n~~~"


def _module(body):
    return "module verifier(input ck,en,q);\n" + body + "\nendmodule : verifier"


def _indexed(text=_CHECK, source=_SOURCE, deps=(), **info):
    args = dict(module="target", assertion={"property_text": text})
    return compiler.review(args, prepared=(dict(text=source, dependencies=deps, **info), {}))


class CompilerBoundary(unittest.TestCase):
    def test_ignore_prose_negatives_and_quoted_text(self):
        for draft in (
            "Try " + _CHECK, "__" + _CHECK, "反例：\n" + _fence(_CHECK),
            _fence("// " + _CHECK), _fence("/* " + _CHECK + " */"),
            _fence('string s="' + _CHECK + '";'),
            _fence(_CHECK).replace("~~~sv", "~~~sh"), _fence("en |=> q"),
        ):
            self.assertFalse(compiler.review(dict(draft=draft)), draft)
        unclosed = compiler.review(dict(draft=_fence(_CHECK)[:-3]))
        self.assertEqual((unclosed["status"], unclosed["checked"], unclosed["omitted"]),
                         ("inconclusive", 0, 1))

    def test_matching_closed_candidate_does_not_hide_an_open_fence(self):
        clean = dict(property_text=_CHECK, draft=_fence(_CHECK))
        broken = dict(clean, draft=clean["draft"][:-3])
        self.assertEqual(compiler._select(clean)[0], 1)
        total, blocks = compiler._select(broken)
        self.assertEqual((total, len(blocks)), (2, 1))

    def test_unsupported_directive_cannot_select_a_file(self):
        for directive in (
            '\x60include "extra.svh"', "\x60define NAME x", "\x60pragma protect",
            "\x60ifdef NAME\n\x60include <bad.svh>\n\x60endif", "\x60ifnDef X",
            "\x60ifdef NAME // \x60other", "\x60line 1 \"other.svh\" 0",
        ):
            self.assertFalse(worker._safe(directive + "\n" + _CHECK))
        self.assertTrue(worker._safe(
            "\x60timescale 1ns / 1ps\n\x60default_nettype none\n\x60ifndef F\n"
            + _CHECK + "\n\x60elsif ALT\n\x60else\n\x60endif // local"
        ))

    def test_only_trusted_worker_receives_source_over_stdin(self):
        with patch("subprocess.run") as run, patch.dict(os.environ, {"EXTRA_MARKER": "unused"}):
            run.return_value = subprocess.CompletedProcess([], 0, b'{"status":"inconclusive"}')
            compiler._run(dict(example=_CHECK))
        cmd = run.call_args.args[0]
        opts = run.call_args.kwargs
        self.assertEqual(cmd[0], sys.executable)
        self.assertEqual(cmd[1], "-IB")
        self.assertEqual(Path(cmd[-1]), Path(worker.__file__).resolve())
        self.assertNotIn(_CHECK, cmd)
        self.assertFalse(opts.get("shell"))
        self.assertNotIn("EXTRA_MARKER", opts["env"])
        self.assertIn(_CHECK, opts["input"].decode())
        self.assertEqual(opts["timeout"], 3)

    def test_budget_is_shared_and_omitted_blocks_never_gain_credit(self):
        draft = "\n".join(_fence(f"p{i}: " + _CHECK) for i in range(6))
        success = dict(status="passed", checked=4, assertions=4, analyzed=4)
        with patch("importlib.util.find_spec", return_value=True), patch.object(
            compiler, "_run", return_value=success
        ) as run:
            result = compiler.review(dict(draft=draft))
            run.assert_called_once()
            self.assertEqual(len(run.call_args.args[0]["blocks"]), 4)
            self.assertEqual((result["blocks"], result["omitted"]), (6, 2))
            self.assertEqual(result["status"], "inconclusive")
        for text in ("//" + "字" * 6000 + "\n" + _CHECK,
                     _CHECK + "\0", _CHECK + " ...", (_module(_CHECK) + "\n") * 2):
            self.assertEqual(compiler.review(dict(property_text=text))["omitted"], 1)

    def test_parent_caps_total_bytes_and_dependency_count(self):
        with patch("importlib.util.find_spec", return_value=True), patch.object(
            compiler, "_run", return_value=dict(status="inconclusive")
        ) as run:
            for deps in (["a"] * 13, ["a" * (256 << 10)], ["字" * (100 << 10)]):
                _indexed(deps=deps)
                payload = run.call_args.args[0]
                self.assertFalse(payload["dependencies"])
                self.assertFalse(payload["source"])
                self.assertFalse(payload["complete"])

    def test_an_incomplete_compiler_report_cannot_pass(self):
        body = _CHECK + "\n" + _BARE
        success = dict(status="passed", checked=1, assertions=1, analyzed=1)
        with patch("importlib.util.find_spec", return_value=True), patch.object(
            compiler, "_run", return_value=success
        ):
            result = compiler.review(dict(property_text=body))
        self.assertEqual(result["status"], "inconclusive")
        self.assertFalse(compiler.hint(result))

    def test_no_dependency_or_failed_process_does_not_trigger_a_revision(self):
        with patch("importlib.util.find_spec", return_value=None), patch("subprocess.run") as run:
            missing = compiler.review(_ARGS)
            self.assertEqual(missing["status"], "unavailable")
            run.assert_not_called()
        self.assertFalse(compiler.hint(missing))
        failures = (
            OSError("local details"), subprocess.TimeoutExpired([], 3),
            subprocess.CompletedProcess([], 2, b''), subprocess.CompletedProcess([], 0, b'bad'),
            subprocess.CompletedProcess([], 0, b'{"status":"passed"}' + b' ' * 17000),
        )
        with patch("importlib.util.find_spec", return_value=True):
            for failure in failures:
                with patch("subprocess.run", side_effect=[failure]):
                    report = compiler.review(_ARGS)
                    self.assertEqual(report["status"], "inconclusive")
                    self.assertFalse(report["checked"])
                    self.assertFalse(compiler.hint(report))
                    self.assertNotIn("local details", str(report))

    def test_real_worker_without_site_packages(self):
        raw = subprocess.check_output(
            [sys.executable, "-IBS", str(compiler._WORKER)], input=b"{}", timeout=10
        )
        self.assertEqual(json.loads(raw)["status"], "unavailable")


@unittest.skipUnless(_installed(), "Optional pyslang 11 is not installed.")
class RealCompiler(unittest.TestCase):
    def test_named_direct_procedural_and_default_clocks(self):
        named = "property p; @(negedge ck) en |=> q; endproperty\nassert property(p);"
        draft = "\n".join(_fence(_module(body)) for body in (
            _CHECK, named, "always @(posedge ck) " + _BARE,
            "default clocking cb @(posedge ck); endclocking\n" + _BARE,
        ))
        result = compiler.review(dict(draft=draft))
        self.assertEqual(result["status"], "passed", result)
        self.assertEqual(result["compiler"].split(".")[0], "pyslang 11")
        self.assertEqual((result["mode"], result["blocks"], result["checked"]), ("module", 4, 4))
        self.assertEqual((result["assertions"], result["analyzed"]), (4, 4))
        self.assertFalse(result["simulated"])

    def test_missing_clock_in_second_block_and_unbound_fragment(self):
        draft = _fence(_module(_CHECK)) + "\n复核\n" + _fence(_module(_BARE))
        report = compiler.review(dict(draft=draft))
        issue = report["diagnostics"][0]
        self.assertEqual(report["status"], "failed", report)
        self.assertEqual((report["assertions"], report["analyzed"]), (2, 1))
        self.assertEqual((issue["where"], issue["line"], issue["code"]),
                         ("draft", 9, "AssertionNoClock"))
        self.assertIn("时钟", compiler.hint(report))
        loose = compiler.review(dict(property_text=_BARE))
        self.assertEqual(loose["mode"], "fragment")
        self.assertEqual(loose["status"], "inconclusive")
        self.assertEqual(loose["diagnostics"][0]["code"], "AssertionNoClock")
        self.assertFalse(compiler.hint(loose))

    def test_default_parameters_and_real_module_binding(self):
        source = (
            "module other; endmodule\n// 载荷\nmodule target #(parameter W=8) "
            "(input ck,en,input [1:0] idx);\nlogic [W-1:0] q [4];\n"
            "/* endmodule */ endmodule : target\n"
        )
        prop = "assert property (@(posedge ck) en |=> $stable(q[$past(idx)]));"
        good = _indexed(prop, source)
        self.assertEqual((good["mode"], good["status"]), ("indexed", "passed"), good)
        self.assertTrue(good["defaults"])
        bad = _indexed(prop.replace("idx", "idxx"), source)
        self.assertEqual(bad["status"], "failed", bad)
        self.assertIn(bad["diagnostics"][0]["code"], {"TypoIdentifier", "UndeclaredIdentifier"})
        self.assertIn("信号名", compiler.hint(bad))
        unknown = _indexed(prop, source.replace("module target", "module alt"))
        self.assertEqual(unknown["status"], "inconclusive")
        self.assertFalse(compiler.hint(unknown))

    def test_inactive_and_existing_assertions_cannot_supply_coverage(self):
        case = "generate if(0) begin:g " + _CHECK + " end endgenerate"
        source = _SOURCE.replace("endmodule", _CHECK + " endmodule")
        report = _indexed(case, source)
        self.assertEqual(report["status"], "inconclusive", report)
        self.assertEqual((report["assertions"], report["analyzed"]), (1, 0))
        loop = case.replace("if(0)", "for(genvar i=0;i<4;++i)")
        report = _indexed(loop, source)
        self.assertEqual(report["status"], "passed", report)
        self.assertEqual(report["analyzed"], 1)
        malformed = _indexed(loop.replace(" end endgenerate", " endgenerate"))
        self.assertEqual(malformed["status"], "failed", malformed)
        self.assertEqual(malformed["diagnostics"][0]["code"], "UnexpectedEndDelim")

    def test_independent_symbols_in_multiple_design_files(self):
        source = _SOURCE.replace("endmodule", "child u(); endmodule")
        child = "module child;logic ck,en,q;" + _CHECK + " endmodule"
        report = _indexed(source=source, deps=[child])
        self.assertEqual(report["status"], "passed", report)
        self.assertEqual(report["analyzed"], 1)
        dep = child.replace(_CHECK, _BARE)
        report = _indexed(source=source, deps=[dep])
        self.assertEqual(report["status"], "inconclusive", report)
        self.assertEqual(report["diagnostics"][0]["where"], "source")
        self.assertFalse(compiler.hint(report))
        for deps in ([child, child], [child, _SOURCE], ["\x60include \"file.svh\"\n" + child], []):
            self.assertEqual(_indexed(source=source, deps=deps)["status"], "inconclusive")
        incomplete = _indexed(source=source, deps=[child], dependencies_complete=False)
        self.assertEqual(incomplete["status"], "inconclusive")

    def test_preprocessor_limits_and_unselected_modules(self):
        wrapped = "\x60ifndef ALT\n" + _SOURCE + "\n\x60else\nmodule other;endmodule\n\x60endif\n"
        report = _indexed(source=wrapped)
        self.assertEqual(report["status"], "passed", report)
        self.assertTrue(report["conditional"])
        self.assertEqual(_indexed(source=wrapped.replace("ifndef", "ifdef"))["status"], "inconclusive")
        report = _indexed("\x60include \"other.svh\"\n" + _CHECK)
        self.assertEqual((report["status"], report["omitted"]), ("inconclusive", 1))
        self.assertFalse(compiler.hint(report))

    def test_no_silent_repair_or_reuse_of_a_different_property(self):
        args = dict(_ARGS, draft=_fence(_CHECK) + "\n" + _fence(_CHECK[:-1]))
        result = compiler.review(args, prepared=(dict(text=_SOURCE), {}))
        self.assertEqual((result["blocks"], result["checked"]), (2, 2))
        self.assertEqual(result["status"], "failed", result)
        issue = result["diagnostics"][0]
        self.assertEqual((issue["where"], issue["line"]), ("draft", 5))
        self.assertIn("L5", compiler.hint(result))
        args["draft"] = _fence(_CHECK.replace("q", "$past(q,0)"))
        bad = compiler.review(args, prepared=(dict(text=_SOURCE), {}))
        self.assertEqual(bad["status"], "failed")
        self.assertEqual(bad["diagnostics"][0]["code"], "PastNumTicksInvalid")

    def test_warnings_and_diagnostic_cap(self):
        report = _indexed(_CHECK.replace("q", "q[7]"))
        self.assertEqual(report["status"], "inconclusive", report)
        self.assertIn("IndexOOB", [d["code"] for d in report["diagnostics"]])
        self.assertFalse(compiler.hint(report))
        report = _indexed(_CHECK.replace("q", "x && y && z && a && b"))
        self.assertEqual(report["status"], "failed")
        self.assertEqual(len(report["diagnostics"]), 3)
        self.assertGreater(report["diagnostics_omitted"], 0)

    def test_compile_does_not_simulate_design_actions(self):
        with tempfile.TemporaryDirectory() as folder:
            flag = Path(folder) / "action.txt"
            body = 'integer fd;\ninitial fd = $fopen("' + flag.as_posix() + '", "w");\n'
            result = compiler.review(dict(property_text=_module(body + _CHECK)))
            self.assertEqual(result["status"], "passed", result)
            self.assertFalse(flag.exists())
            self.assertFalse(result["simulated"])
