"""Mixed-width arithmetic probes are conditional and reproducible on the original AST."""

import unittest

import assertion_candidates
import assertion_declarations
import assertion_examples
import assertion_semantics
import assertion_wires


_SOURCE = """
module m;
  logic fire;
  logic [15:0] q, w;
  logic signed [15:0] q_s;
  logic [7:0] base, raw;
  logic signed [7:0] a, d;
  localparam logic [7:0] N = 8'd4;
endmodule
"""
_DECLS = assertion_declarations.scan(_SOURCE)


class MixedWidthTest(unittest.TestCase):
    def probe(self, expression, status="candidate", *, declarations=_DECLS):
        prop = "fire |-> " + expression
        result = assertion_examples.review(prop, declarations=declarations)
        self.assertEqual(result["status"], status, result)
        self.assertTrue(result["synthetic"])
        self.assertNotIn("supplied_result", result)
        self.assertLessEqual(result["tried"], 12)
        example, = result["examples"]
        outcome = "violated" if status == "candidate" else "satisfied"
        self.assertEqual(example["result"], outcome)
        self.assertEqual(assertion_semantics.review(prop, example["sample"])["healthy"], outcome)
        return example

    def test_unsigned_context_reaches_equal_width_sum(self):
        for rhs in ("base + d", "d + base", "base - d", "a + d"):
            with self.subTest(rhs=rhs):
                prop = "q == " + rhs
                example = self.probe(prop)
                self.assertEqual(example["kind"], "negative_offset")
                replay = assertion_semantics.review("fire |-> " + prop, example["sample"])
                self.assertIn("zero-extend", " ".join(replay["warnings"]))
        self.probe("q_s == a + d", "no_witness")
        self.probe("q == $unsigned(16'(a + d))", "no_witness")

    def test_negative_field_and_unsigned_ordering(self):
        values = {"fire": 1, "d": "8'shff", "base": "8'd2"}
        prop = "fire |-> d < base"
        result = assertion_semantics.review(prop, values)
        self.assertEqual(result["healthy"], "violated")
        self.assertIn("unsigned", " ".join(result["warnings"]))
        for safe in ({**values, "d": "8'sd1"}, {**values, "base": "8'sd2"}):
            self.assertEqual(assertion_semantics.review(prop, safe)["warnings"], [])

    def test_context_preserves_a_positive_signed_carry(self):
        prop = "fire |-> q == a + d"
        values = {"fire": 1, "a": "8'sd127", "d": "8'sd1", "q": "16'd128"}
        self.assertEqual(assertion_semantics.review(prop, values)["status"], "consistent_on_sample")
        values.update(a="8'shff", q="16'd1")
        result = assertion_semantics.review("fire |-> q == -a", values)
        self.assertEqual(result["healthy"], "violated")
        self.assertIn("zero-extend", " ".join(result["warnings"]))

    def test_cast_order_and_truncation(self):
        bad = "q == base + $signed(16'(raw))"
        sample = self.probe(bad)["sample"]
        warnings = assertion_semantics.review("fire |-> " + bad, sample)["warnings"]
        self.assertIn("before $signed", " ".join(warnings))
        safe = "q == base + 16'($signed(raw))"
        self.assertEqual(assertion_semantics.review("fire |-> " + safe, sample)["warnings"], [])
        example = self.probe("q == base + 16'(4'($signed(raw)))")
        # -1 survives a 4-bit truncation. The second boundary exposes the loss.
        self.assertEqual(example["sample"]["pre"]["raw"], "8'h80")

    def test_signed_sources_need_independent_extremes(self):
        for rhs in ("a + 16'(4'(d))", "a - 16'(4'(d))", "16'(4'(a)) - d"):
            with self.subTest(rhs=rhs):
                example = self.probe("q_s == " + rhs)
                self.assertEqual(example["kind"], "negative_offset")
        self.probe("q_s == a - d", "no_witness")

    def test_explicit_extension_and_positive_count(self):
        for rhs in ("base + {{8{raw[7]}},raw}", "base + 16'($signed(raw))",
                    "$signed({1'b0,base}) + 16'($signed(raw))",
                    "$signed(16'(base)) + 16'($signed(raw))",
                    "16'($signed(raw)) + $signed(16'(base))"):
            with self.subTest(rhs=rhs):
                self.probe("q == " + rhs, "no_witness")

    def test_unknown_destination_cannot_split_a_widened_sum(self):
        result = self.probe("q == base + 16'($signed(raw))", "no_witness", declarations=None)
        self.assertEqual(result["sample"]["pre"]["q"], "16'h1")

    def test_packed_fields_and_overlaps(self):
        example = self.probe("q == w[7:0] + $signed(w[15:8])")
        self.assertEqual(example["sample"]["pre"]["w"], "16'hff02")
        self.probe("q == w[7:0] + {{8{w[15]}},w[15:8]}", "no_witness")
        for rhs in ("w[7:0] + $signed(w[14:7])", "w + $signed(w[15:8])", "q + d"):
            with self.subTest(rhs=rhs):
                r = assertion_examples.review("fire |-> q == " + rhs, declarations=_DECLS)
                self.assertEqual(r["status"], "unsupported")

    def test_separate_history_and_missing_history(self):
        prop = "q == $past(a) + a"
        sample = self.probe(prop)["sample"]
        self.assertEqual(sample["past"]["a"], "8'sh2")
        self.assertEqual(sample["pre"]["a"], "8'shff")
        result = assertion_semantics.review("fire |-> " + prop, sample["pre"])
        self.assertEqual(result["healthy"], "unknown")
        earlier = "fire |-> q == $past($past(a)) + d"
        self.assertFalse(assertion_examples.review(earlier, declarations=_DECLS)["examples"])

    def test_constants_and_subtraction(self):
        for rhs, result in (("N + $signed(raw)", 3), ("16'd4 + d", 3), ("4 - d", 5),
                            ("base + 8'shff", 1), ("base + $signed(-8'sd1)", 1)):
            with self.subTest(rhs=rhs):
                sample = self.probe("q == " + rhs)["sample"]["pre"]
                self.assertEqual(sample["q"], f"16'h{result:x}")
                if "N" in rhs:
                    self.assertEqual(sample["N"], "8'h4")
        self.probe("q == base + -8'sd1", "no_witness")

    def test_parameter_width_cannot_be_invented(self):
        code = _SOURCE.replace("module m;", "module m #(parameter W=8);")
        code = code.replace("[7:0] a, d", "[W-1:0] a, d")
        facts = assertion_declarations.scan(code)
        for prop in ("q == base + $signed(d)", "q == missing + $signed(raw)"):
            r = assertion_examples.review("fire |-> " + prop, declarations=facts)
            self.assertEqual(r["status"], "unsupported")
            self.assertFalse(r["examples"])

    def test_no_attribution_to_an_unrelated_failure(self):
        prop = "fire |-> q == base + 16'($signed(raw)) && !fire"
        r = assertion_examples.review(prop, declarations=_DECLS)
        self.assertNotEqual(r["status"], "candidate")
        self.assertFalse(r["examples"])

    def test_assignment_width_and_carry(self):
        example = self.probe("q == $unsigned(8'(base+d))")
        self.assertEqual(example["kind"], "carry")
        self.assertEqual(example["sample"]["pre"]["q"], "16'h100")
        for width in (8, 16):
            draft = (
                f"~~~sv\nwire [{width-1}:0] expected = base + raw;\n"
                "assert property (@(posedge clk) fire |-> q == expected);\n~~~"
            )
            report = assertion_candidates.review(
                draft, prepared=({"text": _SOURCE, "file": "m.sv"}, _DECLS),
            )
            item, = report["items"]
            self.assertEqual(item["healthy"], "not_supplied")
            self.assertEqual(item.get("scenario"), "carry" if width == 8 else None)
            self.assertEqual(report["conflicts"], 0)

    def test_unsigned_element_can_feed_a_wider_signed_wire(self):
        prop = "assert property (@(posedge clk) fire |-> saved == 16'sd255);"
        binding = assertion_wires.resolve("wire signed [15:0] saved = words[i]; " + prop, prop)
        values = {"fire": 1, "i": 1, "words[1]": "8'hff"}
        result = assertion_semantics.review(binding.expression, values)
        self.assertEqual(result["status"], "consistent_on_sample")
        self.assertFalse(result["warnings"])

    def test_minimum_and_maximum_width(self):
        for n in (1, 255):
            code = f"module m; logic fire; logic [{n}:0] q; logic [{n-1}:0] base, raw; endmodule"
            decls = assertion_declarations.scan(code)
            self.probe("q == base + $signed(raw)", declarations=decls)
            self.probe(f"q == base + {n+1}'($signed(raw))", "no_witness", declarations=decls)


if __name__ == "__main__":
    unittest.main()
