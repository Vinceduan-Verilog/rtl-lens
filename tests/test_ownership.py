"""Synthetic event streams for independent ownership and response accounting."""

import json
import random
import unittest
from unittest.mock import patch

from ownership import Ledger


def pick(slot=7, **fields):
    return {"kind": "pick", "slot": slot, **fields}


def accept(slot=7, stream=3, tag=5, **fields):
    return {"kind": "accept", "slot": slot, "stream": stream, "id": tag, **fields}


def response(tag=5, **fields):
    return {"kind": "return", "id": tag, **fields}


def replay(slot=7, stream=3, **fields):
    return {"kind": "replay", "slot": slot, "stream": stream, **fields}


def retire(slot=7, stream=3):
    return {"kind": "retire", "slot": slot, "stream": stream}


def run(*edges, reverse=False, **options):
    ledger = Ledger(**options)
    line = 0
    for time, edge in enumerate(edges, 1):
        rows = [dict(e, line=i) for i, e in enumerate(edge, line + 1)]
        line += len(rows)
        ledger.step(str(time), rows[::-1] if reverse else rows)
    return ledger.finish()


class Ownership(unittest.TestCase):
    def test_pick_before_retirement_need_not_overlap(self):
        events = [
            [accept()],
            [response()],
            [pick(busy=1)],
            [accept(), retire()],
            [pick(busy=0), retire()],
        ]
        result = run(*events)
        self.assertEqual(result, run(*events, reverse=True))
        counts = result["counts"]
        self.assertFalse(result["partial"])
        self.assertEqual(counts["pick_busy"], 1)
        self.assertEqual(counts["pick_released"], 1)
        self.assertEqual(counts["overlap"], 0)
        self.assertEqual(counts["live_end"], 0)
        self.assertEqual(counts["bus_end"], 1)
        self.assertEqual(result["examples"]["pick_busy"][0]["owner"]["retire"]["time"], "4")

    def test_all_stream_releases_apply_before_decisions(self):
        result = run(
            [accept()],
            [accept(stream=8, tag=9)],
            [retire(), retire(stream=8), pick(busy=1), accept()],
            [accept(9, 2, 10)],
            [retire(9, 2), retire(), pick(busy=1)],
        )
        self.assertEqual(result["issues"], {})
        items = result["examples"]["pick_released"]
        self.assertEqual([x["releases"] for x in items], [2, 1])
        self.assertEqual(items[1]["retired"]["slot"], 7)
        self.assertEqual(result["counts"]["retire_with_survivor"], 0)
        self.assertEqual(result["counts"]["overlap"], 1)

    def test_same_line_channels_have_no_implicit_order(self):
        def capture(rows):
            ledger = Ledger()
            ledger.step("1", [dict(accept(), line=1)])
            ledger.step("2", [dict(accept(stream=4, tag=6), line=2)])
            ledger.step("3", [dict(e, line=3) for e in rows])
            return ledger.finish()

        rows = [retire(), retire(stream=4), pick(busy=1)]
        self.assertEqual(capture(rows), capture(rows[::-1]))

    def test_shared_slot_lost_bit_and_stale_beat_then_late_drain(self):
        edges = [
            [accept(tag=1)],
            [accept(stream=2, tag=9, addr=11), response(1)],
            [retire()],
            [pick(busy=0), response(9, data=23)],
            [accept(stream=4, tag=2, addr=12), replay(stream=2, data=23)],
            [replay(stream=4, data=23), retire(stream=2)],
            [{"kind": "flush"}, response(2, data=19)],
            [accept()],
            [response()],
        ]
        result = run(*edges)
        self.assertEqual(result, run(*edges, reverse=True))
        self.assertEqual(result["issues"], {})
        counts = result["counts"]
        self.assertEqual(counts["retire_with_survivor"], 2)
        self.assertEqual(counts["overlap_other_id"], 2)
        self.assertEqual(counts["pick_clear"], 1)
        self.assertEqual(counts["live_end"], 0)
        self.assertEqual(counts["bus_end"], 0)
        self.assertEqual(counts["replay_unconfirmed"], 0)
        self.assertEqual(counts["replay_mismatch"], 1)
        self.assertEqual(counts["replay_early"], 1)
        item = result["examples"]["replay_early"][0]
        self.assertEqual(item["owner"]["pick"]["retire_with_survivor"]["time"], "3")
        self.assertEqual(item["owner"]["addr"], "0xc")
        self.assertEqual(item["previous"]["return"]["time"], "4")
        self.assertEqual(item["previous"]["retire"]["time"], "6")
        self.assertTrue(item["matches_previous"])
        self.assertFalse(item["matches_return"])
        self.assertEqual(item["return"]["data"], "0x13")
        self.assertEqual(item["return"]["time"], "7")
        self.assertEqual(json.loads(json.dumps(result)), result)

    def test_full_id_fifo_cross_id_reordering_and_slot_filter(self):
        edges = [
            [accept(8)],
            [accept()],
            [accept(4, 1, 6)],
            [response(6, slot=4, data=0)],
            [response(data=8, last=0), replay(4, 1, data=0)],
            [response(data=9), replay(8, data=8, last=0)],
            [replay(8, data=9), retire(4, 1)],
            [retire(8), replay(data=11), response(data=11)],
            [retire()],
        ]
        for slot in (None, 7):
            result = run(*edges, slot=slot)
            self.assertEqual(result["issues"], {})
            counts = result["counts"]
            self.assertEqual(counts["replay_same_edge"], 1)
            self.assertEqual(counts["replay_mismatch"], 0)
            self.assertEqual(counts["return"], 1 if slot else 4)
            self.assertEqual(counts["peak_live"], 1 if slot else 3)
            self.assertEqual(counts["bus_end"], 0)
            self.assertEqual(counts["live_end"], 0)

    def test_multibeat_replay_ahead_then_behind(self):
        result = run(
            [accept()],
            [replay(data=10, last=0)],
            [replay(data=11, last=0)],
            [response(data=10, last=0)],
            [response(data=17, last=0)],
            [response(data=23)],
            [replay(data=23), retire()],
        )
        self.assertEqual(result["issues"], {})
        early = result["examples"]["replay_early"]
        self.assertEqual([e["beat"] for e in early], [1, 2])
        self.assertEqual([e["matches_return"] for e in early], [True, False])
        self.assertEqual(result["examples"]["replay_mismatch"][0]["return"]["beat"], 2)

    def test_unknown_data_missing_response_and_reset(self):
        result = run(
            [accept()],
            [replay()],
            [{"kind": "reset"}, response(data=5)],
            [accept()],
            [replay(data=1)],
            [response()],
            [retire(), pick(busy=1)],
        )
        self.assertEqual(result["counts"]["replay_unconfirmed"], 1)
        self.assertEqual(result["counts"]["replay_early"], 1)
        self.assertEqual(result["counts"]["replay_mismatch"], 0)
        item = result["examples"]["replay_early"][0]
        self.assertNotIn("matches_return", item)
        self.assertNotIn("previous", item)
        self.assertNotIn("return", result["examples"]["replay_unconfirmed"][0])

    def test_snapshot_does_not_change_after_late_return(self):
        ledger = Ledger()
        ledger.step("0.1", [dict(accept(), line=1)])
        ledger.step("0.2", [dict(replay(), line=2)])
        before = ledger.finish()
        self.assertEqual(ledger.finish(), before)
        ledger.step("0.3", [dict(response(), line=3)])
        self.assertEqual(ledger.finish()["counts"]["replay_early"], 1)
        self.assertEqual(ledger.finish()["counts"]["replay_unconfirmed"], 0)
        self.assertEqual(before["counts"]["replay_early"], 0)
        self.assertNotIn("return", before["examples"]["replay_unconfirmed"][0]["owner"])

    def test_overlap_partitions_and_pending_pick(self):
        result = run(
            [pick()],
            [pick(), accept()],
            [accept()],
            [accept(tag=8)],
            [accept(tag=8), pick()],
        )
        self.assertEqual(result["issues"], {})
        counts = result["counts"]
        self.assertEqual(counts["pick_pending"], 1)
        self.assertEqual(counts["pick_unknown"], 1)
        self.assertEqual(counts["overlap"], 3)
        self.assertEqual(counts["overlap_mixed_id"], 1)
        self.assertEqual(counts["overlap_same_id"], 1)
        self.assertEqual(counts["overlap_other_id"], 1)

    def test_pagination_counts_all_and_confirmed_order(self):
        edges = [
            [accept()],
            [accept(1, 2, 8), replay()],
            [replay(1, 2)],
            [response(8)],
            [response()],
        ]
        result = run(*edges, limit=1, category="replay_early", offset=1)
        self.assertEqual(result["counts"]["replay_early"], 2)
        self.assertEqual(list(result["examples"]), ["replay_early"])
        self.assertEqual(result["examples"]["replay_early"][0]["time"], "2")
        self.assertEqual(run(*edges, slot=1)["counts"]["replay_early"], 1)
        self.assertEqual(run(*edges, offset=2)["examples"]["replay_early"], [])

    def test_unmatched_and_wrong_slot_do_not_pop_or_release(self):
        result = run(
            [accept()],
            [retire(4), response(slot=2), replay(1)],
            [retire(stream=8), pick(busy=1)],
            [response(), retire(), replay()],
        )
        self.assertTrue(result["partial"])
        self.assertEqual(len(result["issues"]), 4)
        self.assertEqual(result["counts"]["pick_risk"], 1)
        self.assertEqual(result["counts"]["replay_same_edge"], 1)
        self.assertEqual(result["counts"]["live_end"], 0)
        self.assertEqual(result["counts"]["bus_end"], 0)

    def test_ambiguous_edge_commits_nothing_and_waits_for_reset(self):
        for kind, rows in (
            ("accept", [accept(8), accept()]),
            ("return", [response(), response()]),
            ("replay", [replay(), replay()]),
            ("retire", [retire(), retire()]),
        ):
            result = run([pick(), *rows], [accept()], [{"kind": "reset"}], [accept()])
            self.assertEqual(result["issues"], {"ambiguous_" + kind: 1})
            self.assertEqual(result["counts"]["pick"], 0)
            self.assertEqual(result["counts"]["accept"], 1)

    def test_last_mismatch_never_consumes_next_request(self):
        result = run(
            [accept()],
            [accept(), replay(last=0)],
            [replay()],
            [response()],
            [response(data=5), replay(data=5)],
        )
        self.assertEqual(result["issues"], {"last_mismatch": 1})
        self.assertEqual(result["counts"]["replay_unconfirmed"], 1)
        self.assertEqual(result["counts"]["replay_same_edge"], 1)

    def test_retire_after_nonfinal_replay_is_partial(self):
        result = run([accept()], [replay(last=0)], [retire()])
        self.assertTrue(result["partial"])
        self.assertEqual(result["issues"], {"retire_before_replay_last": 1})
        self.assertEqual(result["counts"]["live_end"], 0)
        self.assertEqual(result["counts"]["replay_unconfirmed"], 1)

    def test_capacity_stops_before_partial_edge_even_with_slot_filter(self):
        with patch("ownership._MAX", 10):
            result = run(*([[accept()]] * 10), [accept(), pick()], [retire()])
            self.assertEqual(result["counts"]["peak_live"], 10)
            self.assertEqual(result["counts"]["pick"], 0)
            self.assertEqual(result["counts"]["retire"], 0)
            self.assertEqual(result["issues"], {"state_limit": 1})
            self.assertTrue(result["stopped"])
            self.assertTrue(run(*([[accept()]] * 11), slot=99)["partial"])

    def test_independent_random_stream_model(self):
        rng = random.Random(45)
        orders = [[] for _ in range(5)]
        ledger = Ledger(limit=1)
        risk = overlap = peak = 0
        for time in range(1, 501):
            rows = []
            for stream, order in enumerate(orders):
                if order and rng.random() < 0.20:
                    rows.append(retire(order.pop(0), stream))
            choice, new = rng.randrange(4), rng.randrange(4)
            risk += any(choice in order for order in orders)
            overlap += any(new in order for order in orders)
            stream = rng.randrange(5)
            rows.extend((pick(choice), accept(new, stream, rng.randrange(3))))
            orders[stream].append(new)
            peak = max(peak, sum(map(len, orders)))
            rng.shuffle(rows)
            ledger.step(str(time), [dict(row, line=i) for i, row in enumerate(rows, 1)])
        result = ledger.finish()
        self.assertEqual(result["issues"], {})
        self.assertEqual(result["counts"]["pick_risk"], risk)
        self.assertEqual(result["counts"]["overlap"], overlap)
        self.assertEqual(result["counts"]["peak_live"], peak)
        self.assertTrue(all(len(page) <= 1 for page in result["examples"].values()))
