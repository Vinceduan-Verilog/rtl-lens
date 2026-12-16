"""Single-file search with tiny page budgets and real indexed byte offsets."""

from contextlib import closing
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import catalog
from navigate import Reader
import source_search as ss


class SourceSearch(unittest.TestCase):
    def index(self, data, locations=()):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        tmp = Path(folder.name).resolve()
        root = tmp / "design"
        root.mkdir()
        self.path = root / "huge.v"
        self.path.write_bytes(data)
        st = self.path.stat()
        lines = data.count(b"\n") + int(bool(data) and not data.endswith(b"\n"))
        db = tmp / "test.db"
        with closing(sqlite3.connect(str(db))) as conn:
            conn.executescript(catalog.TABLES + "PRAGMA user_version=9021;")
            conn.executemany(
                "INSERT INTO meta VALUES (?,?)",
                [("root", str(root)), ("schema", catalog.SCHEMA), ("state", "ready")],
            )
            conn.execute(
                "INSERT INTO src(id,path,lang,mtime,size,lines,tier) "
                "VALUES(1,'huge.v','sv',?,?,?,'units')",
                (st.st_mtime_ns, len(data), lines),
            )
            conn.executemany("INSERT INTO loc VALUES(1,?,?)", locations)
            conn.commit()
        self.reader = Reader(db)
        self.addCleanup(self.reader.db.close)

    def query(self, text, **kwargs):
        return self.reader.query("search_file", dict(file="huge.v", text=text, **kwargs))

    def test_alternatives_are_literal_and_keep_line_cursor(self):
        self.index("foox [x] foo\r\nbar芯片 foo\r\nfinal(foo)".encode())
        with patch.object(ss, "BLOCK", 5):
            opts = dict(whole_word=True, limit=1)
            terms = ["foo", "[x]", "bar芯片"]
            items = []
            while True:
                page = self.query(terms, **opts)
                items.extend((i["line"], i["matched"]) for i in page["items"])
                if not page["next_line"]:
                    break
                opts["line"] = page["next_line"]
        self.assertEqual(items, [(1, "[x]"), (2, "bar芯片"), (3, "foo")])
        for bad in [[], ["x"] * 9, [""], ["foo\n"], [False], ["x" * 513]]:
            with self.assertRaises(ValueError):
                self.query(bad)

    def test_literal_boundaries_and_crlf(self):
        self.index(
            b"\xef\xbb\xbfgo go\r\n_xgo go$ 3go go_ go2\r\nGO\r\ngo[3].q += (.*)\r\nbus.go;go"
        )
        got = self.query("go", whole_word=True)
        self.assertEqual(
            got["items"],
            [
                {"line": 1, "text": "go go"},
                {"line": 4, "text": "go[3].q += (.*)"},
                {"line": 5, "text": "bus.go;go"},
            ],
        )
        self.assertIsNone(got["next_line"])
        self.assertEqual(len(self.query("go")["items"]), 4)
        self.assertEqual(self.query(".*")["items"][0]["line"], 4)
        self.assertEqual(self.query(".*", whole_word=True)["items"][0]["line"], 4)
        self.assertFalse(self.query("go", line=6)["items"])

    def test_sparse_start_and_no_repeated_lines(self):
        prefix = b"hit\n" * 100000
        self.index(prefix + b"hit hit\nskip\nhit hit\nhit", [(1, 0), (100001, len(prefix))])
        page = self.query("hit", line=100002, limit=1)
        self.assertEqual([x["line"] for x in page["items"]], [100003])
        self.assertLess(page["scanned_bytes"], 30)
        self.assertEqual(page["next_line"], 100004)
        last = self.query("hit", line=page["next_line"], limit=1)
        self.assertEqual(last["items"], [{"line": 100004, "text": "hit"}])
        self.assertIsNone(last["next_line"])

    def test_giant_line_cross_chunk_utf8(self):
        prefix = b"x" * (ss.BLOCK - 1)
        data = prefix + "芯片.AXI[7]".encode("utf-8") + b"!" * (3 * 1024 * 1024) + b"\nlast"
        self.index(data)
        item = self.query("芯片.AXI[7]")["items"][0]
        self.assertEqual(item["line"], 1)
        self.assertIn("芯片.AXI[7]", item["text"])
        self.assertNotIn("\ufffd", item["text"])
        self.assertLessEqual(len(item["text"]), 182)
        self.assertIn(item["text"].find("芯片"), range(75, 96))
        self.assertEqual(self.query("last")["items"], [{"line": 2, "text": "last"}])

    def test_budget_replays_incomplete_line(self):
        # Twenty bytes are consumed on page one including an incomplete match.
        self.index(b"skip this line\nprefix_signal\nsignal\nsignal", [(1, 0), (2, 15), (3, 29)])
        with patch.object(ss, "BLOCK", 5), patch.object(ss, "BUDGET", 20):
            p = self.query("signal")
            self.assertEqual((p["items"], p["next_line"], p["stop"]), ([], 2, "budget"))
            self.assertEqual(p["scanned_bytes"], 20)
            q = self.query("signal", line=p["next_line"])
            self.assertEqual([s["line"] for s in q["items"]], [2])
            self.assertEqual(q["next_line"], 3)
            r = self.query("signal", line=q["next_line"])
            self.assertEqual([s["line"] for s in r["items"]], [3, 4])
            self.assertIsNone(r["next_line"])

    def test_physical_line_can_never_fit(self):
        self.index(b"x" * 100 + b"\n")
        with patch.object(ss, "BUDGET", 30), self.assertRaisesRegex(ValueError, "budget"):
            self.query("needle")

    def test_response_budget_resumes_at_first_omitted_line(self):
        self.index(("芯" * 180 + "\n").encode("utf-8") * 38)
        start, numbers = 1, []
        while start:
            out = self.query("芯", line=start, limit=40)
            numbers.extend(x["line"] for x in out["items"])
            self.assertTrue(out["next_line"] is None or out["next_line"] > start)
            start = out["next_line"]
        self.assertEqual(numbers, list(range(1, 39)))

    def test_invalid_requests(self):
        self.index(b"ok")
        for key in ("", "\n", "\r", "\0", "n" * 513):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.query(key)
        for path in ("../huge.v", "missing.v", str(self.path), "Z:/outside.v"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                ss.search(self.reader, path, "ok")
        for kwargs in (dict(line=0), dict(limit=100), dict(whole_word=1)):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.query("ok", **kwargs)

    def test_changed_before(self):
        self.index(b"ok")
        old = self.path.stat()
        os.utime(self.path, ns=(old.st_atime_ns, old.st_mtime_ns + 5_000_000_000))
        with self.assertRaisesRegex(ValueError, "changed"):
            self.query("ok")

    def test_changed_during(self):
        self.index(b"ok")
        original = ss._scan

        def mutate(*args):
            result = original(*args)
            self.path.write_bytes(b"something else")
            return result

        with patch.object(ss, "_scan", side_effect=mutate), self.assertRaisesRegex(
            ValueError, "changed"
        ):
            self.query("ok")

    def test_redirected_path_is_rejected(self):
        self.index(b"ok")
        other = self.reader.root.parent / "outside.v"
        other.write_bytes(b"ok")
        with patch.object(Path, "resolve", return_value=other), self.assertRaisesRegex(
            ValueError, "outside"
        ):
            self.query("ok")
