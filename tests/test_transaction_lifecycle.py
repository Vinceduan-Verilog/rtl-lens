"""Same-edge ownership, reuse boundaries and missing evidence in lifecycle summaries."""

import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import protocol
from snapshot_codec import dumps, loads
from transaction_chain import _milestones, chain
from transaction_lifecycle import lifecycle
from transaction_trace import _size

DEMO = Path(__file__).resolve().parents[1] / "dev" / "ownership"
TEXT = (DEMO / "chain.txt").read_text(encoding="utf8")
PREFIX = """ns=1 ACCEPT slot=7 id=9 stream=3
ns=2 PICK slot=7 busy=1
ns=3 ACCEPT slot=7 id=9 stream=3
ns=3 RETIRE slot=7 stream=3
ns=4 RESET
"""


def _points(source):
    return {row["action"]: row for row in source["timeline"]}


class LifecycleTests(unittest.TestCase):
    def capture(self, text=TEXT):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / "rows.log"
        path.write_bytes(text.encode())
        reader = SimpleNamespace()
        protocol.attach(reader, path, chain_map=DEMO / "chain.map")
        self.cap = reader.capture
        return chain(self.cap)

    def test_same_edge_reuse_then_actual_overlap(self):
        data = self.capture(PREFIX + TEXT)
        original = deepcopy(data)
        out = lifecycle(data)
        self.assertEqual(data, original)
        self.assertLessEqual(_size(out), 2048)
        risk = out["first_pick_risk"]
        self.assertEqual((risk["old_id"], risk["new_id"]), (9, 9))
        self.assertEqual(risk["old_at_accept"], "retires_same_edge")
        self.assertFalse(risk["overlap_at_accept"])
        overlap = out["first_overlap"]
        self.assertEqual((overlap["time"], overlap["old_retire"]), ("13", "16"))
        self.assertTrue(overlap["overlap_at_accept"])
        self.assertEqual(overlap["old_at_accept"], "live")
        self.assertEqual(1, overlap["live_before_accept"])
        self.assertEqual(out["release"]["released_addr"], "0x100")
        self.assertEqual(out["release"]["survivor_addr"], "0x240")
        self.assertIn("rtl_check", out["release"])
        self.assertTrue(out["release"]["survivor_is_previous"])
        self.assertEqual(out["reuse"]["previous_at_accept"], "live")
        self.assertEqual(out["reuse"]["busy"], 0)
        self.assertTrue(out["reuse"]["previous_returns_on_pick"])
        self.assertEqual(out["reuse"]["previous_last"], 1)
        replay = out["replay"]
        self.assertEqual(replay["relative_to_return"], "early")
        self.assertTrue(replay["matches_previous"])
        self.assertFalse(replay["matches_return"])
        self.assertTrue(replay["previous_retires_same_edge"])
        self.assertIn("NBA", out["rtl_check"])
        self.assertNotIn("raw", str(out))
        data["timeline"].reverse()
        self.assertEqual(lifecycle(data), out)

    def test_first_risk_tracks_actual_fifo_pick_and_reset(self):
        text = """ns=1 PICK slot=7
ns=2 ACCEPT slot=7 id=8 stream=0
ns=3 PICK slot=7
ns=4 PICK slot=7
ns=5 RETIRE slot=7 stream=0
ns=6 ACCEPT slot=7 id=3 stream=2
ns=7 ACCEPT slot=7 id=4 stream=1
"""
        risk = lifecycle(self.capture(text))["first_pick_risk"]
        self.assertEqual(risk["new_id"], 3)
        self.assertEqual(risk["old_at_accept"], "retired_before")
        risk = lifecycle(self.capture(text.replace("ns=5 RETIRE slot=7 stream=0", "ns=5 RESET")))[
            "first_pick_risk"
        ]
        self.assertNotIn("new_id", risk)
        self.assertIsNone(risk["old_at_accept"])

    def test_representative_retires_but_another_owner_survives(self):
        text = """ns=1 ACCEPT slot=4 id=2 stream=0
ns=2 ACCEPT slot=4 id=3 stream=1
ns=3 PICK slot=4
ns=4 RETIRE slot=4 stream=0
ns=4 ACCEPT slot=4 id=5 stream=2
"""
        risk = lifecycle(self.capture(text))["first_pick_risk"]
        self.assertEqual(risk["old_at_accept"], "retires_same_edge")
        self.assertEqual(risk["live_before_accept"], 1)
        self.assertTrue(risk["overlap_at_accept"])

    def test_snapshot_with_and_without_paired_accept(self):
        data = self.capture(PREFIX + TEXT)
        scan = self.cap.transaction_scan
        restored = loads(dumps(scan))
        self.assertEqual(_milestones(restored.stream.ledger), data["first_observations"])
        risk = restored.stream.ledger.examples["pick_risk"][0]
        del risk["accepted"], risk["live_before_accept"]
        data["first_observations"] = _milestones(loads(dumps(restored)).stream.ledger)
        out = lifecycle(data)
        self.assertIsNone(out["first_pick_risk"]["old_at_accept"])
        self.assertNotIn("overlap_at_accept", out["first_pick_risk"])
        self.assertTrue(out["first_overlap"]["overlap_at_accept"])

    def test_exact_edges_beats_and_missing_responses(self):
        source = self.capture()
        points = _points(source)
        points["return"]["time"] = "20.000000000000000000"
        self.assertEqual(lifecycle(source)["replay"]["relative_to_return"], "same_edge")
        points["return"]["time"] = "20.000000000000000001"
        self.assertEqual(lifecycle(source)["replay"]["relative_to_return"], "early")
        points["return"]["time"] = "19.999999999999999999"
        self.assertEqual(lifecycle(source)["replay"]["relative_to_return"], "after_return")
        points["previous_return"]["beat"] = 2
        points["return"]["beat"] = True
        out = lifecycle(source)
        self.assertIsNone(out["replay"]["relative_to_return"])
        self.assertIsNone(out["replay"]["matches_previous"])
        self.assertIsNone(out["replay"]["matches_return"])
        self.assertNotIn("rtl_check", out)
        points["return"]["beat"] = 1
        source["timeline"].append(points["return"])
        self.assertIsNone(lifecycle(source)["replay"]["relative_to_return"])

    def test_many_releases_and_reused_identity(self):
        source = self.capture()
        context = source["release_context"]
        context["remaining"]["accept"]["line"] += 1
        self.assertFalse(lifecycle(source)["release"]["survivor_is_previous"])
        context["survivors"] = 2
        self.assertNotIn("release", lifecycle(source))
        context["survivors"] = 1
        _points(source)["retire_with_survivor"]["releases"] = 2
        self.assertNotIn("release", lifecycle(source))

    def test_other_early_read_needs_a_separate_causal_check(self):
        text = (
            TEXT
            + """ns=25 ACCEPT slot=6 id=2 stream=4
ns=26 REPLAY slot=6 stream=4 data=1
ns=27 RETURN id=2 data=2
"""
        )
        source = self.capture(text)
        other = lifecycle(source)["other_early_replays"][0]
        self.assertEqual((other["replay"], other["paired_return"]), ("26", "27"))
        self.assertEqual(other["link"], "unproven")
        self.assertFalse(other["matches_return"])
        source["other_early_replays"][0]["paired_return"]["time"] = "26"
        self.assertNotIn("other_early_replays", lifecycle(source))

    def test_hostile_input_and_no_selection(self):
        source = self.capture()
        for row in source["timeline"]:
            row["raw"] = "injected"
        source["proof"] = {"links": {"matches_previous": "injected"}}
        source["release_context"]["remaining"]["addr"] = "injected"
        source["timeline"].extend([{"action": []}, None])
        points = {r["action"]: r for r in source["timeline"] if r and type(r["action"]) is str}
        points["previous_return"]["data"] = "0x" + "f" * 10000
        points["return"]["time"] = "NaN"
        points["previous_retire"]["line"] = False
        out = lifecycle(source)
        self.assertNotIn("injected", str(out))
        self.assertNotIn("rtl_check", out)
        self.assertIsNone(out["replay"]["matches_previous"])
        self.assertIsNone(out["replay"]["relative_to_return"])
        self.assertIsNone(out["replay"]["previous_retires_same_edge"])
        for status in ("stale", "indexing", "seeking", "no_match"):
            source["status"] = status
            self.assertNotIn("replay", lifecycle(source))
        for bad in (None, [], {"status": "found", "timeline": {}, "transaction": None}):
            self.assertTrue(lifecycle(bad)["gaps"])
