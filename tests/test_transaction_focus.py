"""Time-ranked evidence from ledger events, including late confirmations."""

import unittest
from decimal import Decimal, localcontext
from pathlib import Path
from unittest.mock import patch

from ownership import Ledger
from transaction_focus import Focus
from transaction_trace import _Samples, _size

DEMO = Path(__file__).resolve().parents[1] / "dev" / "ownership" / "transactions.txt"


def observe(time, text, **args):
    ledger = Ledger()
    ledger.observer = focus = Focus(time, **args)
    stream = _Samples(ledger, "log", {})
    for line, row in enumerate(text.strip().splitlines(), 1):
        timestamp = row.split()[0].split("=")[-1]
        stream.visit({"line": line, "time": timestamp, "text": row})
    stream.commit()
    if stream.errors or ledger.stopped:
        raise AssertionError(stream.errors)
    return focus.result()


class FocusTests(unittest.TestCase):
    def test_retirement_after_response_recovers_displaced_mismatch(self):
        text = """
1 ACCEPT id=1 stream=0 slot=1
2 REPLAY stream=0 slot=1 data=8
3 RETURN id=1 data=9
4 ACCEPT id=2 stream=1 slot=2
5 REPLAY stream=1 slot=2 data=10
6 RETURN id=2 data=11
7 RETIRE stream=0 slot=1
8 RETIRE stream=1 slot=2
"""
        at = observe("7", text)
        self.assertEqual([r["id"] for r in at["candidates"]], [1, 2])
        self.assertEqual([r["retired_by_time"] for r in at["candidates"]], [True, False])
        self.assertIn("consumption", at["ranking"])
        self.assertEqual(at["witness"]["next_call"]["arguments"]["start"], "2")
        for target, first in (("6.9", 2), ("7", 1), ("7.1", 1), ("8", 2)):
            row = observe(target, text, limit=1)["candidates"][0]
            self.assertEqual(row["id"], first)
        # Retired early reads with equal or missing data get no mismatch preference.
        for value in ("data=8", ""):
            match = observe("7", text.replace("data=9", value), limit=1)
            self.assertEqual(match["candidates"][0]["id"], 2)
        # A response before replay yields an ordinary, confirmed data mismatch.
        swapped = text.replace(
            "2 REPLAY stream=0 slot=1 data=8\n3 RETURN id=1 data=9",
            "2 RETURN id=1 data=9\n3 REPLAY stream=0 slot=1 data=8",
        )
        row = observe("7", swapped, limit=1)["candidates"][0]
        self.assertEqual(row["kind"], "replay_mismatch")
        self.assertTrue(row["retired_by_time"])

    def test_reused_ids_after_flush_and_reset_cannot_promote_old_mismatch(self):
        ledger = Ledger()
        ledger.observer = focus = Focus("100", limit=1)
        with patch("transaction_focus._MAX", 2):
            for base in range(0, 50, 5):
                ledger.step(
                    str(base),
                    [{"kind": "accept", "id": 1, "stream": 0, "slot": 0, "line": base + 1}],
                )
                ledger.step(
                    str(base + 1),
                    [{"kind": "replay", "stream": 0, "slot": 0, "line": base + 2, "data": 1}],
                )
                ledger.step(
                    str(base + 2), [{"kind": "return", "id": 1, "line": base + 3, "data": 2}]
                )
                ledger.step(str(base + 3), [{"kind": "flush", "line": base + 4}])
                ledger.step(str(base + 4), [{"kind": "reset", "line": base + 5}])
                self.assertLessEqual(len(focus.waiting), 2)
        ledger.step("51", [{"kind": "accept", "id": 1, "stream": 0, "slot": 0, "line": 52}])
        ledger.step("52", [{"kind": "retire", "stream": 0, "slot": 0, "line": 53}])
        row = focus.result()["candidates"][0]
        self.assertEqual(row["accept"]["line"], 46)
        self.assertFalse(row["retired_by_time"])
        self.assertNotIn("retire", row)

    def test_diverse_context_and_direct_lookup(self):
        text = DEMO.read_text(encoding="utf8")
        out = observe("20", text)
        rows = out["candidates"]
        self.assertEqual(
            [r["kind"] for r in rows],
            ["replay_early", "overlap", "retire_with_survivor", "retire"],
        )
        replay, overlap, retirement, normal = rows
        self.assertEqual(replay["accept"], {"time": "18", "line": 10})
        self.assertEqual(replay["relation"], "at")
        self.assertEqual(replay["retire"]["line"], 15)
        self.assertEqual(overlap["previous"]["accept"]["line"], 4)
        self.assertEqual(retirement["survivor"]["accept"], overlap["accept"])
        self.assertEqual(normal["return"]["data"], "0x1c")
        self.assertEqual(out["next_call"], out["witness"]["next_call"])
        self.assertEqual(out["next_call"]["arguments"]["from_line"], 13)
        self.assertEqual(observe("20", text, slot=3), {"candidates": []})

    def test_late_confirmation_ranks_by_replay_time_and_excludes_future_fault(self):
        out = observe(
            "46.3",
            """
10.3 ACCEPT id=4 stream=1 slot=2
16.3 REPLAY stream=1 slot=2 data=32
35.3 ACCEPT id=7 stream=0 slot=1
36.3 REPLAY stream=0 slot=1 data=33
37.3 RETURN id=7 data=34
46.3 ACCEPT id=2 stream=2 slot=0
46.4 REPLAY stream=2 slot=0 data=9
46.5 RETURN id=2 data=10
47.3 RETURN id=4 data=35
""",
        )
        a, b, c = out["candidates"]
        self.assertEqual([a["time"], b["time"]], ["36.3", "16.3"])
        self.assertEqual([Decimal(a["distance"]), Decimal(b["distance"])], [10, 30])
        self.assertEqual((a["id"], a["slot"], a["stream"]), (7, 1, 0))
        self.assertEqual(b["return"]["time"], "47.3")
        self.assertFalse(b["matches_return"])
        self.assertEqual(c["kind"], "accept")
        self.assertEqual(out["witness"]["next_call"]["arguments"]["start"], "36.3")

    def test_same_edge_and_ordinary_multibeat_pairing(self):
        text = """
1 ACCEPT id=1 stream=0 slot=3
2 RETURN id=1 last=0 data=0
2.00 REPLAY stream=0 slot=3 last=0 data=0
3 RETURN id=1 data=11
5 REPLAY stream=0 slot=3 data=12
"""
        same = observe("2", text)
        self.assertEqual(same["candidates"][0]["kind"], "replay_same_edge")
        self.assertNotIn("witness", same)
        before = observe("4", text)["candidates"][0]
        self.assertEqual(before["kind"], "return")
        self.assertEqual(before["beat"], 2)
        self.assertEqual(before["replay"]["data"], "0xc")
        self.assertNotIn("matches_return", before)
        after = observe("6", text)
        self.assertNotIn("witness", after)
        row = after["candidates"][0]
        self.assertEqual(row["kind"], "replay_mismatch")
        self.assertEqual(row["return"]["data"], "0xb")
        self.assertEqual(row["beat"], 2)
        simultaneous = observe("3", text.replace("5 REPLAY", "3 REPLAY"))
        self.assertEqual(simultaneous["candidates"][0]["kind"], "replay_mismatch")
        self.assertNotIn("witness", simultaneous)

    def test_live_confirmation_across_observation_boundary(self):
        for attach_early in (True, False):
            ledger = Ledger()
            self.assertNotIn("observer", vars(ledger))
            focus = Focus("2", slot=0)
            ledger.step("1", [{"kind": "accept", "id": 1, "stream": 0, "slot": 0, "line": 1}])
            if attach_early:
                ledger.observer = focus
            ledger.step("2", [{"kind": "replay", "stream": 0, "slot": 0, "line": 2, "data": 42}])
            ledger.step("3", [{"kind": "retire", "stream": 0, "slot": 0, "line": 3}])
            before = focus.result()
            ledger.observer = focus
            ledger.step("4", [{"kind": "return", "id": 1, "line": 4, "data": 42}])
            if attach_early:
                self.assertNotIn("witness", before)
                self.assertEqual(before["candidates"][0]["kind"], "replay_unconfirmed")
                self.assertNotIn("return", before["candidates"][0])
            after = focus.result()
            self.assertEqual(len(after["candidates"]), 1)
            self.assertEqual(after["candidates"][0]["kind"], "replay_early")
            self.assertTrue(after["witness"]["matches_return"])
            self.assertEqual(after, focus.result())

    def test_previous_beat_two_and_late_retirement(self):
        out = observe(
            "7",
            """
1 ACCEPT id=1 stream=0 slot=2
2 RETURN id=1 data=10 last=0
3 RETURN id=1 data=11
4 ACCEPT id=2 stream=1 slot=2
5 RETURN id=2 data=20 last=0
6 REPLAY stream=1 slot=2 data=20 last=0
7 REPLAY stream=1 slot=2 data=11
8 RETIRE stream=0 slot=2
9 RETURN id=2 data=21
""",
        )
        row = out["candidates"][0]
        self.assertEqual(row["previous"]["return"]["line"], 3)
        self.assertEqual(row["return"]["line"], 9)
        self.assertEqual(row["beat"], 2)
        self.assertTrue(row["matches_previous"])
        actions = {r["action"]: r["line"] for r in out["witness"]["timeline"]}
        self.assertEqual(actions["previous_return"], 3)
        self.assertEqual(actions["previous_retire"], 8)

    def test_untrusted_pairing_and_reset(self):
        for suffix in ("ns=3 RESET", "3 RETURN id=1 slot=2\n4 RETURN id=1 slot=0"):
            text = f"1 ACCEPT id=1 stream=0 slot=0\n2 REPLAY stream=0 slot=0 data=42\n{suffix}"
            out = observe("4", text)
            self.assertNotIn("witness", out)
            row = out["candidates"][0]
            self.assertEqual(row["kind"], "replay_unconfirmed")
            self.assertNotIn("matches_return", row)
            self.assertNotIn("return", row)

    def test_slot_filter_preserves_fifo_and_second_beat_at_retirement(self):
        out = observe(
            "6",
            """
1 ACCEPT id=1 stream=0 slot=0
2 ACCEPT id=1 stream=1 slot=1
3 RETURN id=1 data=3
4 RETURN id=1 data=4 last=0
5 REPLAY stream=1 slot=1 data=4 last=0
6 RETIRE stream=1 slot=1
6 RETURN id=1 data=6
""",
            slot=1,
        )
        self.assertEqual(len(out["candidates"]), 1)
        row = out["candidates"][0]
        self.assertEqual(row["kind"], "return")
        self.assertEqual(row["beat"], 2)
        self.assertEqual(row["return"]["data"], "0x6")
        self.assertEqual(row["accept"]["line"], 2)
        self.assertNotIn("replay", row)

    def test_exact_decimal_rank_and_strict_input(self):
        for invalid in ("", "0.", "-1", "1e1", "nan", " 1", "０", "9" * 33, 2, False):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                Focus(invalid)
        for args in ({"limit": 7}, {"limit": True}, {"slot": -1}, {"slot": False}):
            with self.assertRaises(ValueError):
                Focus("1", **args)
        prefix = "9" * 32 + "." + "0" * 17
        text = f"{prefix}1 ACCEPT id=1 stream=0 slot=0\n{prefix}2 ACCEPT id=2 stream=2 slot=2"
        with localcontext() as ctx:
            ctx.prec = 6
            row = observe(prefix + "3", text, limit=1)["candidates"][0]
        self.assertEqual(row["id"], 2)
        self.assertEqual(row["distance"], "0.000000000000000001")
        self.assertEqual(observe("0", text)["candidates"][0]["relation"], "after")

    def test_storage_and_json_bound(self):
        ledger = Ledger()
        ledger.observer = focus = Focus("9" * 32, limit=6)
        data = 2**256 - 1
        tag = 2**53 - 1
        for i in range(100):
            slot = tag - 1
            stream = tag - 2
            for j, evt in enumerate(
                [
                    {"kind": "pick", "slot": slot, "busy": 0},
                    {"kind": "accept", "slot": slot, "stream": stream, "id": tag, "addr": data},
                    {"kind": "replay", "slot": slot, "stream": stream, "data": data},
                    {"kind": "return", "id": tag, "data": data - 1},
                    {"kind": "retire", "slot": slot, "stream": stream},
                ]
            ):
                line = 5 * i + j + 1
                ledger.step(f"{line:032}.{'0' * 18}", [dict(evt, line=line)])
        self.assertLessEqual(sum(map(len, focus.bins.values())), 60)
        out = focus.result()
        self.assertLessEqual(_size(out), 10500)
        self.assertTrue(out["truncated"])
        self.assertEqual(out["candidates"][0]["line"], 498)
