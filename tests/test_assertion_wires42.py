"""A proposed local reference must be checked from its own driver and sampling edge."""

import unittest
from unittest import mock

import assertion_candidates as candidates
import assertion_context
import assertion_syntax
import final_review
import revision_guard


_SUM = "{32'd0, length} + "
_BAD = _SUM + "$signed(words[2][63:32])"
_GOOD = _SUM + "{{32{words[2][63]}},words[2][63:32]}"
_PROP = "assert property (@(posedge clk) take |-> actual == expected);"
_SAMPLE = {"take": 1, "length": "32'd20", "words[2]": "64'hfffffff900000000",
           "actual": "64'd13"}


def _fence(prefix, prop=_PROP):
    return "~~~sv\n" + prefix + "\n" + prop + "\n~~~"


def _draft(expr=_BAD, prop=_PROP):
    return _fence("wire [63:0] expected = " + expr + ";", prop)


def _review(text, **args):
    args["draft"] = text
    out = {}
    final_review.check(args, out, [], [], "ns")
    final_review.summarize(args, out)
    return out


class LocalWireTest(unittest.TestCase):
    def test_negative_sample_and_synthetic_only(self):
        out = _review(_draft(), healthy=_SAMPLE)
        item, = out["candidates"]["items"]
        self.assertEqual(item["line"], 3)
        self.assertEqual(item["local_wires"], ["expected"])
        self.assertEqual(item["healthy"], "violated")
        self.assertEqual(out["semantics"]["status"], "counterexample")
        self.assertIn("zero-extend", out["semantics"]["warnings"][0])
        self.assertEqual(out["status"], "contradicted")
        for args in ({}, {"healthy": {**_SAMPLE, "words[2]": "64'h700000000",
                                      "actual": "64'd27"}}):
            out = _review(_draft(), **args)
            item, = out["candidates"]["items"]
            self.assertEqual(item["status"], "risk")
            self.assertEqual(item["scenario"], "negative_offset")
            self.assertEqual(item["healthy"], "satisfied" if args else "not_supplied")
            self.assertEqual(out["status"], "review_required")
            self.assertNotIn("expected", out["examples"]["examples"][0]["sample"]["pre"])

    def test_explicit_extension_and_source_binding(self):
        for expr in (_GOOD, _SUM + "64'($signed(words[2][63:32]))"):
            out = _review(_draft(expr), healthy=_SAMPLE,
                          assertion=dict(line=1, operator="|->", property_text=_PROP))
            self.assertEqual(out["semantics"]["binding"], "same_text")
            self.assertEqual(out["semantics"]["healthy"], "satisfied")
            self.assertFalse(out["semantics"]["warnings"])
            self.assertEqual(out["candidates"]["risks"], 0)
            self.assertEqual(out["examples"]["status"], "no_witness")

    def test_typed_boundary_preserves_assignment_before_comparison(self):
        # Without a destination cast the 16-bit comparison would retain the carry.
        for prefix, actual in [
            ("wire [7:0] expected = 8'd255 + 8'd1;", "16'd0"),
            ("wire [15:0] expected = 8'd255 + 8'd1;", "16'd256"),
            ("wire [7:0] expected = 8'shff;", "16'sh00ff"),
            ("wire signed [7:0] expected = 8'hff;", "16'shffff"),
        ]:
            with self.subTest(prefix=prefix):
                out = _review(_fence(prefix), healthy=dict(take=1, actual=actual))
                self.assertEqual(out["semantics"]["healthy"], "satisfied")

    def test_revision_identity_includes_driver_and_type_but_not_format(self):
        def compare(before, after):
            reports = [dict(candidates=candidates.review(d)) for d in (before, after)]
            delta = revision_guard.compare(*reports, {}, {}, [])
            return delta["added_candidates"], delta["removed_candidates"]

        separate = _fence("wire [63:0] expected;\nassign expected = /* ok */ " + _GOOD + ";",
                          "a0: " + _PROP)
        self.assertEqual(compare(_draft(_GOOD), separate), (0, 0))
        self.assertEqual(compare(_draft(_GOOD), _draft()), (1, 1))
        self.assertEqual(compare(_draft(), _draft().replace("wire [", "wire signed [")), (1, 1))
        extra = "wire [7:0] unused = 8'h11;\n"
        self.assertEqual(compare(_draft(), _draft().replace("wire", extra + "wire")), (0, 0))

    def test_same_edge_candidates_bind_only_their_own_drivers(self):
        def pair(expr):
            prefix = "wire [63:0] expected = " + _GOOD + ";\nwire [63:0] alt = " + expr + ";"
            return _fence(prefix, "left: " + _PROP + "\nright: " + _PROP.replace("expected", "alt"))

        out = _review(pair(_BAD), healthy=_SAMPLE)
        left, right = out["candidates"]["items"]
        self.assertEqual((left["line"], right["line"]), (4, 5))
        self.assertEqual((left["healthy"], right["healthy"]), ("satisfied", "violated"))
        self.assertEqual(out["candidates"]["conflicts"], 1)
        fixed = candidates.review(pair(_GOOD))
        self.assertEqual(left["sha256"], fixed["items"][0]["sha256"])
        self.assertNotEqual(right["sha256"], fixed["items"][1]["sha256"])
        changed = revision_guard.compare(out, dict(candidates=fixed), {}, {}, [])
        self.assertEqual((changed["added_candidates"], changed["removed_candidates"]), (1, 1))
        extra = pair(_BAD)
        for name in ("expected", "alt"):
            extra = extra.replace(f"== {name});", f'== {name}) else $error("value=%h", actual);')
        with_print = candidates.review(extra, dict(healthy=_SAMPLE))
        self.assertEqual([i["sha256"] for i in with_print["items"]],
                         [left["sha256"], right["sha256"]])
        self.assertEqual(with_print["conflicts"], 1)
        ambiguous = _review(pair(_BAD), healthy={**_SAMPLE, "expected": "64'd13"},
                            assertion=dict(line=1, operator="|->", property_text=_PROP))
        self.assertEqual(ambiguous["semantics"]["healthy"], "unknown")

    def test_feedback_is_scoped_and_never_repeats_source(self):
        text = _draft().replace("expected", "untrusted_token")
        report = dict(candidates=candidates.review(text))
        stop = final_review.stop_decision(report, True, True, remaining=0)
        self.assertEqual(stop["decision"], "block")
        self.assertIn("负偏移候选反例", stop["reason"])
        self.assertIn("L3", stop["reason"])
        self.assertNotIn("untrusted_token", stop["reason"])
        final = final_review.stop_decision(report, False, True)
        self.assertNotIn("decision", final)
        self.assertIn("负偏移候选反例", final["systemMessage"])
        for draft in (_draft(_GOOD), "错误写法：\n" + _draft()):
            clean = dict(candidates=candidates.review(draft))
            self.assertFalse(final_review.feedback(clean))

    def test_injected_value_never_certifies_itself(self):
        for healthy in (dict(take=1, actual=13, expected=13), {**_SAMPLE, "expected": "64'd13"}):
            for args in ({}, {"assertion": dict(line=1, operator="|->", property_text=_PROP)}):
                out = _review(_draft(), healthy=healthy, **args)
                self.assertEqual(out["semantics"]["healthy"], "unknown")
                self.assertEqual(out["candidates"]["items"][0]["healthy"], "unknown")
                self.assertIn("derived", out["semantics"]["reason"])
                self.assertEqual(out["candidates"]["risks"], 1)
                self.assertNotIn("supplied_result", out["examples"])

    def test_sampling_phase_and_reset(self):
        sample = {"pre": {"take": 1, "a": "8'd4", "rst": 0},
                  "next": {"actual": "8'd4", "a": "8'd5", "rst": 0}}
        prop = "@(posedge clk) disable iff (rst) take |=> actual == "
        for term, expected in (("$past(expected)", "satisfied"), ("expected", "violated")):
            draft = _fence("wire [7:0] expected = a;", prop + term)
            self.assertEqual(_review(draft, healthy=sample)["semantics"]["healthy"], expected)
            held = {**sample, "next": {**sample["next"], "rst": 1}}
            self.assertEqual(_review(draft, healthy=held)["semantics"]["healthy"], "disabled")
            mismatch = _review(draft, healthy=sample, scope=dict(active="take", clock="other"))
            self.assertEqual(mismatch["semantics"]["healthy"], "unknown")

    def test_unsupported_scope_and_limits_are_not_evidence(self):
        base = "wire [63:0] expected"
        driver = base + " = length;"
        for prefix in (base + ";", driver + " assign expected = 1;", driver + driver,
                       driver + " assign expected[0] = 1;", "if (ok) " + driver,
                       driver + " wire [0:0] harmless = 1'b0, expected = 1'b1;",
                       base + " = sel ? a : b;", base + " = (sel ? a : b);",
                       base + " = expected + 1;",
                       "wire [63:0] mid = length;" + base + " = mid;",
                       "wire [127:64] expected = length;", "wire [W:0] expected = length;",
                       "wire [256:0] expected = length;", "wire expected = length;",
                       "wire [63:0] expected = $past(length);", "assign expected = length;",
                       "module a; " + driver + "endmodule module b; ", "unit u0(); unit u1();" + driver,
                       base + " = " + "length+" * 97 + "length;"):
            with self.subTest(prefix=prefix[:90]):
                out = _review(_fence(prefix), healthy={**_SAMPLE, "expected": "64'd13"})
                self.assertEqual(out["candidates"]["checked"], 0)
                self.assertEqual(out["candidates"]["items"][0]["healthy"], "unknown")
                self.assertEqual(out["semantics"]["healthy"], "unknown")
                self.assertEqual(out["status"], "review_required")
        oversized = candidates.review(_fence(driver + " " * 4097))
        self.assertEqual(oversized["checked"], 0)

    def test_named_reference_and_multiline_source_coordinates(self):
        prop = "property p;\n@(posedge clk) take |-> actual == expected;\nendproperty"
        draft = _draft(_BAD.replace("+", "+\n"), prop + "\ncheck_p: assert property (p);")
        item, = candidates.review(draft, {"healthy": _SAMPLE})["items"]
        self.assertEqual((item["line"], item["healthy"]), (4, "violated"))
        (line, text, reason), = candidates._extract(draft)
        self.assertEqual((line, text.count("\n"), reason), (4, 2, ""))
        self.assertNotIn("expected", text)

    def test_diagnostic_is_never_a_sampled_operand_or_a_revision(self):
        base = ("label0: assert property (@(posedge clk) disable iff (!rst_n) "
                "(take && valid) |-> (actual == expected))")
        original = candidates.review(_draft(_BAD, base + ";"))["items"][0]
        for name in ("$error(", "$info(", "$display(", "$warning(", "$fatal(1, "):
            action = (name + '"actual=%h words=%0d signed delta=%0d",\n'
                      "    actual, print_only, $signed(words[2][63:32]), expected);")
            text = base + " else " + action
            self.assertEqual(assertion_syntax.parse(text), assertion_syntax.parse(base + ";"))
            draft = _draft(_BAD, text)
            out = _review(draft, healthy={**_SAMPLE, "rst_n": 1, "valid": 1})
            item, = out["candidates"]["items"]
            self.assertEqual(item["sha256"], original["sha256"])
            self.assertEqual((item["healthy"], item["scenario"]), ("violated", "negative_offset"))
            self.assertEqual(out["semantics"]["healthy"], "violated")
            self.assertNotIn("print_only", str(out))
            (line, expression, reason), = candidates._extract(draft)
            self.assertEqual((line, expression.count("\n"), reason), (3, 1, ""))
            self.assertNotIn("print_only", expression)

    def test_action_blocks_calls_and_side_effects_are_not_ignored(self):
        for action in ('begin $error("bad"); end', '$error("bad", func(a));',
                       '$error("bad", $signed(func(a)));', '$error("bad", ++i);',
                       '$error("bad", expected = 0);', '$error("bad"); expected = 0;',
                       '$warning("bad", $past(a));', '$fwrite(fd, "bad");',
                       '$error("bad"' + ", a" * 17 + ");"):
            text = _PROP[:-1] + " else " + action
            with self.subTest(action=action):
                with self.assertRaises(ValueError):
                    assertion_syntax.parse(text)
                out = _review(_draft(_BAD, text), healthy=_SAMPLE)
                self.assertEqual(out["candidates"]["items"][0]["healthy"], "unknown")
                self.assertEqual(out["semantics"]["healthy"], "unknown")

    def test_fence_scope_shadow_and_missing_operands(self):
        draft = _draft() + "\n" + _draft(_GOOD)
        out = _review(draft, healthy=_SAMPLE)
        self.assertEqual([i["healthy"] for i in out["candidates"]["items"]],
                         ["violated", "satisfied"])
        self.assertEqual(out["semantics"]["healthy"], "unknown")
        missing = _review(_draft(), healthy=dict(take=1, actual="64'd13"))
        self.assertEqual(missing["semantics"]["healthy"], "unknown")
        self.assertIn("pre.words[2]", missing["inputs"]["missing"])
        ambiguous = _review(_draft(), healthy=_SAMPLE, module="unresolved")
        self.assertEqual(ambiguous["semantics"]["healthy"], "unknown")
        self.assertEqual(ambiguous["candidates"]["checked"], 0)
        with mock.patch.object(assertion_context, "_resolve", return_value={
            "text": "module m; wire [63:0] expected; endmodule", "file": "m.sv",
        }):
            out = _review(_draft(), healthy=_SAMPLE, module="m")
            self.assertEqual(out["semantics"]["healthy"], "unknown")
            self.assertEqual(out["candidates"]["checked"], 0)
