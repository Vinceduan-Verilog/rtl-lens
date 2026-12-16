"""Multi-anchor excerpts must stay local, deduplicated and byte bounded."""

from contextlib import closing
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import catalog
from navigate import Reader
from protocol import MAX_BYTES, encode, invoke


class SourceWindows(unittest.TestCase):
    def index(self, data, offsets=()):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.source = root / "source.sv"
        self.source.write_bytes(data)
        db = root / "windows.db"
        count = data.count(b"\n") + int(bool(data) and not data.endswith(b"\n"))
        with closing(sqlite3.connect(str(db))) as conn, conn:
            conn.executescript(catalog.TABLES + "PRAGMA user_version=9021;")
            conn.executemany(
                "INSERT INTO meta VALUES (?,?)",
                [
                    ("root", str(root)),
                    ("schema", catalog.SCHEMA),
                    ("state", "ready"),
                ],
            )
            conn.execute(
                "INSERT INTO src(id,path,lang,mtime,size,lines,tier) "
                "VALUES(1,'source.sv','sv',?,?,?,'units')",
                (self.source.stat().st_mtime_ns, len(data), count),
            )
            conn.executemany("INSERT INTO loc VALUES(1,?,?)", offsets)
        self.reader = Reader(db)
        self.addCleanup(self.reader.db.close)

    def ask(self, line, also, context=3):
        result = invoke(
            self.reader, "snippet", dict(file="source.sv", line=line, also=also, context=context)
        )
        self.assertLessEqual(len(encode(result).encode("utf-8")), MAX_BYTES)
        numbers = [
            int(row.split("  ", 1)[0])
            for row in result["text"].split("\n")
            if row and not row.startswith("--- lines")
        ]
        self.assertEqual(numbers, sorted(set(numbers)))
        self.assertEqual(
            numbers,
            [n for w in result["ranges"] for n in range(w["start_line"], w["end_line"] + 1)],
        )
        self.assertTrue(set([line, *also]).issubset(set(numbers + result["missing_lines"])))
        return result

    def test_overlap_duplicates_adjacent_intervals_and_bom(self):
        self.index(b"\xef\xbb\xbf" + "\r\n".join(f"row{n}" for n in range(1, 13)).encode())
        op = Path.open
        reads = []

        def count(path, *args, **kwargs):
            if path == self.source:
                reads.append(path)
            return op(path, *args, **kwargs)

        with patch.object(Path, "open", count):
            result = self.ask(5, [1, 2, 5, 12], context=1)
        self.assertEqual(len(reads), 2)
        self.assertEqual(result["anchors"], [1, 2, 5, 12])
        self.assertEqual(
            result["ranges"], [dict(start_line=1, end_line=6), dict(start_line=11, end_line=12)]
        )
        self.assertIn("--- lines 1-6 ---\n1  row1", result["text"])
        self.assertIn("--- lines 11-12 ---\n11  row11\n12  row12", result["text"])
        self.assertFalse(result["truncated"])
        self.assertEqual(result["freshness"]["status"], "verified")
        old = self.reader.snippet("source.sv", 2, context=0)
        self.assertEqual(old["text"], "2  row2")
        self.assertNotIn("ranges", old)

    def test_missing_anchors_and_empty_sources(self):
        self.index(b"first\nsecond\n")
        result = self.ask(3, [1, 9, 3], context=0)
        self.assertEqual(result["missing_lines"], [3, 9])
        self.assertTrue(result["truncated"])
        self.assertEqual(result["omitted_lines"], 0)
        self.assertNotIn("second", result["text"])
        self.index(b"")
        result = self.ask(5, [8, 12])
        self.assertEqual(result["text"], "")
        self.assertEqual(result["ranges"], [])
        self.assertEqual(result["missing_lines"], [5, 8, 12])

    def test_fair_distance_and_escaped_anchor_budget(self):
        # All six anchors and their first neighbors fit. No third neighbor can
        # displace a first neighbor elsewhere, regardless of input order.
        self.index((("逻辑" * 60 + "\n") * 400).encode("utf-8"))
        anchors = [30, 90, 150, 210, 270, 330]
        result = self.ask(anchors[0], anchors[1:], 24)
        self.assertEqual(len(result["ranges"]), 6)
        self.assertGreater(result["omitted_lines"], 0)
        self.assertEqual(result["clipped_lines"], 0)
        for n, w in zip(anchors, result["ranges"]):
            self.assertIn(n - w["start_line"], (1, 2))
            self.assertIn(w["end_line"] - n, (1, 2))
        self.assertEqual(result, self.ask(anchors[-1], anchors[:-1][::-1], 24))
        self.index((b"\x01" * 399 + b"\n") * 6)
        result = self.ask(6, [5, 4, 3, 2, 1], 0)
        self.assertTrue(result["truncated"])
        self.assertEqual(result["clipped_anchors"], [1, 2, 3, 4, 5, 6])
        lengths = [line.count("\x01") for line in result["text"].split("\n")[1:]]
        self.assertGreater(min(lengths), 100)
        self.assertLessEqual(max(lengths) - min(lengths), 1)
        self.assertEqual(result["clipped_lines"], 6)

    def test_sparse_reads_skip_distant_unrequested_lines(self):
        skip = b"unused\n" * 1000000
        prefix = b"first\n" + skip
        wide = ("🚀" * 80000 + "\n").encode("utf-8")
        data = prefix + wide + b"last"
        self.index(data, [(1, 0), (1000002, len(prefix)), (1000003, len(prefix) + len(wide))])
        opened = Path.open
        reads = []

        def count(path, *args, **kwargs):
            f = opened(path, *args, **kwargs)
            if path == self.source:
                read = f.readline

                def readline(size):
                    reads.append(f.tell())
                    return read(size)

                f.readline = readline
            return f

        with patch.object(Path, "open", count):
            result = self.ask(1, [1000002, 1000003], 0)
        self.assertFalse(any(0 < pos < len(prefix) for pos in reads))
        self.assertLessEqual(len(reads), 4)
        self.assertEqual(result["clipped_anchors"], [1000002])
        self.assertEqual(result["clipped_lines"], 1)
        self.assertIn("🚀" * 400, result["text"])
        self.assertIn("1000003  last", result["text"])

    def test_validation_and_identity(self):
        self.index(b"first\nlast\n")
        for also, context in (([], 0), ([1] * 6, 0), ([True], 0), ([0], 0), ("2", 0), ([2], 25)):
            with self.assertRaises(ValueError):
                self.ask(1, also, context)
            with self.assertRaises(ValueError):
                self.reader.snippet("source.sv", 1, context=context, also=also)
        replacement = self.source.with_name("elsewhere.sv")
        replacement.write_bytes(b"other\nlast\n")
        ts = self.source.stat().st_mtime_ns
        os.utime(replacement, ns=(ts, ts))
        op = Path.open

        def swapped(path, *args, **kwargs):
            return op(replacement if path == self.source else path, *args, **kwargs)

        with patch.object(Path, "open", swapped):
            with self.assertRaisesRegex(ValueError, "changed"):
                self.ask(1, [2], 0)
        self.source.write_bytes(b"changed\n")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.ask(30, [10], 0)
