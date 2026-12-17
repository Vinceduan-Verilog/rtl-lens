"""Integration checks for time-directed transaction evidence."""

from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from evidence import Source
from protocol import invoke
from transaction_at import lookup
from transaction_trace import trace

DEMO = Path(__file__).resolve().parents[1] / "dev" / "ownership" / "transactions.txt"
LOG = DEMO.read_text(encoding="utf8")


class TimeQueryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "input.log"
        self.path.write_bytes(LOG.encode())
        self.cap = Source(self.path)

    def finish(self, cap, **args):
        out = lookup(cap, **args)
        phases = []
        for _ in range(32):
            if out["status"] not in ("indexing", "seeking"):
                return out, phases
            phases.append(out["status"])
            self.assertTrue(out["partial"])
            self.assertEqual(out["next_call"]["name"], "transaction_at")
            out = lookup(cap, **out["next_call"]["arguments"])
        self.fail("search did not converge")

    @patch("evidence._MAX_LINES", 1)
    def test_cold_scan_across_split_edges_and_raw_jump(self):
        out, phases = self.finish(self.cap, time="22", limit=1)
        self.assertIn("indexing", phases)
        self.assertEqual(out["status"], "found")
        first = out["candidates"][0]
        self.assertEqual((first["line"], first["kind"]), (13, "replay_early"))
        self.assertTrue(first["retired_by_time"])
        call = out["next_call"]
        raw = invoke(SimpleNamespace(capture=self.cap), call["name"], call["arguments"])
        self.assertEqual(raw["rows"][0]["line"], 13)

    @patch("evidence._MAX_LINES", 1)
    @patch("time_bank.MAX_BANK", 0)
    def test_no_sparse_points_resumes_local_search(self):
        out, phases = self.finish(self.cap, time="22")
        self.assertIn("seeking", phases)
        self.assertFalse(out["window"]["checkpoint"])
        self.assertEqual(out["candidates"][0]["line"], 13)

    @patch("evidence._MAX_LINES", 7)
    def test_reading_earlier_time_preserves_global_cursor(self):
        prefix = trace(self.cap)
        view = lookup(self.cap, time="12")
        self.assertTrue(view["partial"])
        self.assertEqual(view["scan"]["lines"], 7)
        self.assertFalse(any(r["kind"] == "replay_early" for r in view["candidates"]))
        second = trace(self.cap, **prefix["next_call"]["arguments"])
        self.assertEqual(second["scan"]["lines"], 14)
        self.assertFalse(lookup(self.cap, time="12")["window"]["cache_hit"])

    def test_range_and_filters(self):
        for t, expected in (("9.999", "before_first"), ("22.0001", "after_last")):
            result = lookup(self.cap, time=t)
            self.assertTrue(result["partial"])
            self.assertEqual(result["range"], expected)
        self.assertEqual(lookup(self.cap, time="21", slot=42)["status"], "no_match")
        self.assertEqual(lookup(self.cap, time="21", slot=2)["candidates"][0]["line"], 13)
        self.path.write_bytes(b"note\n")
        empty = lookup(Source(self.path), time="40")
        self.assertEqual((empty["range"], empty["status"]), ("no_events", "no_match"))
        self.assertTrue(empty["partial"])

    def test_repeat_results_are_isolated_and_discarded_on_replacement(self):
        out = lookup(self.cap, time="21")
        out["candidates"].clear()
        repeat = lookup(self.cap, time="21")
        self.assertTrue(repeat["window"]["cache_hit"])
        self.assertEqual(repeat["candidates"][0]["line"], 13)
        other = self.path.with_suffix(".new")
        other.write_bytes(self.path.read_bytes())
        other.replace(self.path)
        self.assertEqual(lookup(self.cap, time="21")["status"], "stale")

    @patch("time_bank._MAX_POINTS", 4)
    def test_thinning_retains_local_checkpoint_and_correct_answer(self):
        count = 8100
        head = "".join(f"ns=1.{i:04d} RESET\n" for i in range(count))
        self.path.write_bytes((head + LOG).encode())
        cap = Source(self.path)
        out, _ = self.finish(cap, time="22")
        self.assertLessEqual(len(cap.transaction_scan.bank.points), 4)
        self.assertGreater(out["window"]["from_line"], 1)
        self.assertEqual(out["candidates"][0]["line"], count + 13)
        self.assertEqual(lookup(cap, time="0")["range"], "before_first")

    def test_input_contract(self):
        for time in ("", "1ns", "-1", 1, True, None, "1e2", "0." + "1" * 19, "9" * 33):
            with self.subTest(time=time), self.assertRaises(ValueError):
                lookup(self.cap, time=time)
        for args in (dict(segments=0), dict(segments=9), dict(limit=7), dict(slot=False)):
            with self.assertRaises(ValueError):
                lookup(self.cap, time="1", **args)
        vcd = self.path.with_suffix(".vcd")
        vcd.write_bytes(b"#1\n")
        with self.assertRaises(ValueError):
            lookup(Source(vcd), time="1")
