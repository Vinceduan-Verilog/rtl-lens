"""Verify that proposed explanations and replay ownership stay distinct."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import protocol
from transaction_guidance import attach_evidence

DEMO = Path(__file__).resolve().parents[1] / "dev" / "ownership"
TEXT = (DEMO / "crossing.txt").read_text(encoding="utf8")


class ChainReview(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "capture.txt"
        self.bind()

    def bind(self, text=TEXT, mapped=True):
        self.path.write_bytes(text.encode("utf8"))
        self.reader = SimpleNamespace()
        protocol.attach(self.reader, self.path, chain_map=DEMO / "chain.map" if mapped else None)

    def ask(self, **options):
        result = protocol.invoke(self.reader, "transaction_chain", options)
        self.assertLessEqual(len(protocol.encode(result).encode("utf8")), protocol.MAX_BYTES)
        self.assertIn("timeline", result)
        return result

    def test_review_and_proposed_coverage_are_separate(self):
        args = dict(
            first_pick_time=12,
            first_handoff_time=13,
            first_overlap_time=13,
            first_overlap_retire_time=16,
            previous_return_data=123,
            replay_time=20,
            replay_data="0x7b",
            return_data=66,
            consume_data=123,
            sync1_time=28,
            sync2_time=30,
            visible_time=32,
            poll_busy_data=0,
            read_pre_time=34,
            poll_done_time=38,
            poll_error_time=40,
        )
        out = self.ask(review=True, claims=args)
        check = out["completeness"]
        self.assertEqual(check["claim_status"], "supported")
        self.assertEqual(check["selected_path"], "sampled")
        self.assertEqual(check["through_software"], "sampled")
        self.assertIn("consume_time", check["untested_times"])
        self.assertIn("capture_pre_time", check["untested_times"])
        self.assertIn("previous_return_time", check["untested_times"])
        self.assertNotIn("first_handoff_time", check["untested_times"])
        alias = self.ask(review=True, claims={"accept_time": "18"})
        self.assertNotIn("current_accept_time", alias["completeness"]["untested_times"])
        self.assertIn("first_overlap_retire_time", alias["completeness"]["untested_times"])
        self.assertEqual(len(out["clock_samples"]), 15)
        self.assertIn("sync1", out["clock_samples"][6])
        self.assertTrue(any("after replay" in s for s in out["selected"]))
        self.assertTrue(
            any("input_data=" in s and "correlation only" in s for s in out["selected"])
        )
        self.assertTrue(out["proof"]["unproven"])
        self.assertTrue(any("before NBA" in s for s in out["selected"]))
        self.assertEqual([r["action"] for r in out["timeline"]], ["consume", "transform", "report"])
        out = self.ask(review=True, claims={"replay_time": 22, "physical_writer_accept_line": 4})
        self.assertEqual(out["completeness"]["contradicted"], ["replay_time"])
        self.assertEqual(out["completeness"]["unknown"], ["physical_writer_accept_line"])
        self.assertEqual(out["completeness"]["claim_status"], "contradicted")
        self.assertNotIn("untested_times", self.ask()["completeness"])
        self.assertEqual(self.ask()["completeness"]["claim_status"], "none")

    def test_missing_clock_phase_or_wrong_anchor_cannot_support_claims(self):
        for text in (
            TEXT.replace("anchor=17", "anchor=1"),
            TEXT.replace("s1=6 s2=6 empty=1", "s1=5 s2=6 empty=1"),
            TEXT.rsplit("ns=40", 1)[0],
        ):
            self.bind(text)
            out = self.ask(review=True, claims={"sync1_time": 28, "poll_error_time": 40})
            self.assertEqual(out["completeness"]["through_software"], "unconfirmed")
            self.assertEqual(out["completeness"]["claim_status"], "unknown")
            self.assertNotIn("clock_samples", out)
            self.assertTrue(out["clock_gaps"])

    def test_unobserved_consumption_missing_and_no_match(self):
        self.bind(TEXT, mapped=False)
        out = self.ask(review=True, claims={"consume_time": 22})
        self.assertIn("consumer", out["completeness"]["missing"])
        self.assertNotIn("clock_samples", out)
        self.assertEqual(out["proof"]["claims"]["consume_time"]["status"], "unknown")
        self.bind("ns=10 RESET\n")
        out = self.ask(review=True)
        self.assertEqual(out["status"], "no_match")
        self.assertIn("selected_replay", out["completeness"]["missing"])
        self.assertNotIn("selected", out)
        self.assertEqual(self.ask(check=True)["status"], "inconclusive")

    def test_check_matches_summary_and_does_not_leak_claims(self):
        detailed = self.ask(check=True)
        self.assertNotIn("proof", detailed)
        self.assertEqual(detailed["status"], "violated")
        expected = self.ask(review=True)["assertions"]
        for name, values in expected["rules"].items():
            actual = detailed["assertions"]["rules"][name]
            for field in ("triggers", "violations", "unknown"):
                self.assertEqual(actual[field], values[field])
        self.assertEqual(
            detailed["assertions"]["rules"]["replay_after_return"]["first_failure"]["time"], "20"
        )
        self.path.write_bytes(b"changed")
        self.assertEqual(self.ask(check=True)["status"], "stale")

    @patch("evidence._MAX_LINES", 9)
    def test_review_and_assertion_view_survive_continuation(self):
        for view in (dict(check=True), dict(review=True, claims={"source_pre_time": 23})):
            self.bind()
            out = self.ask(**view)
            self.assertEqual(out["status"], "indexing")
            for _ in range(10):
                if out["status"] not in ("indexing", "seeking"):
                    break
                args = out["next_call"]["arguments"]
                for k, v in view.items():
                    self.assertEqual(args[k], v)
                out = self.ask(**args)
            self.assertIn("assertions", out)
            if "review" in view:
                self.assertEqual(out["completeness"]["claim_status"], "supported")

    def test_invalid_view_combinations_fail_before_a_scan(self):
        for other in (
            dict(time="1"),
            dict(slot=0),
            dict(claims={}),
            dict(review=True),
            dict(clock_line=18),
        ):
            with self.assertRaises(ValueError):
                self.ask(check=True, **other)
        with self.assertRaises(ValueError):
            self.ask(review=1)
        self.assertIsNone(getattr(self.reader.capture, "transaction_scan", None))

    def test_sparse_packet_is_actionable_and_keeps_source(self):
        for budget in (500, 980, 2500, 4096, 14000):
            base = {"items": [{"text": "source data"}]}
            out = attach_evidence(self.reader.capture, "debug_start", {}, base.copy(), budget)
            self.assertLessEqual(len(protocol.encode(out).encode("utf8")), budget)
            packet = out.pop("transaction_evidence")
            self.assertEqual(out, base)
            self.assertEqual(packet["next_call"]["arguments"], {"review": True})
            if budget >= 4096:
                self.assertIn("clock_samples", packet["path"])

    def test_clock_polls_in_recorded_order(self):
        self.bind(
            TEXT.replace("reg=0x24 data=0 ", "reg=0x28 data=4 ").replace(
                "reg=0x28 data=0x4 ", "reg=0x24 data=0 "
            )
        )
        out = self.ask(review=True)
        self.assertIn("poll_error", out["clock_samples"][-2])
        self.assertIn("poll_done", out["clock_samples"][-1])
        self.assertIn("40 L", out["clock_samples"][-1])
