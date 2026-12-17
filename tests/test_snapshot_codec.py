"""Cold continuation must agree with a single ordered transaction scan."""

import json
import random
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import evidence
import snapshot_codec as codec
from evidence import Source
from snapshot_codec import dumps, loads
from transaction_scan import Scan
from transaction_trace import parse_map

EXAMPLE = Path(__file__).resolve().parents[1] / "dev" / "ownership" / "transactions.txt"
ACCEPT = "ns=1 ACCEPT id=4 slot=2 stream=0\n"
REPLAY = "ns=2.000 REPLAY slot=2 stream=0 data=0x21\n"
RETIRE = "ns=3 RETIRE slot=2 stream=0\n"
RETURN = "ns=4 RETURN id=4 data=0x55\n"


class CodecTests(unittest.TestCase):
    def capture(self, text, rules="", slot=None, view=(None, 0, 1)):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / ("trace.jsonl" if rules else "trace.log")
        path.write_bytes(text.encode("utf8"))
        cap = Source(path)
        scan = Scan(
            cap.summary()["format"],
            parse_map(rules) if rules else {},
            "inline" if rules else "canonical",
            slot,
            view,
        )
        return scan, cap

    def advance(self, scan, cap, lines):
        with patch.object(evidence, "_MAX_LINES", lines):
            self.assertTrue(scan.advance(cap, 1))
        data = dumps(scan)
        restored = loads(data)
        self.assertEqual(dumps(restored), data)
        self.assertEqual(restored.stream.ledger.finish(), scan.stream.ledger.finish())
        return restored

    def test_random_segment_sizes_match_uninterrupted_scan(self):
        text = (
            EXAMPLE.read_text(encoding="utf8").rstrip()
            + """
ns=23 RESET
comment
ns=24 ACCEPT id=1 slot=2 stream=2
ns=25 RETURN id=1 last=0 data=10
ns=26 RETURN id=1 data=11
ns=27 ACCEPT slot=2 stream=1 id=5
ns=28 RETURN id=5 last=0 data=20
ns=29 REPLAY slot=2 stream=1 last=0 data=20
ns=30 REPLAY slot=2 stream=1 data=11
ns=31 RETIRE slot=2 stream=2
ns=32 RETURN id=5 data=21
ns=33 PICK slot=2 busy=X
ns=34 PICK slot=2 busy=0
ns=35 FLUSH
ns=36 REPLAY slot=2 stream=1
ns=37 RESET
ns=38 ACCEPT id=1 slot=2 stream=1
ns=39 RETURN id=1 slot=0
ns=40 REPLAY slot=2 stream=1
ns=41 RETURN id=1
ns=42 PICK slot=0
ns=42 PICK slot=0
ns=43 RESET"""
        )
        text = text.replace("\n", "\r\n")
        full, cap = self.capture(text, slot=2)
        full.advance(cap, 1)
        self.assertTrue(full.complete)
        expected = full.stream.ledger.finish()
        self.assertGreater(expected["counts"]["replay_mismatch"], 0)
        rng = random.Random(16)
        for iteration in range(8):
            scan, cap = self.capture(text, slot=2)
            while scan.resumable:
                scan = self.advance(scan, cap, 1 if not iteration else rng.randint(1, 8))
            self.assertEqual(scan.stream.ledger.finish(), expected)
            self.assertEqual(scan.stream.channels, full.stream.channels)
            self.assertEqual(scan.stream.unknown, full.stream.unknown)
            self.assertEqual(scan.stream.unmapped, full.stream.unmapped)
            self.assertEqual(scan.byte, len(text))
            for line in range(1, scan.line):
                self.assertEqual(
                    cap.locate(scan.anchor(line), line)[0],
                    len("".join(text.splitlines(True)[: line - 1])),
                )

    def test_pending_identity_retirement_and_confirmation(self):
        scan, cap = self.capture(ACCEPT + REPLAY + RETIRE + "noise\n" + RETURN)
        scan = self.advance(scan, cap, 3)
        ledger = scan.stream.ledger
        tx = ledger._bus[4][0]
        self.assertIs(ledger._order[0][0], tx)
        self.assertIs(next(iter(ledger._owners[2])), tx)
        self.assertIs(ledger._unconfirmed[id(tx.waiting[0])], tx.waiting[0])
        self.assertIs(tx.waiting[0]["owner"], tx.record)
        self.assertEqual(ledger.finish()["counts"]["replay_unconfirmed"], 1)
        short = loads(dumps(scan, light=True), light=True)
        for state in (short, scan):
            state.advance(cap, 1)
            result = state.stream.ledger.finish()
            self.assertEqual(result["counts"]["replay_unconfirmed"], 0)
            self.assertEqual(result["counts"]["replay_early"], 1)
            self.assertEqual(result["examples"]["replay_early"][0]["owner"]["retire"]["time"], "3")

    def test_same_edge_crosses_empty_segment_and_cursors_are_local(self):
        scan, cap = self.capture(
            ACCEPT + REPLAY + "noise\n" + RETURN.replace("ns=4", "ns=2.0") + RETIRE
        )
        scan.previous = scan.cursor_for(scan.view)
        token = scan.previous.encode()
        scan = self.advance(scan, cap, 2)
        self.assertIsNone(scan.previous)
        live_token = scan.cursor_for(scan.view)
        self.assertNotIn(token, dumps(scan))
        self.assertNotIn(live_token.encode(), dumps(scan))
        scan = loads(dumps(scan))
        self.assertEqual(scan.views, {})
        scan = self.advance(scan, cap, 1)
        self.assertEqual(scan.ranges[-1], (None, None))
        self.assertEqual(scan.stream.tick.as_tuple(), Decimal("2.000").as_tuple())
        scan = self.advance(scan, cap, 1)
        self.assertEqual(len(scan.stream.events), 2)
        scan = self.advance(scan, cap, 1)
        self.assertEqual(scan.stream.ledger.counts["replay_same_edge"], 1)
        self.assertEqual(scan.stream.ledger.counts["replay_early"], 0)

    def test_pre_event_light_checkpoint_inside_a_segment(self):
        text = "noise\n" + ACCEPT + REPLAY + RETIRE + RETURN
        scan, cap = self.capture(text)
        checkpoints = []

        def before(current, row):
            from copy import copy

            saved = copy(current)
            saved.byte, saved.line = row["byte"], row["line"]
            checkpoints.append(loads(dumps(saved, light=True), light=True))

        with patch("time_bank.TimeBank.add", side_effect=before), patch.object(
            evidence, "_MAX_LINES", 3
        ):
            scan.advance(cap, 2)
        self.assertEqual([point.line for point in checkpoints], [2, 4])
        for point in checkpoints:
            self.assertFalse(point.lines)
            self.assertIsNone(point.bank)
            self.assertIsNone(point.snapshot)
            point.advance(cap, 1)
            self.assertEqual(point.stream.ledger.counts, scan.stream.ledger.counts)
            self.assertEqual(point.stream.channels, scan.stream.channels)

    def test_flush_preserves_an_unconfirmed_bus_response(self):
        scan, cap = self.capture(ACCEPT + REPLAY + "ns=3 FLUSH\n" + RETURN + "noise\n")
        scan = self.advance(scan, cap, 4)
        ledger = scan.stream.ledger
        self.assertTrue(ledger._halted)
        self.assertFalse(ledger._order)
        self.assertEqual(len(ledger._bus[4]), 1)
        self.assertEqual(len(ledger._unconfirmed), 1)
        scan = self.advance(scan, cap, 1)
        self.assertEqual(scan.stream.ledger.counts["replay_early"], 1)

    def test_empty_unmapped_and_rejected_rows(self):
        for text in ("", "comment\n", ACCEPT + "ns=2 RETURN id=X\n", "ns=2 REPLAY slot=X\n"):
            with self.subTest(text=text):
                scan, cap = self.capture(text)
                scan = self.advance(scan, cap, 10)
                self.assertEqual(scan.failed, "X" in text)
                self.assertEqual(scan.complete, "X" not in text)

    def test_released_owner_and_extra_page_remain_shared(self):
        scan, cap = self.capture(EXAMPLE.read_text(encoding="utf8"), view=("overlap", 0, 2))
        scan.view = ("pick_clear", 0, 3)
        scan = self.advance(scan, cap, 8)
        ledger = scan.stream.ledger
        self.assertIs(ledger._extra[0], ledger.examples["overlap"][0])
        self.assertIs(ledger._extra[0]["owner"], ledger._bus[5][0].record)
        self.assertEqual(ledger._release[2]["line"], 7)
        self.assertEqual(scan.view, ("pick_clear", 0, 3))
        self.assertEqual(ledger.category, "overlap")
        light = dumps(scan, light=True)
        self.assertLess(len(light), len(dumps(scan)))
        short = loads(light, light=True)
        self.assertFalse(short.lines or short.offsets or short.ranges)
        self.assertFalse(any(short.stream.ledger.examples.values()))
        self.assertFalse(short.stream.ledger._extra)
        with self.assertRaises(ValueError):
            loads(light)
        with self.assertRaises(ValueError):
            loads(dumps(scan), light=True)
        scan = self.advance(scan, cap, 8)
        item = scan.stream.ledger.examples["replay_early"][0]
        self.assertEqual(item["owner"]["pick"]["retire_with_survivor"]["line"], 7)
        self.assertEqual(scan.stream.ledger._extra[0]["owner"]["retire"]["line"], 12)

    def test_json_mapping_payload_width_and_filter(self):
        value = (1 << 256) - 1
        text = '{"ns":1,"event":"AR","tag":4,"mask":4,"i":2}\n' + (
            '{"ns":2,"event":"R","data":' + str(value) + '}\n{"ns":3,"event":"USE","data":0}'
        )
        rules = (
            "AR accept has=tag if=mask[i] slot=0 id=tag stream=1; "
            "R return id=4 data=data; USE replay slot=0 stream=1 data=data"
        )
        scan, cap = self.capture(text, rules, 0, ("replay_mismatch", 0, 3))
        scan = self.advance(scan, cap, 2)
        self.assertEqual(scan.stream.events[0]["data"], value)
        self.assertTrue(scan.accepts(0, "inline", parse_map(rules), scan.view))
        scan = self.advance(scan, cap, 1)
        self.assertEqual(scan.stream.ledger.counts["replay_mismatch"], 1)

    def test_bad_rows_and_limits(self):
        scan, cap = self.capture(ACCEPT + REPLAY + RETIRE + RETURN)
        scan = self.advance(scan, cap, 3)
        data = dumps(scan)
        self.assertEqual(codec.MAX_BYTES, 64 << 20)
        with patch.object(codec, "MAX_BYTES", len(data) - 1):
            with self.assertRaises(ValueError):
                loads(data)
            with self.assertRaises(ValueError):
                dumps(scan)
        for bad in (
            b"",
            b"\x80\x04.",
            b"\xff\n",
            b"[" * 2000 + b"]" * 2000 + b"\n",
            b'{"a":1,"a":2}\n',
            b'["run","anything"]\n',
            b"[" + b"0," * codec._ROW + b"0]\n",
            data[:-1],
            data + b"\n",
            data.replace(b"false", b"NaN", 1),
        ):
            with self.subTest(bad=bad[:20]), self.assertRaises(ValueError):
                loads(bad)
        rows = [json.loads(row) for row in data.splitlines()]

        def changed(tag, index, value):
            altered = [list(row) for row in rows]
            next(row for row in altered if row[0] == tag)[index] = value
            return b"".join(json.dumps(row).encode() + b"\n" for row in altered)

        for tag, index, value in [
            ("record", 1, "unknown"),
            ("tx", 1, -1),
            ("tx", 1, True),
            ("tx", 1, 9999),
            ("tx", 2, 1 << 256),
            ("tx", -1, []),
            ("end", 1, []),
            ("end", 1, [0]),
            ("anchors", 1, [[1, 0, ["2", "1"]]]),
            ("anchors", 1, [[1, 1, ["1", "2"]]]),
            ("page", 2, [0] * 1025),
            ("record", 2, {"accept": 0, "slot": 0, "stream": 0, "id": 0}),
        ]:
            with self.subTest(tag=tag, index=index), self.assertRaises(ValueError):
                loads(changed(tag, index, value))

    def test_deep_same_id_queue(self):
        text = "".join(f"ns={i} ACCEPT id=1 slot=2 stream=0\n" for i in range(12000))
        scan, cap = self.capture(text + "ns=12000 RETURN id=1\nnoise\n", view=("overlap", 11200, 3))
        scan = self.advance(scan, cap, 12001)
        ledger = scan.stream.ledger
        self.assertEqual(len(ledger._bus[1]), 12000)
        self.assertIs(ledger._bus[1][-1], ledger._order[0][-1])
        self.assertIs(ledger._bus[1][-1], ledger._replays[0][-1])
        self.assertEqual(ledger.finish()["examples"]["overlap"][0]["line"], 11202)
        scan.advance(cap, 1)
        self.assertEqual(ledger._bus[1][0].record["accept"]["line"], 2)
        self.assertEqual(ledger._order[0][0].record["return"]["line"], 12001)
