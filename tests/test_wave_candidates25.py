"""Bounded candidates and sampling suggestions from a temporary source index."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from navigate import Reader
from wave_plan import plan

HOME = Path(__file__).resolve().parents[1]
RTL = """module block;
    wire calc = left | right | mask | enable | lane | select_a | select_b;
    always_ff @(negedge bus or negedge prst_n)
        if (!prst_n) saved <= 0;
        else saved <= calc;
    always_ff @(negedge bus) if (calc) side <= data;
    always_ff @(posedge other) foreign_q <= u.calc;
    always_ff @(posedge other) left <= foreign_data;
    wire both = right;
    always_ff @(posedge one) a <= both;
    always_ff @(posedge two) if (both) b <= 1;
    wire split = right;
    always_ff @(posedge one) c <= split;
    always_ff @(negedge one) d <= split;
    wire unknown = right;
    always_ff @(posedge one or posedge two) e <= unknown;
    wire send_fire = in_valid && in_ready;
    always_ff @(posedge bus) if (send_fire) slots[slot_id] <= bank[selector];
    always_ff @(posedge bus) if (out_valid_o && out_ready_i) result <= data;
    always_ff @(posedge bus) if (!send_fire) neg <= data;
    always_ff @(posedge bus) if (send_fire && mode) extra <= data;
    always_ff @(posedge bus) if (x_valid && y_ready) mixed <= data;
    always_ff @(posedge bus) if (in_valid || in_ready) either <= data;
    always_ff @(posedge bus) if (one_fire) many <= data; else if (two_fire) many <= alt;
    wire local_only = data | mask;
    wire fan = right;
    wire hidden = right;
    always_ff @(posedge bus) known <= hidden;
    wire pointer = right;
    always_ff @(posedge bus) sample <= pointer;
    always_ff @(posedge other) array[
        pointer] <= data;
    wire before_clip = right;
    always_ff @(posedge bus) less <= before_clip;
    wire dynamic_label = right;
    always_ff @(posedge bus) first <= dynamic_label;
    always_ff @(posedge other) case (1'b1)
        dynamic_label: second <= data;
    endcase
"""


class WaveCandidates(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        work = tempfile.TemporaryDirectory()
        cls.addClassCleanup(work.cleanup)
        root = Path(work.name)
        cls.db = root / "design.db"
        fanout = "".join(f"always_ff @(posedge one) fan_{i} <= fan;\n" for i in range(8))
        fanout += "always_ff @(posedge two) z <= fan;\n"
        clipped = (
            "always_ff @(posedge two) z_long <= before_clip |\n"
            + ("data | " * 25 + "\n") * 2
            + "hidden;\n"
        )
        big = "module big;\nwire n = raw;\nalways_ff @(posedge bus) head <= n;\n"
        big += "".join(f"wire x_{i} = raw;\n" for i in range(1030))
        big += "always_ff @(posedge other) tail <= n;\nendmodule\n"
        (root / "block.sv").write_text(
            RTL + fanout + clipped + "endmodule\n" + big, encoding="utf8"
        )
        subprocess.check_output(
            [
                sys.executable,
                "-IB",
                str(HOME / "lens.py"),
                "index",
                "--root",
                str(root),
                "--db",
                str(cls.db),
                "--mode",
                "full",
            ]
        )

    def setUp(self):
        self.reader = Reader(self.db)
        self.addCleanup(self.reader.db.close)

    def ask(self, name, limit=8, module="block", **kwargs):
        result = plan(self.reader, module, name, limit=limit, **kwargs)
        self.assertLessEqual(len(json.dumps(result)), 9600)
        self.assertLessEqual(len(result["signals"]), limit)
        self.assertLessEqual(result["coverage"]["source_pages"], 8)
        self.assertFalse(result["observed"])
        return result

    def test_comb_register_before_inputs_and_no_foreign_clock(self):
        out = self.ask("calc")
        self.assertEqual(out["signals"][:4], ["calc", "bus", "prst_n", "saved"])
        self.assertIn("consumer", out["roles"]["saved"])
        self.assertIn("reset", out["roles"]["prst_n"])
        self.assertEqual(
            out["sampling"],
            dict(
                clock="bus",
                edge="negedge",
                via="consumer",
                signal="saved",
                line=5,
            ),
        )
        self.assertEqual(out["evidence"][1]["kind"], "consumer")
        self.assertIn("signal_limit", out["stops"])
        wide = self.ask("calc", limit=16)
        self.assertNotIn("other", wide["signals"])
        self.assertNotIn("foreign_data", wide["signals"])
        self.assertIn("clock_boundary", wide["stops"])
        self.assertNotIn("sampling", self.ask("calc", limit=1))
        self.assertEqual(self.ask("calc", limit=2)["signals"], ["calc", "bus"])

    def test_ambiguous_edges_and_missing_clock(self):
        for signal in ("both", "split", "unknown", "pointer", "dynamic_label"):
            with self.subTest(signal=signal):
                result = self.ask(signal)
                self.assertNotIn("sampling", result)
                self.assertIn("ambiguous_clock", result["stops"])
                self.assertFalse({"one", "two"}.intersection(result["signals"]))
        self.assertNotIn("sampling", self.ask("local_only"))

    def test_inventory_and_fanout_limits_prevent_false_uniqueness(self):
        for signal, module, stop in (
            ("fan", "block", "consumer_limit"),
            ("hidden", "block", "consumer_incomplete"),
            ("before_clip", "block", "consumer_incomplete"),
            ("n", "big", "consumer_scan_limit"),
        ):
            with self.subTest(signal=signal):
                calls = []
                self.reader.db.set_trace_callback(calls.append)
                out = self.ask(signal, module=module)
                self.assertLess(len(calls), 32)
                self.assertNotIn("sampling", out)
                self.assertIn(stop, out["stops"])
                self.assertTrue(out["coverage"]["partial"])

    def test_direct_write_and_eligible_handshake_only(self):
        out = self.ask("slots")
        self.assertEqual(out["sampling"]["via"], "driver")
        self.assertEqual(out["sampling"]["accept"], ["send_fire"])
        self.assertEqual(out["signals"][-2:], ["in_valid", "in_ready"])
        self.assertEqual(
            out["indexed"],
            [
                dict(base="slots", index="slot_id", access="write", line=18),
                dict(base="bank", index="selector", access="read", line=18),
            ],
        )
        self.assertNotIn("indexed", self.ask("slots", limit=3))
        self.assertEqual(self.ask("result")["sampling"]["accept"], ["out_valid_o", "out_ready_i"])
        self.assertNotIn("accept", self.ask("result", limit=3)["sampling"])
        for signal in ("neg", "extra", "mixed", "either", "many"):
            self.assertNotIn("accept", self.ask(signal)["sampling"])

    def test_stale_source_clears_metadata(self):
        with patch("wave_plan.freshness.changed", side_effect=[False, True]):
            out = self.ask("slots")
        self.assertEqual(out["status"], "stale")
        self.assertFalse(out["signals"])
        self.assertNotIn("sampling", out)
        self.assertNotIn("indexed", out)
