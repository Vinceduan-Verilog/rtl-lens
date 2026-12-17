"""Integration boundaries with small, standalone sampled captures."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from evidence import Source
from transaction_chain import chain, load_stages

RULES = """TAKE consume slot=a stream=0 data=b
DECODE transform data=w key=i
REPORT report key=k addr=p
"""
BASE = [
    "ns=1 ACCEPT slot=2 stream=0 id=4 addr=0x100",
    "ns=2 REPLAY slot=2 stream=0 data=9",
    "ns=3 RETURN id=4 data=8",
    "ns=4 RETIRE slot=2 stream=0",
    "ns=4 TAKE a=2 b=9",
    "ns=5 DECODE w=9 i=3",
    "ns=6 REPORT k=3 p=256",
]


def json_row(row):
    timestamp, event, *fields = row.split()
    return json.dumps(
        {
            "event": event,
            **{k: int(v, 0) for k, v in (f.split("=") for f in [timestamp] + fields)},
        }
    )


def observe(lines, use_json=False, time=None):
    with TemporaryDirectory() as directory:
        path = Path(directory) / ("samples.jsonl" if use_json else "samples.log")
        mapping = path.with_suffix(".map")
        mapping.write_text(RULES, encoding="utf-8")
        rows = [json_row(row) if use_json else row for row in lines]
        path.write_text("\n".join(rows) + "\n", encoding="utf-8")
        source = Source(path)
        source.chain_rules = load_stages(source, mapping)
        return chain(source, time=time)


def actions(out):
    return {event["action"]: event for event in out["timeline"]}


class ChainBoundaries(unittest.TestCase):
    def test_physical_order_does_not_determine_same_edge(self):
        for use_json in (True, False):
            for reverse in (True, False):
                with self.subTest(json=use_json, reverse=reverse):
                    edge = [row.replace("ns=5", "ns=4").replace("ns=6", "ns=4") for row in BASE[3:]]
                    if reverse:
                        edge.reverse()
                    out = observe(BASE[:3] + edge, use_json)
                    self.assertFalse(out["partial"], out["gaps"])
                    self.assertTrue(out["consume_observed"])
                    self.assertEqual(actions(out)["report"]["line"], 4 if reverse else 7)
                    self.assertEqual(actions(out)["consume"]["line"], 6 if reverse else 5)

    def test_return_can_precede_or_follow_retirement(self):
        for tick in ("1.5", "2", "3", "4", "5"):
            with self.subTest(tick=tick):
                lines = BASE.copy()
                lines[2] = "ns=" + tick + " RETURN id=4 data=8"
                lines.sort(key=lambda line: float(line.split()[0][3:]))
                out = observe(lines, time="4")
                self.assertTrue(out["consume_observed"], out["gaps"])
                self.assertEqual(actions(out)["return"]["time"], tick)
                self.assertEqual(actions(out)["return"]["data"], "0x8")
                self.assertEqual(actions(out)["consume"]["data"], "0x9")

    def test_reset_suppresses_same_edge_regardless_of_order(self):
        for pos, tick, blocked in ((4, 4, "consume"), (5, 5, "transform"), (6, 6, "report")):
            for insert_at in (pos, pos + 1):
                with self.subTest(tick=tick, at=insert_at):
                    lines = BASE.copy()
                    lines.insert(insert_at, f"ns={tick} RESET")
                    out = observe(lines, use_json=True)
                    self.assertNotIn(blocked, actions(out))
                    self.assertNotIn("report", actions(out))
                    self.assertTrue(out["partial"])

    def test_clipped_or_incomplete_edge(self):
        for bad in ("ns=4 TAKE a=2 b=9 " + "!" * 8192, "TAKE a=2 b=9"):
            with self.subTest(row=bad[:24]):
                out = observe(BASE[:5] + [bad] + BASE[5:])
                self.assertTrue(out["partial"])
                self.assertFalse(out["consume_observed"])
        with patch("transaction_chain._MAX_ROWS", 4):
            out = observe(BASE[:5] + [BASE[4]] + BASE[5:])
            self.assertTrue(out["partial"])
            self.assertFalse(out["consume_observed"])

    def test_regression_to_previously_seen_edge(self):
        for late, blocked in ((BASE[4], "consume"), ("ns=6 RESET", "report")):
            with self.subTest(late=late):
                out = observe(BASE + ["ns=7 NOTE", late])
                self.assertTrue(out["partial"])
                self.assertNotIn(blocked, actions(out))

    def test_early_nonfinal_beat_cannot_stand_in_for_consumption(self):
        lines = (
            BASE[:1]
            + [
                "ns=1.5 REPLAY slot=2 stream=0 data=9 last=0",
                "ns=1.8 RETURN id=4 data=3 last=0",
            ]
            + BASE[1:]
        )
        lines[4] = "ns=3 RETURN id=4 data=9"
        out = observe(lines)
        self.assertEqual(actions(out)["replay"]["last"], 0)
        self.assertFalse(out["consume_observed"])
        self.assertTrue(out["partial"])
