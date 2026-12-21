"""Input completion must preserve the caller's legal sample and its edge."""

import unittest
from unittest.mock import patch

import assertion_declarations
from assertion_inputs import complete, declarations
from assertion_semantics import review


RTL = """
module packet #(parameter W=3) (input logic en, rst_n, output logic [7:0] d);
  // logic [7:0] state;
  typedef enum logic [2:0] { IDLE, RUN = 3'd4, DONE } state_t;
  state_t state;
  localparam logic [3:0] STOP=4'h9, WAITING=4'h3;
  logic signed [7:0] offset;
  logic [1:0][7:0] vec;
  logic [7:0] cells [3:0];
  function automatic logic f(input logic [7:0] en);
      logic [4:0] state;
      f = en[0];
  endfunction
endmodule
"""


class Completion(unittest.TestCase):
    def test_scoped_enum_and_signed_values(self):
        expr = "state == DONE && d == STOP |-> offset < 0"
        original = dict(state=5, d=9, offset="0x80")
        updated, info = complete(expr, original, RTL, "packet")
        self.assertEqual(info["status"], "complete")
        self.assertEqual(updated["pre"]["DONE"], "3'h5")
        self.assertEqual(updated["pre"]["STOP"], "4'h9")
        self.assertEqual(updated["pre"]["offset"], "8'sh80")
        self.assertEqual(original, dict(state=5, d=9, offset="0x80"))
        self.assertEqual(review(expr, updated)["healthy"], "satisfied")
        self.assertEqual(declarations(RTL)["en"], (1, False, None))

    def test_packed_select_and_unpacked_element(self):
        expr = "en |-> vec[i][3:0] == cells[i][3:0]"
        ex = {"en": 1, "i": 1, "vec": "0x1234", "cells[1]": 0x62}
        updated, info = complete(expr, ex, RTL)
        self.assertEqual(info["status"], "complete")
        self.assertNotIn("vec", updated["pre"])
        self.assertEqual(updated["pre"]["vec[1]"], "8'h12")
        self.assertEqual(review(expr, updated)["healthy"], "satisfied")
        ex["cells[1]"] = 0x64
        self.assertEqual(review(expr, complete(expr, ex, RTL)[0])["healthy"], "violated")
        del ex["cells[1]"]
        partial, info = complete(expr, ex, RTL)
        self.assertEqual(info["missing"], ["pre.cells[1]"])
        self.assertEqual(review(expr, partial)["healthy"], "unknown")
        ex["cells"] = 0x1234
        self.assertIsNone(complete(expr, ex, RTL)[0])

    def test_edge_specific_index_and_history(self):
        expr = "en |=> vec[i] == $past(vec[i])"
        ex = {"pre": {"en": 1, "i": 1, "vec": 0x1234}, "next": {"i": 0, "vec": 0x5612}}
        updated, _ = complete(expr, ex, RTL)
        self.assertEqual(updated["pre"]["vec[1]"], "8'h12")
        self.assertEqual(updated["next"]["vec[0]"], "8'h12")
        self.assertEqual(review(expr, updated)["healthy"], "satisfied")
        _, info = complete("$past(en) |=> $stable(d)", {"d": 3}, RTL)
        self.assertEqual(set(info["missing"]), {"past.en", "next.d"})
        _, info = complete("en |=> cells[i]", {"en": 1, "i": 1}, RTL)
        self.assertEqual(set(info["missing"]), {"next.i", "next.cells[?]"})

    def test_reset_must_be_explicit(self):
        expr = "disable iff (!rst_n) en |=> d"
        ex = dict(pre=dict(en=1), next=dict(d=1))
        sample, info = complete(expr, ex, RTL)
        self.assertEqual(info["missing"], ["pre.rst_n", "next.rst_n"])
        self.assertEqual(review(expr, sample)["healthy"], "unknown")
        sample, info = complete(expr, ex, RTL, assume_enabled=True)
        self.assertEqual(len(info["assumptions"]), 2)
        self.assertEqual(review(expr, sample)["healthy"], "satisfied")
        ex["next"]["rst_n"] = 0
        sample, info = complete(expr, ex, RTL, assume_enabled=True)
        self.assertEqual(len(info["assumptions"]), 1)
        self.assertEqual(review(expr, sample)["healthy"], "disabled")
        _, info = complete("disable iff (!rst_n || abort) en |-> d",
                           {"en": 1, "d": 1}, RTL, assume_enabled=True)
        self.assertEqual(info["assumptions"], [])
        self.assertTrue(info["missing"])

    def test_conflicts_and_unobserved_inputs(self):
        for expr, ex in [
            ("en |-> d", {"en": 1, "d": 256}),
            ("en |-> d", {"en": 1, "d": "9'h1"}),
            ("en |-> state == DONE", {"en": 1, "state": 1, "DONE": 1}),
            ("en |-> cells[i]", {"en": 1, "i": 4}),
            ("en |-> vec[i]", {"en": 1, "i": 2, "vec": 12}),
            ("en |=> ##2 d", {"en": 1}),
        ]:
            sample, info = complete(expr, ex, RTL)
            self.assertIsNone(sample)
            self.assertEqual(info["status"], "unknown")
            self.assertTrue(info["warnings"])
        sample, info = complete("state == IDLE |-> en", None, RTL)
        self.assertIsNone(sample)
        self.assertEqual(info["missing"], ["pre.state", "pre.en"])

    def test_ambiguous_and_truncated_declarations(self):
        self.assertEqual(declarations(RTL + RTL, "packet"), {})
        other = "module other; logic [15:0] d; endmodule"
        self.assertEqual(declarations(RTL + other), {})
        self.assertEqual(declarations(RTL + other, "other")["d"], (16, False, None))
        ambiguous = "module p; logic [3:0] d; logic [7:0] d; endmodule"
        self.assertNotIn("d", declarations(ambiguous))
        for text in (RTL + " " * 300000, RTL.split("endmodule")[0], RTL + other):
            ex = dict(en=1, d="8'h2")
            sample, info = complete("en |-> d == 2", ex, text)
            self.assertEqual(sample, {"pre": ex})
            self.assertTrue(info["warnings"])

    def test_no_elaboration_or_guessing(self):
        text = """module p;
        logic [W-1:0] data;
        logic [0:7] asc;
        logic [511:0] wide;
        localparam logic [7:0] BAD = 8'hxx;
        localparam logic [2:0] TOO_LARGE = 4'd8;
        typedef enum logic [1:0] { X=Q, Y } t;
        `ifdef MAYBE
        logic [7:0] cond;
        `endif
        endmodule"""
        self.assertEqual(declarations(text), {})
        body = " && ".join("sig" + str(i) for i in range(50)) + " |-> d"
        _, info = complete(body)
        self.assertEqual(len(info["missing"]), 12)
        self.assertEqual(info["missing_omitted"], 39)

    def test_unresolved_ansi_ports_do_not_fall_back_to_one_bit(self):
        text = """module mixed #(parameter W=8) (
           input logic [W-1:0] a, b,
           input unknown_t c, d,
           input logic [0:7] e, f,
           input logic [7:0][1:0][2:0] g, h,
           output logic [7:0] known,
           input scalar, ready
        ); endmodule"""
        self.assertEqual(declarations(text), {
            "known": (8, False, None), "scalar": (1, False, None), "ready": (1, False, None)
        })
        sample, _ = complete("ready |-> d == 42", {"ready": 1, "d": 42}, text)
        self.assertEqual(sample["pre"]["d"], 42)

    def test_preprocessor_alias_is_not_a_constant(self):
        text = """module mixed;
        logic [3:0] state;
        `ifdef MODE
          localparam logic [3:0] RUN = 4'h1;
        `else
          localparam logic [3:0] RUN = 4'h2;
        `endif
        endmodule"""
        scanned = assertion_declarations.scan(text)
        self.assertEqual(scanned[0], {"state": (4, False, None)})
        with patch("assertion_declarations.scan", side_effect=AssertionError):
            sample, info = complete("1 |-> state == RUN", {"state": 2}, scanned=scanned)
        self.assertEqual(info["missing"], ["pre.RUN"])
        self.assertEqual(sample, {"pre": {"state": "4'h2"}})

    def test_active_high_reset_with_sized_pre(self):
        text = "disable iff(rst) en |=> d"
        ex = {"pre": {"rst": "1'd0", "en": 1}, "next": {"d": 1}}
        sample, info = complete(text, ex, assume_enabled=True)
        self.assertEqual(sample["next"]["rst"], "1'h0")
        self.assertEqual(len(info["assumptions"]), 1)
        self.assertEqual(review(text, sample)["healthy"], "satisfied")

    def test_double_select_needs_explicit_element_without_a_layout(self):
        text = "en |-> array[i][3:0] == 4'd2"
        ex = {"en": 1, "i": 1, "array": "16'h1234"}
        result, info = complete(text, ex)
        self.assertEqual(info["missing"], ["pre.array[1]"])
        self.assertEqual(review(text, result)["healthy"], "unknown")
        layout = "module p; logic [15:0] array; endmodule"
        self.assertIsNone(complete(text, ex, layout)[0])

    def test_layout_cannot_be_inferred_from_the_sample_width(self):
        for decl, check, raw in [
            ("[1:0][W-1:0]", "vec[1] == 8'h12", "16'h1234"),
            ("[0:7]", "vec[0] == 1", "8'h80"),
            ("[15:8]", "vec[11:8] == 4'h4", "8'h34"),
            ("[0:7]", "vec[0:3] == 4'h8", "8'h80"),
            ("[1:0][W-1:0]", "vec[1][3:0] == 4'h2", "16'h1234"),
        ]:
            with self.subTest(decl=decl, check=check):
                rtl = f"module m #(parameter W=8)(input logic en); logic {decl} vec; endmodule"
                expr = "en |-> " + check
                ex = {"en": 1, "vec": raw}
                for kwargs in ({"source": rtl}, {"scanned": assertion_declarations.scan(rtl)}):
                    sample, info = complete(expr, ex, **kwargs)
                    self.assertIsNone(sample)
                    self.assertEqual(info["status"], "unknown")
                    self.assertEqual(info["unresolved_layout"], ["vec"])
                    self.assertIn("layout", info["warnings"][-1])
                _, info = complete(expr, None, rtl)
                self.assertEqual(info["unresolved_layout"], ["vec"])

    def test_known_module_with_zero_supported_declarations_is_still_scoped(self):
        rtl = "module m; logic [0:7] vec; endmodule"
        expr = "1 |-> vec[0] == 1"
        ex = {"vec": "8'h80"}
        self.assertIsNone(complete(expr, ex, rtl)[0])
        self.assertIsNone(complete(expr, ex, scanned=assertion_declarations.scan(rtl))[0])
        # With no complete module retain explicit, zero-based sample semantics.
        sample, _ = complete(expr, ex, rtl.split("endmodule")[0])
        self.assertEqual(sample["pre"], ex)
        sample, _ = complete(expr, {"vec[0]": "1'h1"}, rtl)
        self.assertEqual(review(expr, sample)["healthy"], "satisfied")
        sample, _ = complete("1 |-> vec[7:4] == 8", ex, rtl.replace("[0:7]", "[7:0]"))
        self.assertEqual(review("1 |-> vec[7:4] == 8", sample)["healthy"], "satisfied")

    def test_unknown_inner_layout_and_past_edge(self):
        rtl = "module m; logic [0:7] vec [0:1]; endmodule"
        ex = {"pre": {"vec[1]": "8'h80"}, "next": {"go": 1}}
        sample, info = complete("1 |=> $past(vec[1][0])", ex, rtl)
        self.assertIsNone(sample)
        self.assertEqual(info["unresolved_layout"], ["vec"])
        ex = {"past": {"vec": "8'h80"}, "pre": {"go": 1}}
        self.assertIsNone(complete("go |-> $past(vec[0])", ex, rtl)[0])

    def test_signing_alone_does_not_make_a_scalar_localparam(self):
        rtl = """module m(input logic en);
        localparam signed X = 1, Y = 2;
        localparam unsigned U = 8'h1;
        localparam logic signed A = 1;
        localparam signed [0:0] B = 1;
        localparam signed [7:0] C = 1;
        endmodule"""
        facts = declarations(rtl)
        for name in ("X", "Y", "U"):
            self.assertNotIn(name, facts)
        for name in ("A", "B"):
            self.assertEqual(facts[name], (1, True, 1))
        self.assertEqual(facts["C"], (8, True, 1))
        expr = "en |-> X > 0"
        sample, info = complete(expr, {"en": 1}, rtl)
        self.assertEqual(info["missing"], ["pre.X"])
        self.assertEqual(review(expr, sample)["healthy"], "unknown")
