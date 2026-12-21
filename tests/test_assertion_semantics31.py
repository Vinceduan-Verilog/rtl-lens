"""Out-of-band healthy samples. A positive result is local to one attempt."""

import unittest

from assertion_semantics import review, validate


class SemanticsTests(unittest.TestCase):
    def test_narrow_signed_extension(self):
        bad = "en |-> out == {16'd0,base} + $signed(params[3][31:16])"
        good = "en |-> out == {16'd0,base} + {{16{params[3][31]}},params[3][31:16]}"
        legal = {"en": 1, "base": "16'd4", "params[3]": "32'hfffd_0032", "out": "32'd1"}
        self.assertEqual(review(bad)["status"], "risk")
        result = review(bad, legal)
        self.assertEqual(result["status"], "counterexample")
        self.assertIn("zero-extend", result["warnings"][0])
        self.assertEqual(review(good, legal)["status"], "consistent_on_sample")
        self.assertFalse(review(good)["warnings"])
        wrong = dict(legal, out="32'h10001")
        self.assertEqual(review(bad, wrong)["healthy"], "satisfied")
        self.assertEqual(review(good, wrong)["healthy"], "violated")

    def test_explicit_cast(self):
        data = {"x": "8'hfc", "base": "16'd10", "addr": "16'd6"}
        good = "1 |-> addr == base + 16'($signed(x))"
        self.assertEqual(review(good, data)["status"], "consistent_on_sample")
        wrong = "1 |-> addr == base + $signed(16'(x))"
        self.assertEqual(review(wrong, data)["status"], "counterexample")

    def test_width_context(self):
        # The LHS or size cast can preserve carry before comparing.
        for expr in ("8'd128 + 8'd128", "16'(8'd128 + 8'd128)"):
            r = review("ok |-> 16'd256 == " + expr, {"ok": 1})
            self.assertEqual(r["healthy"], "satisfied")
        r = review("ok |-> 8'd0 == 8'd128 + 8'd128", {"ok": 1})
        self.assertEqual(r["healthy"], "satisfied")
        r = review("ok |-> 8'd256 == 0", {"ok": 1})
        self.assertEqual(r["status"], "risk")
        self.assertIn("truncate", r["warnings"][0])

    def test_negation_passes_width_to_nested_arithmetic(self):
        for expr, expected in (
            ("16'hff00 == -(8'd128 + 8'd128)", "satisfied"),
            ("16'd0 == -(8'd128 + 8'd128)", "violated"),
            ("16'd1 == -(-8'd1)", "satisfied"),
            ("16'(-(8'd128 + 8'd128)) == 16'hff00", "satisfied"),
            ("16'd0 == -$unsigned(8'd128 + 8'd128)", "satisfied"),
            ("16'd0 == -{8'(8'd128 + 8'd128)}", "satisfied"),
        ):
            with self.subTest(expr=expr):
                self.assertEqual(review("ok |-> " + expr, {"ok": 1})["healthy"], expected)

    def test_boolean_vs_arithmetic_width(self):
        self.assertEqual(review("1 |-> a == b + 1", {"a": 5, "b": 4})["healthy"], "satisfied")
        self.assertEqual(review("1 |-> a == b + c", {"a": 0, "b": 1, "c": 1})["healthy"],
                         "unknown")
        self.assertEqual(review("1 |-> a == '0", {"a": 0})["healthy"], "satisfied")
        # Raw unsigned magnitudes do not establish a sign bit.
        self.assertEqual(review("1 |-> $signed(a) < 0", {"a": 128})["healthy"], "unknown")
        self.assertEqual(review("1 |-> $signed(a) < 0", {"a": "8'd128"})["healthy"], "satisfied")

    def test_health_is_not_inferred_from_shared_index(self):
        expr = "(go && active[i]) |-> allowed[i]"
        self.assertEqual(review(expr)["status"], "risk")
        legal = dict(go=1, active="0x6", i=1, allowed="0b100")
        self.assertEqual(review(expr, legal)["status"], "counterexample")
        self.assertEqual(review(expr, dict(legal, i=2))["healthy"], "satisfied")
        self.assertEqual(review(expr, dict(legal, i=3))["healthy"], "vacuous")
        self.assertEqual(review(expr, dict(legal, i=2, allowed="1'b1"))["healthy"], "unknown")
        self.assertFalse(review("valid && firing[i] |-> eligible[j]")["warnings"])

    def test_vacuous_and_disabled(self):
        expr = "assert property (@(posedge clk) disable iff (!nrst) en |=> $stable(q));"
        before = {"en": 1, "nrst": 1, "q": 4}
        after = {"nrst": 1, "q": 5}
        for pre, nxt, outcome in [
            (before, after, "violated"), (before, dict(after, q=4), "satisfied"),
            (dict(before, nrst=0), after, "disabled"),
            (before, dict(after, nrst=0), "disabled"),
            (before, {"q": 4}, "unknown"), (dict(before, en=0), after, "vacuous"),
        ]:
            result = review(expr, {"pre": pre, "next": nxt})
            self.assertEqual(result["healthy"], outcome)
            if outcome != "satisfied":
                self.assertNotEqual(result["status"], "consistent_on_sample")

    def test_prior_sample_and_current_sample(self):
        expr = "property check_q; @(negedge c) fire |-> q == $past(q) + 1; endproperty"
        pre = {"q": 7, "fire": 1}
        self.assertEqual(review(expr, pre)["healthy"], "unknown")
        for old, verdict in [(6, "satisfied"), (7, "violated")]:
            result = review(expr, {"pre": pre, "past": {"q": old}, "next": {"q": 8}})
            self.assertEqual(result["healthy"], verdict)

    def test_wrappers_and_matching_reference(self):
        wrapped = "property legal; ((go || start) |-> (fire)); endproperty"
        sample = {"go": 1, "start": 0, "fire": 1}
        for expr in [wrapped, wrapped + " ok: assert property (legal);",
                     "ok: assert property ((go || start) |-> fire);"]:
            self.assertEqual(review(expr, sample)["healthy"], "satisfied")
        for text in ["assert property (different);", "ok: assert property (legal) else act();"]:
            self.assertEqual(review(wrapped + " " + text, sample)["healthy"], "unknown")

    def test_same_edge_tautology(self):
        self.assertEqual(review("go && ready |-> ready")["status"], "risk")
        for expr in ("go || ready |-> ready", "go && ready |=> ready"):
            self.assertFalse(review(expr)["warnings"])

    def test_read_before_write(self):
        expr = "take && !clear |=> q == $past(q) + $past(16'(size[id]))"
        ex = {"pre": {"take": 1, "clear": 0, "q": "16'd3", "size[3]": "8'd9", "id": 3},
              "next": {"q": "16'd12", "id": 0, "size[0]": "8'd2"}}
        self.assertEqual(review(expr, ex)["healthy"], "satisfied")
        ex["next"]["q"] = "16'd5"
        self.assertEqual(review(expr, ex)["healthy"], "violated")

    def test_unknown_is_not_a_pass(self):
        body = "en |-> flag"
        sample = {"en": 1, "flag": 1}
        malformed = [body + " // another", body + " |=> other", "en |-> ##2 flag",
                     body + " == 4'b01xz", body + " == 3'b8", body + " == 256'hx",
                     body + " == '1", body + " == 3.0", body + "++", body + "; junk",
                     "en |-> $unknown(flag)", body + " == " + "9"*1000,
                     "en |-> {1000000{flag}}", "en |-> flag[257:0]",
                     "en |-> flag[bad:0]", "en |-> " + "!"*100 + "flag",
                     "en |-> q" + "+1"*100, "", None]
        for s in malformed:
            with self.subTest(s=s):
                out = review(s, sample)
                self.assertEqual(out["healthy"], "unknown")
                self.assertEqual(out["status"], "unknown")

    def test_invalid_observations(self):
        for obj in (None, {}, [], {"pre": {}}, {"pre": {"q": 1}, "other": {"q": 0}},
                    {"pre": {"q": "8'd1"}, "next": {"q": "16'd1"}},
                    {"pre": {"q": "8'd1"}, "next": {"q": "8'sd1"}},
                    {"q": "8'd256"}, {"q": "4'b100x"}, {"q": "8'd-1"}, {"q": "0x"},
                    {"q": True}, {"q": 1 << 53}, {"q": "257'b0"}, {"q": "1"*259},
                    {"q": 1, "q[0]": 0}, {"q[-1]": 1}, {"q\n": 1},
                    {"q"+str(i): 1 for i in range(33)}):
            with self.subTest(obj=obj):
                with self.assertRaises(ValueError):
                    validate(obj)
        validate({"pre": {"q[3]": "256'h" + "f"*64, "flag": 0}, "next": {"flag": 1}})
