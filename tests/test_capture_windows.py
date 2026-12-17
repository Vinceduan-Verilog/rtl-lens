"""Resumable log windows preserve exact positions and stop at the first gap."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import evidence
from evidence import Source


class CaptureWindowTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)

    def capture(self, data, name="rows.log"):
        self.path = self.home / name
        self.path.write_bytes(data if isinstance(data, bytes) else data.encode("utf8"))
        return Source(self.path)

    def test_every_byte_cut_matches_unbounded_query(self):
        for ending in ("", "\r\n"):
            text = "\ufeffns=1 甲\r\n\r\nns=2 乙\n  \nns=3 丙\r\nns=4 丁" + ending
            data = text.encode("utf8")
            src = self.capture(data)
            expected = src.query()["rows"]
            lines = data.splitlines(keepends=True)
            for budget in range(max(map(len, lines)), len(data) + 1):
                with self.subTest(budget=budget, ending=ending), patch.object(
                    evidence, "_MAX_BYTES", budget
                ):
                    seen = []
                    byte, line, unit = 0, 1, None
                    while byte < len(data):
                        part = src.segment(byte, line, seen.append, unit)
                        self.assertEqual(part["status"], "ok")
                        self.assertNotIn("rows", part)
                        self.assertFalse(part["partial"])
                        self.assertEqual(part["warnings"], [])
                        self.assertTrue(0 < part["byte"] - byte <= budget)
                        byte, line, unit = part["byte"], part["line"], part["unit"]
                        self.assertEqual(byte, sum(map(len, lines[: line - 1])))
                        self.assertEqual(part["eof"], byte == len(data))
                    self.assertEqual(line, len(lines) + 1)
                    self.assertEqual(unit, "ns")
                    self.assertEqual(seen, expected)

    def test_empty_and_blank_windows(self):
        for text, line in (("", 1), ("\n\r\n", 3), (" \n ", 3)):
            src = self.capture(text)
            with patch.object(evidence, "_MAX_LINES", 2):
                part = src.segment(0, 1, self.fail)
                self.assertEqual(
                    part,
                    {
                        "status": "ok",
                        "partial": False,
                        "warnings": [],
                        "byte": len(text),
                        "line": line,
                        "unit": None,
                        "eof": True,
                    },
                )
                self.assertEqual(src.segment(len(text), line, self.fail), part)

    def test_units_cross_blank_and_untimed_windows(self):
        for first, unit in (("time=0", ""), ("ps=0", "ps")):
            src = self.capture(f"{first}\n\nnote\nns=1\nns=2")
            seen = []
            with patch.object(evidence, "_MAX_LINES", 1):
                part = src.segment(0, 1, seen.append)
                for number in range(2, 5):
                    self.assertFalse(part["partial"])
                    self.assertFalse(part["eof"])
                    self.assertEqual((part["line"], part["unit"]), (number, unit))
                    part = src.segment(part["byte"], number, seen.append, part["unit"])
            self.assertEqual([row["line"] for row in seen], [1, 3])
            self.assertEqual(part["status"], "partial")
            self.assertIn("Mixed units", part["warnings"][0])
            self.assertEqual(part["line"], 4)
            self.assertEqual(part["unit"], unit)

    def test_gap_does_not_advance_or_emit_later_records(self):
        for name, data in (
            ("rows.log", b"ok\n\xff\nlater"),
            ("rows.log", b"ok\nns=1 ns=2\nlater"),
            ("rows.log", b"ok\n" + b"A" * (evidence._MAX_LINE + 1) + b"\nlater"),
            ("rows.jsonl", b"{}\ninvalid\n{}"),
            ("rows.ndjson", b'{}\n{"t":0,"t":1}\n{}'),
        ):
            with self.subTest(name=name, data=data[:20]):
                seen = []
                part = self.capture(data, name).segment(0, 1, seen.append)
                self.assertEqual([r["line"] for r in seen], [1])
                self.assertEqual((part["byte"], part["line"]), (3, 2))
                self.assertEqual(part["status"], "partial")
                self.assertTrue(part["partial"])
                self.assertTrue(part["warnings"])
                self.assertFalse(part["eof"])

    def test_line_wider_than_window_and_visitor_stop(self):
        src = self.capture("a\nabcdef\nz")
        with patch.object(evidence, "_MAX_BYTES", 6):
            first = src.segment(0, 1, lambda row: None)
            self.assertEqual(first["status"], "ok")
            stuck = src.segment(first["byte"], first["line"], self.fail)
            self.assertTrue(stuck["partial"])
            self.assertFalse(stuck["eof"])
            self.assertEqual((stuck["byte"], stuck["line"]), (2, 2))
        rejected = src.segment(0, 1, lambda row: row["line"] < 2)
        self.assertTrue(rejected["partial"])
        self.assertEqual((rejected["byte"], rejected["line"]), (2, 2))

    def test_locate_and_query_from_exact_record_across_windows(self):
        text = '\ufeff{"ns":0}\r\n\n{"ns":1}\r\n{"ns":2}\n{"ns":3}\n{"ns":4}'
        src = self.capture(text, "rows.jsonl")
        expected = src.query()["rows"]
        with patch.object(evidence, "_MAX_LINES", 2):
            first = src.segment(0, 1, lambda row: None)
            anchor = first["byte"], first["line"]
            target = src.locate(anchor, 4)
            self.assertEqual(target, (expected[2]["byte"], 4))
            result = src.query(anchor=target)
            self.assertEqual(result["rows"], expected[2:4])
            self.assertTrue(result["partial"])
            self.assertEqual(src.query(start="3", anchor=target)["rows"], expected[3:4])
            for bad in (True, "4", 2, 5):
                with self.assertRaises(ValueError):
                    src.locate(anchor, bad)
        budget = expected[2]["byte"] - anchor[0]
        with patch.object(evidence, "_MAX_BYTES", budget), self.assertRaises(ValueError):
            src.locate(anchor, 4)
        self.assertEqual(src.query(anchor=target)["rows"], expected[2:])
        with patch.object(evidence, "_timestamp", side_effect=AssertionError):
            self.assertEqual(src.locate(anchor, 6), (expected[-1]["byte"], 6))
        with self.assertRaises(ValueError):
            src.locate((0, 1), 2)  # Blank physical line.
        with self.assertRaises(ValueError):
            src.locate(anchor, 7)

    def test_stale_before_and_during_a_window(self):
        src = self.capture("ns=1\nns=2")
        self.assertTrue(src.fresh())
        other = self.home / "other.log"
        other.write_bytes(b"other")
        with patch.object(evidence.os, "fstat", return_value=other.stat()):
            self.assertFalse(src.fresh())
            self.assertEqual(src.segment(0, 1, self.fail)["status"], "stale")
        part = src.segment(0, 1, lambda row: self.path.write_bytes(b"changed"))
        self.assertEqual(part["status"], "stale")
        self.assertTrue(part["partial"])
        self.assertFalse(part["eof"])
        self.assertEqual((part["byte"], part["line"], part["unit"]), (0, 1, None))
        self.assertFalse(src.fresh())
        with self.assertRaises(OSError):
            src.locate((0, 1), 1)
        self.assertEqual(src.query(anchor=(0, 1))["status"], "stale")

    def test_internal_positions_are_forward_log_only(self):
        src = self.capture("a\nb")
        with self.assertRaises(ValueError):
            src.query(tail=True, anchor=(0, 1))
        for bad in ([0, 1], (0, 2), (-1, 1), (4, 3), (True, 1), (2, 0)):
            with self.assertRaises(ValueError):
                src.query(anchor=bad)
        vcd = self.capture("$enddefinitions $end", "a.vcd")
        with self.assertRaises(ValueError):
            vcd.segment(0, 1, self.fail)
        with self.assertRaises(ValueError):
            vcd.query(anchor=(0, 1))
