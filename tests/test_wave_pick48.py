"""Small synthetic plans plus actual indexed RTL. No FSDB or SDK required."""

from copy import deepcopy
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from navigate import Reader
from wave_pick import choose
from wave_plan import plan
from wave_view import render


def example():
    return dict(
        status="found", freshness=dict(status="verified"), signal="held",
        signals=["held", "pulse", "rx_valid", "rx_ready", "word"],
        roles=dict(held=["target"], pulse=["clock"], rx_valid=["gate"],
                   rx_ready=["gate"], word=["data"]),
        sampling=dict(clock="pulse", edge="negedge", accept=["rx_valid", "rx_ready"]),
    )


class PickPolicy(unittest.TestCase):
    def test_small_limits_reserve_the_target_and_do_not_split_a_pair(self):
        source = example()
        original = deepcopy(source)
        for limit, expected in enumerate((
            ["held"],
            ["held", "pulse"],
            ["held", "pulse", "word"],
            ["held", "pulse", "rx_valid", "rx_ready"],
            source["signals"],
        ), 1):
            with self.subTest(limit=limit):
                out = choose(source, limit)
                self.assertEqual(out["select"], expected)
                self.assertEqual(out["clock"], "pulse" if limit > 1 else None)
                self.assertEqual(out["edge"], "negedge" if limit > 1 else None)
                self.assertEqual(out["accept"], [])
                self.assertEqual(out["accept_hint"], expected[2:4] if limit >= 4 else [])
        self.assertEqual(choose(dict(source, max_signals=2), 8), choose(source, 2))
        self.assertEqual(source, original)

    def test_explicit_sampling_survives_every_retry(self):
        source = example()
        source["signals"].append("other")
        source["roles"]["other"] = ["clock"]
        pins = ["rx_ready", "rx_valid"]
        out = choose(source, 5, clock="other", edge="negedge", accept=pins)
        self.assertEqual(out["accept"], pins)
        self.assertEqual(out["accept_hint"], [])
        self.assertEqual((out["clock"], out["edge"]), ("other", "negedge"))
        self.assertEqual(out["alternates"], [["held", "other", *pins]])
        self.assertEqual(out["select"], ["held", "other", *pins, "word"])
        default = choose(source, clock="pulse")
        self.assertEqual(default["edge"], "posedge")
        self.assertEqual(default["accept_hint"], [])
        self.assertTrue(default["notes"])

    def test_no_implicit_clock_from_an_upstream_role_or_conflicting_evidence(self):
        source = example()
        for change in (dict(sampling={}), dict(stops=["ambiguous_clock"]),
                       dict(sampling=dict(clock="absent", edge="posedge"))):
            with self.subTest(change=change):
                out = choose(dict(source, **change))
                self.assertIsNone(out["clock"])
                self.assertIsNone(out["edge"])
                self.assertNotIn("pulse", out["select"])
                self.assertFalse(out["accept_hint"])
                with self.assertRaises(ValueError):
                    choose(dict(source, **change), accept=["rx_valid"])

    def test_invalid_or_impossible_requests_fail_before_selection(self):
        for kwargs in (dict(limit=0), dict(limit=True), dict(limit=17), dict(edge="both"),
                       dict(limit=1, clock="pulse"), dict(limit=1, edge="negedge"),
                       dict(limit=3, accept=["rx_valid", "rx_ready"]), dict(clock="unknown"),
                       dict(accept=[]), dict(accept="rx_valid"), dict(accept=["pulse"]),
                       dict(accept=["rx_valid", "rx_valid"]), dict(accept=["rx_valid[0]"])):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                choose(example(), **kwargs)
        for change in (dict(status="missing"), dict(freshness=dict(status="stale")),
                       dict(signal="absent"), dict(signals=["held", "tb.bad"])):
            with self.subTest(change=change), self.assertRaises(ValueError):
                choose(dict(example(), **change))

    def test_exact_target_and_terms_with_shared_prefixes_and_ranges(self):
        base = "n" * 123
        target = base + "[0:7]"
        names = [target, base, "lane[1]", "lane[10]", "lane", "lane_extra"]
        source = dict(signal=target, signals=names, roles={n: ["data"] for n in names})
        out = choose(source, 2, terms="tb.lane[1] lane[10]")
        self.assertEqual(out["select"], [target, "lane[10]"])
        for group in [out["select"], *out["alternates"]]:
            self.assertEqual(group[0], target)
            self.assertNotIn(base, group)
            self.assertNotIn(base + "[7:0]", group)
        with self.assertRaises(ValueError):
            choose(source, clock=base + "[7:0]")

    def test_handshake_roles_keep_separate_pairs_in_source_order(self):
        names = ["out", "a_valid", "b_ready", "b_valid", "a_ready"]
        source = dict(signal="out", signals=names, roles={n: ["handshake"] for n in names[1:]})
        out = choose(source, 8)
        self.assertEqual(out["select"], ["out", "a_valid", "a_ready"])
        self.assertIn(["out", "b_ready", "b_valid"], out["alternates"])
        self.assertEqual(out["accept"], [])
        self.assertEqual(out["accept_hint"], [])


RTL = """module buffers;
    wire first_fire = a_valid && a_ready;
    wire second_fire = b_valid && b_ready;
    always_ff @(negedge tick) if (first_fire || second_fire) captured <= bus;
    always_ff @(posedge tick) if (first_fire) slots[wr] <= bank[rd];
    wire either = (a_valid && a_ready) || (b_valid && b_ready);
    always_ff @(posedge tick) if ((a_valid && a_ready) || (b_valid && b_ready)) mixed <= bus;
    wire expanded = a + b + c + d + e;
    wire expanded2 = a + b + c + d + e;
    always_ff @(posedge tick) if (expanded && expanded2) recorded <= data;
    wire [3:0] mask_valid, mask_ready;
    always_ff @(posedge tick) if (mask_valid && mask_ready) held <= payload;
    wire simple = a & b;
    always_ff @(negedge tick) latch <= simple;
endmodule
"""


class PickFromRTL(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        work = tempfile.TemporaryDirectory()
        cls.addClassCleanup(work.cleanup)
        root = Path(work.name)
        db = root / "index.db"
        (root / "design.sv").write_text(RTL, encoding="utf8")
        lens = Path(__file__).resolve().parents[1] / "lens.py"
        subprocess.check_output([sys.executable, "-IB", str(lens), "index",
                                 "--root", str(root), "--db", str(db), "--mode", "full"])
        cls.reader = Reader(db)
        cls.addClassCleanup(cls.reader.db.close)

    def source(self, name, limit=16):
        return plan(self.reader, "buffers", name, limit=limit)

    def test_every_group_respects_the_original_plan_and_limit(self):
        for name in ("slots", "mixed", "captured", "held[1]", "recorded", "simple"):
            source = self.source(name)
            before = deepcopy(source)
            for limit in range(1, 17):
                with self.subTest(name=name, limit=limit):
                    out = choose(source, limit)
                    self.assertEqual(out, choose(source, limit))
                    self.assertLessEqual(len(out["alternates"]), 3)
                    groups = [out["select"], *out["alternates"]]
                    self.assertEqual(len(groups), len({frozenset(g) for g in groups}))
                    for group in groups:
                        self.assertEqual(group[0], name)
                        self.assertLessEqual(len(group), min(limit, 5))
                        self.assertEqual(len(group), len(set(group)))
                        self.assertTrue(set(group).issubset(source["signals"]))
                        if out["clock"]:
                            self.assertIn(out["clock"], group)
                    self.assertEqual(before, source)

    def test_indices_and_consumer_beat_upstream_data(self):
        out = choose(self.source("slots"))
        self.assertEqual(out["select"], ["slots", "tick", "first_fire", "wr", "rd"])
        self.assertEqual(out["accept_hint"], ["first_fire"])
        self.assertEqual(out["accept"], [])
        self.assertIn(["slots", "tick", "bank"], out["alternates"])
        out = choose(self.source("simple"), 3)
        self.assertEqual(out["select"], ["simple", "tick", "latch"])
        self.assertEqual(out["edge"], "negedge")

    def test_parallel_guards_do_not_turn_into_one_all_high_predicate(self):
        source = self.source("captured")
        out = choose(source)
        self.assertEqual(out["select"], ["captured", "tick", "first_fire", "second_fire", "bus"])
        self.assertEqual(out["accept"], [])
        self.assertEqual(out["accept_hint"], [])
        self.assertEqual(out["alternates"], [
            ["captured", "tick"], ["captured", "tick", "a_valid", "a_ready"],
            ["captured", "tick", "b_valid", "b_ready"]])
        pins = ["a_valid", "a_ready", "b_valid", "b_ready"]
        explicit = choose(source, 6, accept=pins)
        self.assertEqual(explicit["accept"], pins)
        self.assertEqual(explicit["select"], ["captured", "tick", *pins])
        with self.assertRaises(ValueError):
            choose(source, 5, accept=pins)

    def test_embedded_pairs_stay_whole_even_in_clipped_source_plans(self):
        for name in ("either", "mixed"):
            for limit in range(1, 9):
                with self.subTest(name=name, limit=limit):
                    out = choose(self.source(name, limit))
                    self.assertFalse(out["accept"])
                    self.assertFalse(out["accept_hint"])
                    for group in [out["select"], *out["alternates"]]:
                        for prefix in ("a_", "b_"):
                            self.assertEqual(prefix + "valid" in group, prefix + "ready" in group)
        second = choose(self.source("mixed"), 4, terms="b_ready")
        self.assertEqual(second["select"], ["mixed", "tick", "b_valid", "b_ready"])

    def test_distinct_heavy_cones_stay_on_separate_alternates(self):
        out = choose(self.source("recorded"))
        self.assertEqual(out["select"], ["recorded", "tick", "data"])
        self.assertEqual(out["alternates"], [
            ["recorded", "tick"], ["recorded", "tick", "expanded"],
            ["recorded", "tick", "expanded2"]])

    def test_vector_guard_is_only_a_hint_until_width_is_verified(self):
        source = self.source("held")
        out = choose(source)
        self.assertEqual(out["accept_hint"], ["mask_valid", "mask_ready"])
        self.assertFalse(out["accept"])
        manual = choose(source, accept=out["accept_hint"])
        waves = {n: dict(width=4 if n.startswith("mask_") else 1, initial=None,
                         changes=[], truncated=False) for n in manual["select"]}
        with self.assertRaisesRegex(ValueError, "one-bit"):
            render("tb", 0, 1, "1ps", waves, manual["clock"], accept=manual["accept"])
