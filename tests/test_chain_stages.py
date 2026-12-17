"""Downstream evidence never fills gaps using retirement or data alone."""

import json
import unittest

from chain_stages import link, parse_map, relevant

CONSUME = "TAKE,TAKEN consume slot=bank stream=channel data=value if=fire"
MAP = CONSUME + "; DECODE transform data=word key=index\nREPORT report key=idx addr=ptr"
TAKE = "TAKE bank=3 channel=1 value=7 fire=1"
DECODE = "DECODE word=0x7 index=13"
REPORT = "REPORT idx=13 ptr=0x100"
CANDIDATE = {
    "stream": 1,
    "slot": 3,
    "id": 6,
    "addr": "0x100",
    "accept": {"time": "1", "line": 1},
    "replay": {"time": "2", "line": 2, "beat": 2, "last": 1, "data": "0x7"},
    "retire": {"time": "3", "line": 3},
}


def rows(*entries):
    return [
        {"line": n, "time": str(time), "text": text} for n, (time, text) in enumerate(entries, 4)
    ]


def check(*entries, mapping=MAP, **changes):
    return link(parse_map(mapping), dict(CANDIDATE, **changes), rows(*entries))


class StageTests(unittest.TestCase):
    def test_map(self):
        for text in (
            "",
            "A transform data=x",
            "A consume slot=i stream=s",
            CONSUME * 2,
            CONSUME + " if=f",
            CONSUME + " id=1",
            CONSUME + " id=run()",
            CONSUME + "; TAKE report key=x",
            CONSUME + "; A report data=x",
            CONSUME + "; RESET transform data=d",
            CONSUME + "#" * 4096,
            CONSUME.replace("channel", "9999999999999999"),
            CONSUME.replace("TAKE,TAKEN", ",".join("A" + str(i) for i in range(33))),
        ):
            with self.subTest(text=text[:70]), self.assertRaises(ValueError):
                parse_map(text)

    def test_same_tick_and_final_beat(self):
        out = check((3, REPORT), ("3.00", DECODE), (3, TAKE))
        self.assertEqual(out["gaps"], [])
        self.assertTrue(out["consume_observed"])
        self.assertEqual([s["line"] for s in out["stages"]], [6, 5, 4])
        self.assertEqual(out["stages"][0]["data"], "0x7")
        self.assertEqual(out["stages"][1]["raw"], DECODE)
        self.assertEqual(out["stages"][2]["addr"], "0x100")

    def test_missing_evidence(self):
        for changes in ({"last": 0}, {"last": "x"}, {"time": "4"}, {"data": "0xX"}):
            replay = dict(CANDIDATE["replay"], **changes)
            self.assertFalse(check((3, TAKE), replay=replay)["consume_observed"])
        self.assertFalse(check((3, TAKE), retire=None)["consume_observed"])
        self.assertFalse(check((2, TAKE), (4, TAKE))["consume_observed"])
        self.assertFalse(check((3, DECODE), (4, REPORT))["consume_observed"])
        for bad in ("bank=2", "channel=2", "value=x", "value=6", "fire=x", "fire=0"):
            altered = " ".join(
                bad if w.split("=")[0] == bad.split("=")[0] else w for w in TAKE.split()
            )
            self.assertFalse(check((3, altered))["consume_observed"])

    def test_json_constant_and_no_enable(self):
        rule = parse_map("TAKE consume slot=a stream=1 id=b data=c # observed transfers")
        samples = rows(
            (3, json.dumps({"event": "TAKE", "a": 3, "b": 6, "c": "0b111", "d": "!" * 500}))
        )
        self.assertTrue(relevant(rule, samples[0]))
        out = link(rule, CANDIDATE, iter(samples))
        self.assertEqual(out["gaps"], [])
        self.assertEqual(len(out["stages"][0]["raw"]), 360)
        self.assertFalse(link(rule, dict(CANDIDATE, id=7), samples)["consume_observed"])

    def test_ambiguity_and_conflicts(self):
        for first, second, count in (
            (TAKE, TAKE, 0),
            (TAKE, TAKE + " value=7", 0),
            (TAKE, TAKE.replace("fire=1", "fire=X"), 0),
        ):
            self.assertEqual(len(check((3, first), (3, second))["stages"]), count)
        for blocker in (TAKE, "DECODE word=3 index=13", "DECODE word=7 index=Z", REPORT):
            out = check((3, TAKE), (4, blocker), (5, DECODE), (6, REPORT))
            self.assertTrue(out["gaps"])
            self.assertEqual(len(out["stages"]), 1)
        for blocker in (
            "REPORT idx=14 ptr=256",
            "REPORT idx=13 ptr=0",
            "REPORT idx=x ptr=256",
            DECODE,
            TAKE,
        ):
            out = check((3, TAKE), (4, DECODE), (5, blocker), (6, REPORT))
            self.assertEqual(len(out["stages"]), 2)
        out = check((3, TAKE), (4, DECODE), (5, REPORT), (5, REPORT))
        self.assertEqual(len(out["stages"]), 2)

    def test_disjoint_stream_and_disabled(self):
        out = check(
            (3, TAKE),
            (3, TAKE.replace("fire=1", "fire=0")),
            (4, TAKE.replace("channel=1", "channel=0")),
            (5, DECODE),
            (6, REPORT),
        )
        self.assertEqual(out["gaps"], [])

    def test_barriers(self):
        samples = rows((3, TAKE), (4, DECODE), (5, REPORT))
        samples[-1]["barrier"] = "flush"
        self.assertEqual(link(parse_map(MAP), CANDIDATE, samples)["gaps"], [])
        for label in ("fLuSh", "RESET", "event=reset"):
            self.assertTrue(relevant(parse_map(MAP), rows((3, label))[0]))
            self.assertFalse(check((2, label), (3, TAKE))["consume_observed"])
        for barrier in ("flush", "reset"):
            for tick in (5, 6):
                samples = rows((3, TAKE), (4, DECODE), (tick, "CLEAR"), (6, REPORT))
                samples[2]["barrier"] = barrier
                out = link(parse_map(MAP), CANDIDATE, samples)
                self.assertEqual(not out["gaps"], tick == 6 and barrier == "flush")

    def test_no_unverified_report_key(self):
        out = check((3, TAKE), (4, REPORT), mapping=CONSUME + "; REPORT report key=idx")
        self.assertEqual(len(out["stages"]), 1)
        out = check((3, TAKE), (4, REPORT), mapping=CONSUME + "; REPORT report addr=ptr")
        self.assertEqual(len(out["stages"]), 2)
