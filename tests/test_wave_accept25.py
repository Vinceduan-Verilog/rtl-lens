"""Explicit pre-edge acceptance on complete FSDB ticks, independent of the native SDK."""

import json
import unittest
from itertools import product

from wave_view import render


def net(initial, *changes, cut=False):
    return dict(width=len(initial or "0"), initial=initial, changes=changes, truncated=cut)


class WaveAcceptance(unittest.TestCase):
    def test_stall_then_accept_the_pre_edge_slot(self):
        waves = dict(
            clk=net("0", (5, "1"), (10, "0"), (15, "1"), (20, "0"), (25, "1")),
            valid=net("1", (25, "0")),
            ready=net("0", (15, "1")),
            slot=net("00", (7, "01"), (25, "10")),
        )
        out = render("tb", 0, 25, "1ps", waves, "clk", accept=["valid", "ready"])
        stall, visible, taken = out["timeline"]
        self.assertEqual(stall["acceptance"], "not_accepted")
        self.assertNotIn("asserted_at", stall)
        self.assertEqual(visible["acceptance"], "not_accepted")
        self.assertEqual(visible["asserted_at"], ["ready"])
        self.assertEqual(taken["acceptance"], "accepted")
        self.assertEqual(taken["before"]["slot"], "0b01")
        self.assertEqual(taken["at"]["slot"], "0b10")
        self.assertEqual(taken["at"]["valid"], "0")
        self.assertEqual(
            out["acceptance"],
            dict(
                signals=["valid", "ready"],
                basis="inferred",
                accepted=1,
                not_accepted=2,
                unknown=0,
                asserted_at=1,
                first_accepted_tick="25",
                first_asserted_at_tick="15",
            ),
        )
        self.assertIn("NBA", out["semantics"])
        plain = render("tb", 0, 25, "1ps", waves, "clk")
        self.assertNotIn("acceptance", plain)
        for row in plain["timeline"]:
            self.assertEqual(set(row), {"tick", "before", "at"})

    def test_all_pre_edge_states_including_missing_values(self):
        for v, r in product(("0", "1", "x", "z", None), repeat=2):
            with self.subTest(valid=v, ready=r):
                waves = dict(
                    clk=net("0", (1, "1")),
                    v=net(v, (1, "1")),
                    r=net(r, (1, "1")),
                )
                out = render("tb", 0, 1, "1ps", waves, "clk", accept=["v", "r"])
                row = out["timeline"][0]
                expected = {
                    ("1", "1"): "accepted",
                    ("0", "1"): "not_accepted",
                    ("1", "0"): "not_accepted",
                    ("0", "0"): "not_accepted",
                }.get((v, r), "unknown")
                self.assertEqual(row["acceptance"], expected)
                self.assertEqual(out["acceptance"][expected], 1)
                asserted = [name for name in ("v", "r") if row["before"][name] == "0"]
                self.assertEqual(row.get("asserted_at", []), asserted)
                self.assertEqual(out["acceptance"]["asserted_at"], int(bool(asserted)))

    def test_falling_edge_and_same_tick_changes_at_large_offset(self):
        t = 2**64 - 4
        waves = dict(
            clk=net("1", (t + 1, "0"), (t + 2, "1"), (t + 3, "0")),
            fire=net("0", (t + 1, "1"), (t + 1, "0"), (t + 2, "1"), (t + 3, "x")),
        )
        out = render("tb", t, t + 3, "10ps", waves, "clk", "negedge", accept=["fire"])
        first, second = out["timeline"]
        self.assertEqual(first["same_tick"], {"fire": ["1", "0"]})
        self.assertNotIn("asserted_at", first)
        self.assertEqual(first["acceptance"], "not_accepted")
        self.assertEqual(second["acceptance"], "accepted")
        self.assertEqual(out["acceptance"]["first_accepted_tick"], str(t + 3))
        self.assertIsNone(out["acceptance"]["first_asserted_at_tick"])

    def test_ambiguous_clock_never_proves_acceptance(self):
        waves = dict(
            clk=net(None, (1, "1"), (2, "x"), (3, "0"), (4, "1"), (4, "0"), (5, "1")),
            fire=net("1"),
        )
        out = render("tb", 0, 5, "1ns", waves, "clk", accept=["fire"])
        self.assertIn("ambiguous_clock", out["stops"])
        self.assertEqual(out["acceptance"]["unknown"], 4)
        self.assertEqual(out["acceptance"]["first_accepted_tick"], "5")
        self.assertEqual(out["acceptance"]["accepted"], 1)

    def test_initial_high_and_empty_window_do_not_invent_a_transfer(self):
        for start in (0, 27):
            waves = dict(clk=net("1"), fire=net("1"))
            out = render("tb", start, start, "1ps", waves, "clk", accept=["fire"])
            self.assertEqual(out["through_tick"], str(start))
            self.assertFalse(out["timeline"])
            self.assertEqual(out["acceptance"]["accepted"], 0)
            self.assertIsNone(out["acceptance"]["first_accepted_tick"])

    def test_truncated_unrelated_net_excludes_the_entire_tick(self):
        waves = dict(
            clk=net("0", (11, "1"), (12, "0"), (13, "1")),
            fire=net("0", (11, "1")),
            data=net("1", (13, "0"), cut=True),
        )
        out = render("tb", 10, 14, "1ps", waves, "clk", accept=["fire"])
        self.assertEqual(out["through_tick"], "12")
        self.assertEqual(out["stops"], ["change_limit"])
        self.assertEqual(out["acceptance"]["first_asserted_at_tick"], "11")
        self.assertEqual(out["acceptance"]["accepted"], 0)
        self.assertIsNone(out["acceptance"]["first_accepted_tick"])

    def test_summary_and_byte_budget_cover_exactly_the_returned_rows(self):
        for initial, level in (("0", "1"), ("1", "0")):
            waves = dict(
                clk=net("0", (1, "1"), (2, "0"), (3, "1")),
                fire=net(initial, (2, level), (3, initial)),
                data=net("0" * 4096, (3, "x" * 4096)),
            )
            out = render("tb", 0, 4, "1ps", waves, "clk", budget=5600, accept=["fire"])
            self.assertEqual(out["stops"], ["byte_limit"])
            self.assertEqual(out["through_tick"], "2")
            self.assertEqual(len(out["timeline"]), 1)
            self.assertEqual(out["acceptance"]["accepted"], int(initial))
            self.assertEqual(out["acceptance"]["asserted_at"], 0)
            self.assertIsNone(out["acceptance"]["first_asserted_at_tick"])
            self.assertLessEqual(len(json.dumps(out, separators=(",", ":")).encode()), 5600)
        out = render("tb", 0, 4, "1ps", waves, "clk", budget=1500, accept=["fire"])
        self.assertFalse(out["observed"])
        self.assertEqual(out["stops"], ["initial_limit"])
        self.assertNotIn("acceptance", out)

    def test_accept_requires_distinct_selected_one_bit_conditions_and_clock(self):
        waves = dict(clk=net("0"), en=net("1"), data=net("01"))
        for invalid in ("en", [], ["clk"], ["en", "en"], ["absent"], ["data"], [{}]):
            with self.subTest(accept=invalid), self.assertRaisesRegex(ValueError, "accept"):
                render("tb", 0, 1, "1ps", waves, "clk", accept=invalid)
        with self.assertRaisesRegex(ValueError, "clock"):
            render("tb", 0, 1, "1ps", waves, accept=["en"])
