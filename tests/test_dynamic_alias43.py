"""Check proposed continuous aliases from independent, same-edge samples."""

import unittest
from unittest import mock

import assertion_candidates
import assertion_context
import assertion_syntax
import final_review


_RTL = """module m;
logic [7:0] slots [2][4];
logic fire, bank;
logic [1:0] sel;
endmodule"""
_DRIVER = "logic [7:0] saved;\nassign saved = slots[bank][sel];"
_CHECK = "slots[$past(bank)][$past(sel)] == $past(saved)"
_CALL = 'a_ok: assert property (p) else $error("slot=%d", $past(sel));'


def _draft(driver=_DRIVER, check=_CHECK, action=_CALL):
    return (f"~~~sv\n{driver}\nproperty p;\n"
            f"  @(posedge clk) fire |=> {check};\nendproperty\n{action}\n~~~")


def _trace():
    return {
        "pre": {"fire": 1, "bank": 1, "sel": 2, "slots[1][2]": 5},
        "next": {"bank": 0, "sel": 1, "slots[1][2]": 5, "slots[0][1]": 7},
    }


def _report(text, trace=None, rtl=_RTL, **extra):
    args = dict(draft=text, module="m", healthy=trace or _trace(), **extra)
    result = {}
    with mock.patch.object(assertion_context, "_resolve", return_value={"text": rtl, "file": "m.sv"}):
        final_review.check(args, result, [], [], "ns")
        final_review.summarize(args, result)
    return result


class LocalAliasTest(unittest.TestCase):
    def test_mcp_keeps_healthy_and_fault_observations_separate(self):
        from test_submission31 import Submission

        trace = _trace()
        # Flat monitor fields cannot prove the data layout, even if the
        # clock, cycle, alias, both selectors and a scalar shadow are present.
        raw = ("ps=10 BUS scope=u clock=clk edge=posedge sample=pre "
               "cycle=1 fire=1 saved=3 slots=3 bank=1 sel=2\n"
               "ps=20 BUS scope=u clock=clk edge=posedge sample=pre "
               "cycle=2 fire=0 saved=3 slots=3 bank=0 sel=1\n")
        out = Submission().ask(raw, draft=_draft(check="$stable(saved)"), healthy=trace)
        self.assertEqual(out["semantics"]["healthy"], "violated")
        self.assertEqual(out["candidates"]["items"][0]["index_check"]["status"], "changed")
        self.assertNotIn("first_sampled", out["assertion_edge"])
        gap = out["assertion_edge"]["observation_gaps"]
        self.assertIn("indexed_input", gap["codes"])
        self.assertTrue({"bank", "sel", "slots"} <= set(gap["fields"]))
        self.assertNotIn("saved", gap["fields"])

    def test_sampling_uses_the_driver_on_the_referenced_edge(self):
        out = _report(_draft())
        item, = out["candidates"]["items"]
        self.assertEqual((item["line"], item["local_wires"]), (4, ["saved"]))
        self.assertEqual((item["healthy"], out["semantics"]["healthy"]), ("satisfied", "satisfied"))
        self.assertEqual(out["inputs"]["missing"], [])
        moving = _report(_draft(check="$stable(saved)"))
        self.assertEqual(moving["status"], "contradicted")
        self.assertEqual(moving["semantics"]["healthy"], "violated")
        index = moving["semantics"]["index_check"]
        self.assertEqual(index, {
            "status": "changed", "prior": "pre.slots[1][2]", "current": "next.slots[0][1]",
        })
        self.assertEqual(index, moving["candidates"]["items"][0]["index_check"])
        trace = _trace()
        trace["next"]["slots[0][1]"] = 5
        trace["next"]["slots[1][2]"] = 6
        moving = _report(_draft(check="$stable(saved)"), trace)
        self.assertEqual(moving["candidates"]["items"][0]["status"], "risk")
        self.assertEqual(moving["semantics"]["healthy"], "satisfied")
        self.assertEqual(_report(_draft(), trace)["semantics"]["healthy"], "violated")

    def test_changes_to_the_driver_are_visible_even_if_values_match(self):
        def signature(text):
            item, = assertion_candidates.review(text)["items"]
            return item["sha256"]

        original = signature(_draft())
        for replacement in ("slots[bank][0]", "slots[0][sel]"):
            driver = _DRIVER.replace("slots[bank][sel]", replacement)
            self.assertNotEqual(signature(_draft(driver)), original)
        self.assertEqual(signature(_draft(_DRIVER.replace("logic", "wire"))), original)
        self.assertEqual(signature(_draft(action="assert property (p);")), original)

    def test_assignment_width_and_scalar_logic_are_respected(self):
        for width, term, check in (("[3:0] ", "slots[bank][sel] + 8'd16", "4'd5"),
                                   ("", "slots[bank][sel][2]", "1'b1")):
            driver = f"logic {width}saved;\nassign saved = {term};"
            report = _report(_draft(driver, "$past(saved) == " + check))
            self.assertEqual(report["semantics"]["healthy"], "satisfied", report)
            self.assertEqual(report["inputs"]["missing"], [])

    def test_diagnostic_reads_never_become_healthy_requirements(self):
        decl = "property p; @(posedge clk) fire |=> " + _CHECK + "; endproperty "
        for arg in ("$past(printed)", "extra", "$past(other[bank][sel])"):
            action = _CALL.replace("$past(sel)", arg)
            out = _report(_draft(action=action))
            self.assertEqual(out["inputs"]["missing"], [])
            self.assertEqual(out["semantics"]["healthy"], "satisfied")
            self.assertEqual(assertion_syntax.parse(decl + action), assertion_syntax.parse(decl))
        for arg in ("$past(func(sel))", "$past(++sel)", "func(sel)", "sel = 0", "$stable(sel)",
                    "$past(sel), " + "sel, " * 15 + "sel"):
            action = _CALL.replace("$past(sel)", arg)
            out = _report(_draft(action=action))
            self.assertEqual(out["candidates"]["checked"], 0, action)
            self.assertEqual(out["semantics"]["healthy"], "unknown", action)
        for action in (_CALL + " saved = 1;", _CALL.replace("(p)", "(other)"),
                       _CALL.replace("assert", "if (en) assert")):
            out = _report(_draft(action=action))
            self.assertEqual(out["candidates"]["checked"], 0, action)

    def test_incompatible_clock_input_or_layout_never_certifies_the_driver(self):
        trace = _trace()
        del trace["pre"]["slots[1][2]"]
        out = _report(_draft(), trace)
        self.assertEqual(out["inputs"]["missing"], ["pre.slots[1][2]"])
        self.assertEqual(out["semantics"]["healthy"], "unknown")
        trace["pre"]["saved"] = 5
        out = _report(_draft(), trace)
        self.assertEqual(out["semantics"]["healthy"], "unknown")
        self.assertIn("derived", out["semantics"]["reason"])
        clock = _report(_draft(check="$stable(saved)"), scope={"active": "fire", "clock": "other"})
        self.assertEqual(clock["semantics"]["healthy"], "unknown")
        self.assertNotEqual(clock["semantics"].get("index_check", {}).get("status"), "changed")
        for rtl in (_RTL + _RTL, _RTL.replace("endmodule", "logic [W:0] saved; endmodule"),
                    _RTL.replace("endmodule", "logic [7:0] saved; endmodule")):
            out = _report(_draft(), rtl=rtl)
            self.assertEqual(out["semantics"]["healthy"], "unknown")
            self.assertEqual(out["candidates"]["checked"], 0)

    def test_only_one_unconditional_continuous_driver_is_supported(self):
        for driver in (_DRIVER.replace(";\nassign saved", ""), _DRIVER + " assign saved = 0;",
                       _DRIVER + " logic [7:0] saved;", _DRIVER.replace("assign", "always_comb"),
                       _DRIVER.replace("assign", "if (fire) assign"), _DRIVER.replace("7:0", "8:1"),
                       _DRIVER.replace("slots[bank][sel]", "saved + 1"),
                       _DRIVER.replace("slots[bank][sel]", "$past(slots[bank][sel])"),
                       "logic [7:0] saved;", "logic [7:0] saved, alt; assign saved = alt;"):
            out = _report(_draft(driver))
            self.assertEqual(out["candidates"]["checked"], 0, driver)
            self.assertEqual(out["semantics"]["healthy"], "unknown", driver)
