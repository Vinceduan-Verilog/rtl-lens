"""Sparse caller-supplied array reads, including selector and data history."""

import itertools
import unittest

import assertion_declarations
import assertion_inputs
import assertion_semantics as sem
import assertion_syntax


_RTL = """module m(input logic fire, input logic bank, input logic [1:0] idx);
logic [7:0] cells [2][4];
endmodule"""
_CLOCK = "@(posedge clk) fire |=> "
_MOVING = _CLOCK + "$stable(cells[bank][idx])"
_HELD = _CLOCK + "cells[$past(bank)][$past(idx)] == $past(cells[bank][idx])"


def _sample(old_cell=5, new_cell=6):
    return {
        "pre": {"fire": 1, "bank": 0, "idx": 3, "cells[0][3]": 5},
        "next": {"bank": 1, "idx": 2, "cells[0][3]": old_cell, "cells[1][2]": new_cell},
    }


def _check(text, example, rtl=_RTL):
    sample, info = assertion_inputs.complete(text, example, rtl)
    return sem.review(text, sample), info


class SampledArrayTest(unittest.TestCase):
    def test_equal_data_can_hide_a_change_of_owner(self):
        # The original slot changed, but the newly selected one has the old value.
        example = _sample(old_cell=6, new_cell=5)
        report, info = _check(_MOVING, example)
        self.assertEqual(info["status"], "complete")
        self.assertEqual(report["healthy"], "satisfied")
        self.assertEqual(report["status"], "risk")
        self.assertEqual(report["index_check"], {
            "status": "changed", "prior": "pre.cells[0][3]", "current": "next.cells[1][2]",
        })
        held, _ = _check(_HELD, example)
        self.assertEqual(held["healthy"], "violated")
        self.assertNotIn("index_check", held)

    def test_real_trigger_reports_a_false_alarm_on_a_legal_switch(self):
        # The contract holds the granted cell only. The next grant is independent.
        bad, _ = _check(_MOVING, _sample())
        self.assertEqual((bad["healthy"], bad["status"]), ("violated", "counterexample"))
        good, _ = _check(_HELD, _sample())
        self.assertEqual(good["status"], "consistent_on_sample")
        self.assertNotIn("index_check", sem.review(_HELD))
        no_sample = sem.review(_MOVING)
        self.assertEqual(no_sample["index_check"]["status"], "unverified")
        self.assertEqual(no_sample["healthy"], "not_supplied")
        fixed = _sample()
        fixed["next"].update(bank=0, idx=3)
        result, _ = _check(_MOVING, fixed)
        self.assertEqual(result["index_check"]["status"], "same")

    def test_exhaustive_small_selector_pairs_and_independent_data(self):
        # Use a direct truth table. Substituting a held selector in $stable
        # or shifting only the data instead of the full $past operand must fail.
        cells = [(i, j) for i in range(2) for j in range(2)]
        for (i, j), (k, n), old, new in itertools.product(cells, cells, (0, 1), (0, 1)):
            first, last = f"cells[{i}][{j}]", f"cells[{k}][{n}]"
            pre = {"fire": 1, "bank": i, "idx": j, first: 1}
            after = {"bank": k, "idx": n, first: old, last: new}
            trace = {"pre": pre, "next": after}
            for text, expected in [(_MOVING, new), (_HELD, after[first])]:
                out = sem.review(text, trace)
                self.assertEqual(out["healthy"], "satisfied" if expected else "violated", trace)
                if text == _MOVING:
                    status = "same" if first == last else "changed"
                    self.assertEqual(out["index_check"]["status"], status, trace)

    def test_mixed_index_phases_and_missing_samples(self):
        text = _HELD.replace("[$past(idx)]", "[idx]")
        report, info = _check(text, _sample())
        self.assertEqual(info["missing"], ["next.cells[0][2]"])
        self.assertEqual(report["index_check"]["current"], "next.cells[0][2]")
        self.assertEqual(report["healthy"], "unknown")
        trace = _sample()
        del trace["next"]["idx"]
        report, info = _check(text, trace)
        self.assertEqual(info["missing"], ["next.idx", "next.cells[0][?]"])
        self.assertEqual(report["index_check"]["status"], "unverified")
        # The held form needs neither live selector at the consequent.
        trace["next"] = {"cells[0][3]": 5}
        report, info = _check(_HELD, trace)
        self.assertEqual((report["healthy"], info["status"]), ("satisfied", "complete"))

    def test_overlapped_and_nested_history_are_not_interchangeable(self):
        text = _HELD.replace("|=>", "|->")
        report, info = _check(text, _sample())
        self.assertEqual(report["healthy"], "unknown")
        self.assertEqual(info["missing"], [
            "past.bank", "past.idx", "pre.cells[?][?]", "past.cells[?][?]",
        ])
        trace = _sample()
        trace["past"] = {"bank": 1, "idx": 2, "cells[1][2]": 7}
        trace["pre"]["cells[1][2]"] = 7
        report, _ = _check(text, trace)
        self.assertEqual(report["healthy"], "satisfied")
        nested = _CLOCK + "$past(cells[bank][$past(idx)]) == 8'd5"
        report, info = _check(nested, trace)
        self.assertEqual(info["missing"], ["pre.cells[0][2]"])
        self.assertEqual(report["healthy"], "unknown")
        self.assertEqual(_check(nested.replace("|=>", "|->"), trace)[1]["status"], "unknown")

    def test_past_selectors_do_not_shift_data_to_another_edge(self):
        trace = _sample(old_cell=6, new_cell=6)
        text = _CLOCK + "cells[bank][idx] == cells[$past(bank)][$past(idx)]"
        report, _ = _check(text, trace)
        self.assertEqual(report["healthy"], "satisfied")
        self.assertEqual(report["index_check"], {
            "status": "changed", "prior": "next.cells[0][3]", "current": "next.cells[1][2]",
        })

    def test_history_on_operands_of_a_selector_keeps_arithmetic_and_casts(self):
        rtl = "module m; logic [7:0] cells [4]; logic [1:0] i; endmodule"
        trace = {"pre": {"fire": 1, "i": 0}, "next": {"i": 1, "cells[0]": 7,
                                                        "cells[1]": 7, "cells[2]": 7}}
        for expr, old, new in (("i+1", 1, 2), ("2'(i)", 0, 1), ("2'(i+1)", 1, 2)):
            historical = expr.replace("i", "$past(i)")
            text = _CLOCK + f"cells[{expr}] == cells[{historical}]"
            report, _ = _check(text, trace, rtl)
            self.assertEqual(report["healthy"], "satisfied")
            self.assertEqual(report["index_check"], {
                "status": "changed", "prior": f"next.cells[{old}]", "current": f"next.cells[{new}]",
            })
            pinned = _CLOCK + f"cells[$past({expr})] == cells[{historical}]"
            self.assertNotIn("index_check", sem.review(pinned))
        for text in ("cells[i+1] == cells[$past(i)+2]", "cells[i] == cells[2'($past(i))]"):
            self.assertNotIn("index_check", sem.review(_CLOCK + text))

    def test_unread_packed_word_is_checked_and_cannot_fill_another_edge(self):
        rtl = "module m; logic [3:0][7:0] cells; endmodule"
        text = _CLOCK + "cells[i] == 8'd7"
        pre = {"fire": 1, "cells": "32'h07070706"}
        after = {"i": 1, "cells": "32'h01020708"}
        trace = {"pre": pre, "next": after}
        sample, info = assertion_inputs.complete(text, trace, rtl)
        self.assertEqual(info["unused_packed"], ["pre.cells"])
        self.assertEqual(sem.review(text, sample)["healthy"], "satisfied")
        self.assertEqual(sample["pre"], {"fire": 1})
        self.assertEqual(sample["next"]["cells[1]"], "8'h7")
        self.assertEqual(pre["cells"], "32'h07070706")
        bad = {"pre": dict(pre, cells="16'h0706"), "next": after}
        self.assertEqual(_check(text, bad, rtl)[1]["status"], "unknown")
        for next_row, missing in (({"i": 1}, "next.cells[1]"), ({"cells": after["cells"]}, "next.i")):
            out, info = _check(text, {"pre": dict(pre, i=1), "next": next_row}, rtl)
            self.assertIn(missing, info["missing"])
            self.assertEqual(out["healthy"], "unknown")
        only_data = {"pre": {"cells": pre["cells"]}, "next": after}
        sample, info = assertion_inputs.complete(text.replace("fire", "1"), only_data, rtl)
        self.assertEqual(sample["pre"], {"cells[0]": "8'h6"})
        self.assertNotIn("i", sample["pre"])

    def test_packed_replacement_respects_the_per_edge_limit(self):
        rtl = "module m; logic [3:0][7:0] cells; endmodule"
        trace = {"fire": 1, "cells": "32'h07070707", **{f"other{n}": 0 for n in range(30)}}
        text = "fire |-> cells[1] == 8'd7"
        self.assertEqual(_check(text, trace, rtl)[0]["healthy"], "satisfied")
        self.assertEqual(_check(text + " && cells[2]", trace, rtl)[1]["status"], "unknown")

    def test_vacuous_and_reset_attempts_are_not_counterexamples(self):
        trace = _sample()
        trace["pre"]["fire"] = 0
        report, _ = _check(_MOVING, trace)
        self.assertEqual(report["healthy"], "vacuous")
        self.assertNotIn("index_check", report)
        trace["pre"].update(fire=1, rst=0)
        trace["next"]["rst"] = 1
        report, _ = _check(_MOVING.replace("fire", "disable iff (rst) fire"), trace)
        self.assertEqual(report["healthy"], "disabled")
        self.assertNotIn("index_check", report)

    def test_nested_selector_uses_the_sampled_packed_lane(self):
        rtl = "module m; logic [1:0][1:0] ptr; logic [7:0] cells [2][4]; endmodule"
        text = "fire |-> cells[bank][ptr[bank]][3:0] == 4'd5"
        data = {"fire": 1, "bank": 1, "ptr": "4'b1010", "cells[1][2]": 0x95}
        sample, info = assertion_inputs.complete(text, data, rtl)
        self.assertEqual(info["status"], "complete")
        self.assertEqual(sample["pre"]["ptr[1]"], "2'h2")
        self.assertEqual(sem.review(text, sample)["healthy"], "satisfied")

    def test_two_dimensions_and_optional_packed_selection(self):
        for decl in ("[7:0] cells [2][4]", "[7:0] cells [1:0][2:5]", "[3:0][7:0] cells [0:1]"):
            rtl = _RTL.replace("[7:0] cells [2][4]", decl)
            for check in ("[3:0] == 4'd5", "[2]", "[$past(idx)] == 0"):
                trace = _sample()
                trace["past"] = {"idx": 1}
                report, info = _check("fire |-> cells[bank][idx]" + check, trace, rtl)
                self.assertEqual(info["status"], "complete", decl)
                self.assertEqual(report["healthy"], "satisfied", decl)
        signed = _RTL.replace("logic [7:0]", "logic signed [7:0]")
        trace = _sample()
        trace["pre"]["cells[0][3]"] = 0xFF
        self.assertEqual(_check("fire |-> cells[bank][idx] < 0", trace, signed)[0]["healthy"],
                         "satisfied")
        with self.assertRaises(ValueError):
            assertion_syntax.parse("fire |-> cells[i][j][k][0]")

    def test_shape_and_range_fail_closed(self):
        for change in ({"cells[0]": 5}, {"cells": 5}, {"cells[1][2]": "16'h5"},
                       {"cells[1][2]": "8'sh5"}, {"cells[0][3]": 256},
                       {"cells[1][4]": 5}, {"cells[2][3]": 5}):
            trace = _sample()
            trace["pre"].update(change)
            self.assertEqual(_check(_HELD, trace)[1]["status"], "unknown", change)
        for term in ("cells[2][2]", "cells[1][4]", "cells[-1][2]", "cells[1][2'sh3]",
                     "cells[1][2][8]", "cells[1][2][8:0]", "cells[1]", "cells"):
            self.assertEqual(_check("fire |-> " + term, _sample())[1]["status"], "unknown", term)
        for bad in ({"cells[1][-2]": 4}, {"cells[1][01]": 4}, {"cells[1][1][1]": 1},
                    {"cells[1][2]": "8'bx"}, {"cells[1][2]": "8'hz"}, {"cells": [[4]]},
                    {"cells[1][2]": "8'h2", "cells[1][1]": "4'h2"},
                    {"pre": {"cells[0][1]": 1}, "next": {"cells[0]": 1}}):
            with self.assertRaises(ValueError, msg=str(bad)):
                sem.validate(bad)

    def test_unknown_layout_or_module_cannot_certify_nested_reads(self):
        for rtl in (_RTL + _RTL, _RTL.replace("module m", "module other"),
                    _RTL.replace("[2][4]", "[2][N]"), _RTL.replace("[2][4]", "[2][4][5]"),
                    _RTL.replace("[2][4]", "[2][4]; logic [7:0] cells [2][M]"),
                    _RTL.replace("[2][4]", "[2][4]; logic [M:0] cells [2][4]"),
                    _RTL.replace("[2][4]", "[2][4]; logic [7:0] cells [2][4]")):
            sample, info = assertion_inputs.complete(_HELD, _sample(), rtl, "m")
            self.assertIsNone(sample, rtl)
            self.assertEqual(info["status"], "unknown", rtl)
        # A giant static declaration does not require enumerating its addresses.
        rtl = _RTL.replace("[2][4]", "[900000000][800000000]")
        _, arrays = assertion_declarations.scan(rtl)
        self.assertEqual(arrays["cells"], (0, 899999999, False))
        self.assertEqual(arrays.inner["cells"], (0, 799999999, False))
        self.assertEqual(_check(_HELD, _sample(), rtl)[0]["healthy"], "satisfied")
