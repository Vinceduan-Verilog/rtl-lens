"""Check a value choice at its enclosing width, with explicit negative controls."""

import unittest

import assertion_semantics as sem
import assertion_syntax


class TypedChoices(unittest.TestCase):
    def test_stable_data_from_a_different_slot_is_not_a_stable_selection(self):
        pre = {"fire": 1, "pick": 1, "a": "1'b1", "b": "1'b0", "slots[1]": "4'd7", "slots[0]": "4'd4"}
        after = {"pick": 0, "a": "1'b1", "b": "1'b0", "slots[1]": "4'd6", "slots[0]": "4'd7"}
        for value in ("(pick ? slots[a] : slots[b])", "(pick ? slots[1] : slots[0])",
                      "slots[(pick ? a : b)]"):
            expr = "fire |=> $stable(" + value + ")"
            out = sem.review(expr, {"pre": pre, "next": after})
            self.assertEqual(out["healthy"], "satisfied")
            self.assertEqual(out["index_check"], dict(
                status="changed", prior="pre.slots[1]", current="next.slots[0]"))
        out = sem.review("fire |=> $stable((pick ? slots[a] : slots[b]))",
                         {"pre": pre, "next": dict(after, b="1'b1")})
        self.assertEqual(out["healthy"], "violated")
        self.assertEqual(out["index_check"]["status"], "same")

    def test_selected_signed_value_uses_both_arms_and_parent_type(self):
        values = {"take": 2, "delta": "8'shff"}
        for other, out, expected in (
            ("16'sd0", "16'shffff", "satisfied"),
            ("16'sd0", "16'sh00ff", "violated"),
            ("16'd0", "16'h00ff", "satisfied"),
            ("16'd0", "16'hffff", "violated"),
            ("8'sd0", "16'h00ff", "satisfied"),
            ("8'sd0", "16'hffff", "violated"),
        ):
            with self.subTest(other=other, out=out):
                prop = "1 |-> out == (take ? delta : " + other + ")"
                self.assertEqual(sem.review(prop, dict(values, out=out))["healthy"], expected)

    def test_widen_before_mixing_and_keep_condition_self_determined(self):
        values = {"a": "4'd15", "d": "8'shff", "base": "16'd40", "want": "16'd39"}
        prop = "1 |-> want == base + (a + 4'd1 ? 8'sd0 : d)"
        # 4-bit 15 + 1 in the selector is zero. Widen only the negative operand.
        self.assertEqual(sem.review(prop, values)["healthy"], "violated")
        wide = prop.replace(": d", ": 16'(d)")
        self.assertEqual(sem.review(wide, values)["healthy"], "satisfied")
        self.assertEqual(sem.review(wide, dict(values, a="4'd14"))["healthy"], "violated")

    def test_conditional_boundaries_and_incomplete_history(self):
        prop = "valid |=> (sel ? (mode ? data[3:0] : 4'hf) : 4'd2) == 4'h3"
        samples = dict(pre=dict(valid=1), next=dict(sel=1, mode=1, data="8'h83"))
        self.assertEqual(sem.review(prop, samples)["healthy"], "satisfied")
        for expr in ("$past($past(valid))", "absent"):
            # A missing selector cannot be replaced by either arm.
            text = prop.replace("sel", expr)
            self.assertEqual(sem.review(text, samples)["healthy"], "unknown")
        for bad in ("sel ? addr : tag", "(sel ? a)", "(sel ? a : )",
                    "(a == 4'b1? b : c)", "(take ? x : effect(y))",
                    "(take ? x : y ? z : w)", "(take ? x : y) && "+ "(" * 22 + "b" + ")" * 22):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                assertion_syntax.parse("valid |=> " + bad)
        for bad in ("disable iff ((take ? a : b)) valid |=> ack",
                    "(take ? a : b) |-> ack", "assert property (valid |-> ack) else run();"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                assertion_syntax.parse(bad)

    def test_no_truncation_at_a_conditional_before_wider_comparison(self):
        expr = "(take ? 4'hf + 4'd1 : 4'd0)"
        inputs = {"take": 1}
        for rhs, result in (("5'd16", "satisfied"), ("4'd0", "satisfied"), ("5'd0", "violated")):
            prop = "1 |-> " + expr + " == " + rhs
            self.assertEqual(sem.review(prop, inputs)["healthy"], result)
        self.assertEqual(sem.review("1 |-> {1'b0," + expr + "} == 5'd16", inputs)["healthy"],
                         "violated")
