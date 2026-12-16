"""Bounded neighboring lines for one-pass literal search."""

from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import catalog
from navigate import Reader
from protocol import MAX_BYTES, encode, invoke
import source_search as search


class SearchContext(unittest.TestCase):
    def index(self, files, offsets=()):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        db = root / "index.db"
        with closing(sqlite3.connect(str(db))) as conn:
            conn.executescript(catalog.TABLES + "PRAGMA user_version=9021;")
            conn.executemany(
                "INSERT INTO meta VALUES (?,?)",
                [("root", str(root)), ("schema", catalog.SCHEMA), ("state", "ready")],
            )
            for fid, (file, data) in enumerate(files.items(), 1):
                path = root / file
                path.write_bytes(data)
                lines = data.count(b"\n") + int(bool(data) and not data.endswith(b"\n"))
                conn.execute(
                    "INSERT INTO src(id,path,lang,mtime,size,lines,tier) "
                    "VALUES(?,?,'sv',?,?,?,'units')",
                    (fid, file, path.stat().st_mtime_ns, len(data), lines),
                )
            conn.executemany("INSERT INTO loc VALUES(1,?,?)", offsets)
            conn.commit()
        self.reader = Reader(db)
        self.addCleanup(self.reader.db.close)

    def ask(self, text="hit", **opts):
        return self.reader.query("search_file", dict(text=text, **opts))

    def test_disabled_unchanged_and_invalid(self):
        self.index({"one.v": b"a\nhit\nb\n"})
        before = self.ask(file="one.v")
        self.assertEqual(self.ask(file="one.v", context=0), before)
        self.assertEqual(before["items"], [{"text": "hit", "line": 2}])
        self.assertEqual(self.ask(), self.ask(context=0))
        for value in (-1, True, 7, "2", None):
            with self.assertRaisesRegex(ValueError, "context"):
                self.ask(context=value)

    def test_crlf_bom_empty_and_unterminated_utf8(self):
        self.index({"one.v": "\ufeff中文\r\n\r\nhit\r\n末行".encode()})
        item = self.ask(file="one.v", context=6)["items"][0]
        self.assertEqual(
            item["context"],
            [
                {"line": 1, "text": "中文"},
                {"line": 2, "text": ""},
                {"line": 4, "text": "末行"},
            ],
        )
        self.assertNotIn("context_gaps", item)

    def test_adjacent_hits_reuse_context_but_remain_separate_matches(self):
        self.index({"one.v": b"hit_1\nhit\nother\nmiddle\ntail\n"})
        items = self.ask(["other", "hit"], context=2, whole_word=True)["items"]
        self.assertEqual([(i["line"], i["matched"]) for i in items], [(2, "hit"), (3, "other")])
        self.assertEqual([r["line"] for r in items[0]["context"]], [1, 3, 4])
        self.assertEqual(items[1]["context"], [{"line": 5, "text": "tail"}])
        self.assertEqual(
            items[1]["context_gaps"], [{"line": n, "reason": "duplicate"} for n in (1, 2, 4)]
        )

    def test_block_boundary_never_reads_ahead_for_context(self):
        self.index({"one.v": b"abc\nhit\nxyz\n"})
        with patch.object(search, "BLOCK", 4):
            plain = self.ask(file="one.v", limit=1)
            out = self.ask(file="one.v", context=2, limit=1)
            self.assertEqual(plain["scanned_bytes"], out["scanned_bytes"])
            self.assertEqual(out["scanned_bytes"], 8)
            self.assertEqual(out["next_line"], 3)
            self.assertEqual(out["items"][0]["context"], [])
            self.assertEqual(
                out["items"][0]["context_gaps"],
                [{"line": n, "reason": "unavailable"} for n in (1, 3)],
            )

    def test_half_read_line_and_sparse_offset(self):
        self.index({"one.v": b"ab\nhit\nsuffix\nhit\n"}, [(1, 0), (3, 7), (4, 14)])
        with patch.object(search, "BUDGET", 9):
            first = self.ask(file="one.v", context=1)
            self.assertEqual(
                (first["stop"], first["next_line"], first["scanned_bytes"]), ("budget", 3, 9)
            )
            self.assertEqual(
                first["items"][0]["context_gaps"], [{"line": 3, "reason": "unavailable"}]
            )
            second = self.ask(file="one.v", line=3, context=1)
            self.assertEqual(second["next_line"], 4)
            last = self.ask(file="one.v", line=4, context=1)
            self.assertEqual(last["items"][0]["line"], 4)
            self.assertEqual(
                last["items"][0]["context_gaps"], [{"line": 3, "reason": "unavailable"}]
            )

    def test_giant_neighbor_with_utf8_clips_cleanly(self):
        self.index({"one.v": b"hit\n" + "芯".encode() * 1000000 + b"\n"})
        out = self.ask(file="one.v", context=1, limit=1)
        self.assertEqual(
            out["items"][0]["context"], [{"line": 2, "text": "芯" * search.WIDTH + "…"}]
        )
        self.assertEqual(out["items"][0]["context_gaps"], [{"line": 2, "reason": "clipped"}])

    def test_first_hit_even_when_json_expands(self):
        payload = "\x01" * 512
        side = (b"\x02" * 180 + b"\n") * 6
        self.index({"one.v": side + payload.encode() + b"\n" + side})
        out = self.ask([payload], file="one.v", context=6)
        self.assertEqual(out["items"][0]["line"], 7)
        self.assertTrue(any(g["reason"] == "budget" for g in out["items"][0]["context_gaps"]))
        self.assertLessEqual(len(encode(out["items"]).encode()), search.ITEM_BYTES)
        self.assertEqual(out["stop"], "eof")

    def test_single_and_project_cursors_include_all_matches(self):
        data = ("芯" * 150 + "\nhit\nend\n").encode() * 25
        self.index({"a.v": data, "b.v": data})
        for file in ("a.v", None):
            opts = dict(file=file) if file else {}
            hits = []
            for _ in range(20):
                out = invoke(
                    self.reader, "search_file", dict(text="hit", limit=40, context=3, **opts)
                )
                self.assertLessEqual(len(encode(out).encode()), MAX_BYTES)
                self.assertLessEqual(len(encode(out["items"]).encode()), search.ITEM_BYTES)
                hits.extend((i.get("file", file), i["line"]) for i in out["items"])
                if out["stop"] == "eof":
                    break
                opts["line"] = out["next_line"]
                if not file:
                    opts["offset"] = out["next_offset"]
            self.assertEqual(out["stop"], "eof")
            self.assertEqual(
                hits,
                [(f, 3 * i + 2) for f in (["a.v"] if file else ["a.v", "b.v"]) for i in range(25)],
            )
