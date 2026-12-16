"""Verify centered, byte-bounded snippets without relying on a simulator."""

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import catalog
from navigate import Reader


class SnippetWindow(unittest.TestCase):
    def index(self, data, offsets=()):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.path = root / "window.v"
        self.path.write_bytes(data)
        st = self.path.stat()
        count = data.count(b"\n") + int(bool(data) and not data.endswith(b"\n"))
        db = root / "test.db"
        with closing(sqlite3.connect(str(db))) as conn:
            conn.executescript(catalog.TABLES + "PRAGMA user_version=9021;")
            conn.executemany(
                "INSERT INTO meta VALUES (?,?)",
                [("root", str(root)), ("schema", catalog.SCHEMA), ("state", "ready")],
            )
            conn.execute(
                "INSERT INTO src(id,path,lang,mtime,size,lines,tier) "
                "VALUES(1,'window.v','sv',?,?,?,'units')",
                (st.st_mtime_ns, len(data), count),
            )
            conn.executemany("INSERT INTO loc VALUES(1,?,?)", offsets)
            conn.commit()
        self.r = Reader(db)
        self.addCleanup(self.r.db.close)

    def query(self, line, context):
        out = self.r.query("snippet", dict(file="window.v", line=line, context=context))
        self.assertLessEqual(len(json.dumps(out, ensure_ascii=False).encode("utf-8")), 11000)
        if out["text"]:
            numbers = [int(item.split("  ", 1)[0]) for item in out["text"].split("\n")]
            self.assertEqual(numbers, list(range(out["start_line"], out["end_line"] + 1)))
            self.assertIn(line, numbers)
        return out

    def test_original_format_and_boundaries(self):
        self.index(b"\xef\xbb\xbfmodule m;\r\n  wire a;  \r\nendmodule")
        self.assertEqual(self.query(2, 0)["text"], "2    wire a;")
        got = self.query(1, 3)
        self.assertFalse(got["truncated"])
        self.assertEqual(got["text"], "1  module m;\n2    wire a;\n3  endmodule")
        self.assertEqual(self.query(99, 0)["text"], "")
        for invalid in (-1, 513, False):
            with self.assertRaises(ValueError):
                self.query(1, invalid)

    def test_encoded_budget_balances_contiguous_rows(self):
        for token in ("逻辑", "🟦", 'A"\\', "x\t"):
            with self.subTest(token=token):
                data = ((token * 180 + ";\n") * 1100).encode("utf-8")
                self.index(data)
                out = self.query(540, 512)
                self.assertTrue(out["truncated"])
                self.assertLess(out["start_line"], 540)
                self.assertGreater(out["end_line"], 540)
                self.assertLessEqual(abs(out["start_line"] + out["end_line"] - 1080), 1)
                self.assertNotIn("\ufffd", out["text"])
                self.assertEqual(self.query(1, 512)["start_line"], 1)
                self.assertEqual(self.query(1100, 512)["end_line"], 1100)

    def test_long_physical_line_and_sparse_skip(self):
        huge = ("🟦" * 800000 + "\r\n").encode("utf-8")
        data = b"first\n" + huge + b"third\nfourth"
        for positions in ((), ((1, 0), (3, len(huge) + 6))):
            self.index(data, positions)
            out = self.query(2, 2)
            self.assertEqual(out["text"], "1  first\n2  " + "🟦" * 400 + "\n3  third\n4  fourth")
            self.assertTrue(out["truncated"])
            self.assertEqual(out["clipped_lines"], 1)
            self.assertEqual(self.query(4, 1)["text"], "3  third\n4  fourth")

    def test_changed_file_identity_at_open(self):
        self.index(b"first\n")
        other = self.path.with_name("other.v")
        other.write_bytes(b"other\n")
        ts = self.path.stat().st_mtime_ns
        os.utime(other, ns=(ts, ts))
        self.assertEqual(other.stat().st_mtime_ns, ts)
        original_open = Path.open

        def swapped(path, *args, **kwargs):
            return original_open(other if path == self.path else path, *args, **kwargs)

        with patch.object(Path, "open", swapped):
            with self.assertRaisesRegex(ValueError, "changed"):
                self.query(1, 0)

    def test_source_changes(self):
        self.index(b"safe\n")
        self.path.write_bytes(b"changed\n")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.query(1, 1)
        with self.assertRaises(ValueError):
            self.r.snippet("../window.v", 1)
        self.index(b"initial\n")
        orig = Path.resolve
        reads = []

        def change_on_second_resolution(path, *args, **kwargs):
            if path == self.path:
                reads.append(path)
                if len(reads) == 2:
                    path.write_bytes(b"replacement\n")
            return orig(path, *args, **kwargs)

        with patch.object(Path, "resolve", change_on_second_resolution):
            with self.assertRaisesRegex(ValueError, "changed"):
                self.query(1, 1)
