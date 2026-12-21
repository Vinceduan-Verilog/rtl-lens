"""Independent timing, window and sample provenance checks via the MCP dispatch path."""
import unittest
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import protocol
import wave_view


def row(tick, fields="", clock="c", scope="chip.q", sample="pre"):
    return f"ps={tick} BUS scope={scope} clock={clock} sample={sample} {fields}"


class ClockTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "e.log"

    def call(self, raw, **args):
        self.path.write_bytes(raw.encode())
        reader = SimpleNamespace()
        protocol.attach(reader, self.path)
        r = protocol.invoke(reader, "transaction_chain", args)
        self.assertLessEqual(len(protocol.encode(r).encode()), protocol.MAX_BYTES)
        return r

    def timing(self, *records, **params):
        claim = dict(line=1, operator="|=>", field="q", expected=1)
        claim.update(params)
        result = self.call("\n".join(records) + "\n", answer_review=dict(assertion=claim))
        return result["assertion"]

    def test_wrong_period_must_not_change_a_correct_claim(self):
        records = [row(10), row(11, "q=0", sample="post"), row(20, "q=0")]
        wrong = self.timing(*records, period=20, claimed_time=20)
        self.assertEqual(wrong["period_check"]["status"], "conflict")
        self.assertEqual(wrong["period_check"]["line"], 3)
        self.assertNotIn("evaluation_time", wrong)
        self.assertNotIn("claimed_time_matches", wrong)
        right = self.timing(*records, period=10, claimed_time=20)
        self.assertEqual(right["conditional_failure_time"], "20")
        self.assertEqual(right["period_check"]["status"], "compatible")
        self.assertEqual(self.timing(*records, period=5)["period_check"]["status"], "unverified")
        self.assertNotIn("evaluation_time", self.timing(*records))

    def test_counter_and_phase(self):
        for cycle in ("1", "3", "0", "x"):
            bad = self.timing(row(10, "cycle=1"), row(20, "q=0 cycle=" + cycle), period=10)
            self.assertEqual(bad["period_check"]["status"], "conflict")
            self.assertNotIn("conditional_failure_time", bad)
        events = [row(10, "cycle=1"), row(11, "cycle=7", clock="b"),
                  row(12, "cycle=4", scope="chip.r"), row(13, "cycle=0 edge=negedge"),
                  row("20.5", "q=0 cycle=3")]
        for options in ({}, {"period": "5.25"}):
            answer = self.timing(*events, delay=1, **options)
            self.assertEqual(answer["period_check"]["period"], "5.25")
            self.assertEqual(answer["period_check"]["status"], "counter_supported")
            self.assertEqual(Decimal(answer["conditional_failure_time"]), Decimal("20.5"))
        self.assertNotIn("evaluation_time",
                         self.timing(*events[:1], row(14, "cycle=2"), events[-1], delay=1))

    def test_unscoped_reset_and_distinct_sibling(self):
        for reset in ["ps=12 RESET", "ps=12 nrst=0", row(12, "por_n=x", "other", "chip"),
                      row(20, "reset_b=0", "other")]:
            bad = self.timing(row(10), reset, row(20, "q=0"), period=10)
            self.assertEqual(bad["status"], "unknown")
            self.assertNotIn("conditional_failure_time", bad)
        ok = self.timing(row(10), row(12, "nrst=0", scope="chip.r"), row(20, "q=0"), period=10)
        self.assertIn("conditional_failure_time", ok)

    def test_draft_mismatch(self):
        r = self.timing(row(10), period=10, property_text="a |-> b")
        self.assertEqual(r["status"], "contradicted")
        self.assertNotIn("evaluation_time", r)
        ok = self.timing(row(10), period=10, property_text="a |=> b")
        self.assertTrue(ok["operator_matches"])
        commented = self.timing(row(10), period=10, property_text="assert(a); // a |=> b")
        self.assertNotIn("operator_matches", commented)
        self.assertNotIn("evaluation_time", commented)

    def test_counter_jump_and_later_reset(self):
        for changes in ([row(20, "cycle=13"), row(30, "cycle=12 q=0")],
                        [row(30, "cycle=12 q=0"), row(30, "cycle=13")]):
            result = self.timing(row(10, "cycle=10"), *changes, delay=1)
            self.assertEqual(result["period_check"]["status"], "conflict")
            self.assertNotIn("conditional_failure_time", result)
        result = self.timing(row(10, "cycle=10"), row(20, "cycle=11 q=0"),
                             row(25, "rst_n=0 cycle=0"), row(31, "cycle=11 q=1"))
        self.assertEqual(result["conditional_failure_time"], "20")

    def test_counter_same_tick_as_anchor(self):
        r = self.timing(row(10), row(10, "cycle=3"), row(10, "cycle=4"),
                        row(20, "cycle=4 q=0"), period=10)
        self.assertNotIn("evaluation_time", r)
        for item in [row(20, "cycle=12"), row(25, "cycle=13"), row(30, "cycle=19")]:
            r = self.timing(row(10), row(20, "cycle=11"), item, row(30, "q=0"), period=10, delay=1)
            self.assertNotIn("evaluation_time", r)

    def test_reset_outside_window_on_same_tick(self):
        first = row(10, "valid=1 ready=1 q=0")
        raw = "ps=10 RESET scope=chip\n" + first + "\n" + "ps=11 IDLE\n"*511
        v = self.call(raw, answer_review=dict(consume_lines=[2], assertion=dict(
            line=2, operator="|->", field="q", expected=1)))
        self.assertNotIn("conditional_failure_time", v["assertion"])
        self.assertNotEqual(v["consumption"]["status"], "supported_on_samples")
        raw = first + "\n" + "ps=10 OTHER\n"*600 + "ps=10 RESET\n"
        claim = dict(line=1, time=10, event="BUS", role="consume", fields=dict(valid=1, ready=1))
        v = self.call(raw, self_check=[claim])
        self.assertNotEqual(v["review_evidence"]["consumption"]["status"], "supported_on_samples")

    def test_no_physical_anchor_on_incomplete_scan(self):
        with patch("evidence._MAX_LINES", 2):
            v = self.call(row(1)+"\n"+row(2)+"\n"+row(3)+"\n",
                          answer_review=dict(assertion=dict(line=2, operator="|->")))
        self.assertIn("scan", v["assertion"]["reason"])
        self.assertTrue(v["window"]["warnings"])
        self.assertEqual(v["unverified_lines"], [2])

    def test_confirmed_first_sample_outside_last_512(self):
        record = row(1, "valid=1 ready=1")
        claim = dict(line=1, time=1, event="BUS", role="consume", fields=dict(valid=1, ready=1))
        v = self.call(record + "\n" + "ps=2 IDLE\n"*600, self_check=[claim])
        self.assertEqual(v["review_evidence"]["consumption"]["status"], "supported_on_samples")

    def test_untimed_tail_cannot_confirm_the_same_edge(self):
        line = row(1, "valid=1 ready=1 q=0")
        r = self.call(line + "\np", answer_review=dict(consume_lines=[1],
                      assertion=dict(line=1, operator="|->", field="q", expected=1)))
        self.assertNotIn("conditional_failure_time", r["assertion"])
        self.assertEqual(r["consumption"]["status"], "inconclusive")

    def test_final_sites_omission_is_visible(self):
        for size, count in ((300, 2), (95, 3)):
            def call(*args):
                return dict(final_checks=dict(sites=[{"s": "x"*150} for _ in range(3)]))

            with patch.object(protocol, "MAX_BYTES", size):
                result = protocol.invoke(SimpleNamespace(call=call), "overview", {})
            self.assertEqual(result["final_checks_omitted"], count)
            self.assertEqual(len(result.get("final_checks", {}).get("sites", [])), 3 - count)
            self.assertLessEqual(len(protocol.encode(result).encode()), size)


class WaveEdges(unittest.TestCase):
    def clock(self, changes, edge="posedge", cut=False):
        waves = {"clk": dict(width=1, initial="0", changes=changes, truncated=cut)}
        return wave_view.render("chip", 0, 100, "ps", waves, "clk", edge)["clock_period"]

    def test_actual_intervals_are_window_local(self):
        changes = [(3, "1"), (6, "0"), (10, "1"), (13, "0"), (17, "1")]
        self.assertEqual(self.clock(changes)["status"], "uniform")
        self.assertEqual(self.clock(changes)["period_ticks"], "7")
        self.assertEqual(self.clock(changes, "negedge")["status"], "single_interval")
        self.assertEqual(self.clock(changes, cut=True)["intervals"], 1)
        self.assertEqual(self.clock(changes[:2])["status"], "insufficient_edges")
        for extra, expected in [([(21,"0"), (30,"1")], "variable"),
                                ([(21,"x")], "ambiguous"),
                                ([(21,"0"), (21,"1")], "ambiguous")]:
            result = self.clock(changes + extra)
            self.assertEqual(result["status"], expected)
            self.assertNotIn("period_ticks", result)
