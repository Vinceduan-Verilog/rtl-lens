"""Query indexed header facts independently of source scanning and include resolution."""

import sqlite3
import unittest

import catalog
import outlines
from navigate import Reader


class HeaderViews(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(catalog.TABLES)
        self.reader = Reader.__new__(Reader)
        self.reader.db = self.db
        self.db.executemany(
            "INSERT INTO src(id,path,lang,tier,lines) VALUES(?,?,'sv','full',125)",
            [(1, "defs.SvH"), (2, "other.VH"), (3, "defs.svh.sv"), (4, "empty.vh")],
        )
        for fid in (1, 3):
            self.fact(fid, "include", "other.VH", 1)
            self.fact(fid, "define", "GUARD", 2, "1")
            self.fact(fid, "typedef", "mode_t", 3, "enum logic [1:0]", end=5)
            self.fact(fid, "enum_member", "START", 4, "2'b01", target="mode_t")
            self.fact(fid, "enum_member", "IDLE", 4, "2'b00", target="mode_t")
            self.fact(fid, "class", "agent", 9)
            self.fact(fid, "method", "run", 10, "task", scope="agent")
            self.fact(fid, "driver", "ignored", 11)
            self.fact(fid, "localparam", "LAST", 8, "COUNT - 1")
            self.fact(fid, "parameter", "COUNT", 7, "4")
        self.fact(2, "typedef", "other_t", 1, "logic")

    def fact(self, fid, kind, name, line, detail="", end=None, scope="", target=""):
        self.db.execute(
            "INSERT INTO fact(fid,kind,name,first,last,scope,target,detail) VALUES(?,?,?,?,?,?,?,?)",
            (fid, kind, name, line, end or line, scope, target, detail),
        )

    def test_mixed_case_header_and_no_include_expansion(self):
        page = outlines.view(self.reader, file="defs.SvH")
        self.assertEqual((page["file"], page["lines"], page["tier"]), ("defs.SvH", 125, "full"))
        self.assertEqual(
            [item["name"] for item in page["items"]],
            ["other.VH", "GUARD", "mode_t", "START", "IDLE", "COUNT", "LAST", "agent", "run"],
        )
        items = page["items"]
        self.assertEqual(items[0]["kind"], "include")
        self.assertNotIn("detail", items[0])
        self.assertEqual((items[2]["line"], items[2]["end"]), (3, 5))
        self.assertEqual(items[3]["target"], "mode_t")
        self.assertEqual(items[6]["detail"], "COUNT - 1")
        self.assertEqual(items[-1]["scope"], "agent")
        self.assertIsNone(page["next_offset"])
        other = outlines.view(self.reader, file="other.VH")
        self.assertEqual([item["name"] for item in other["items"]], ["other_t"])
        self.assertEqual(outlines.view(self.reader, file="empty.vh")["items"], [])
        with self.assertRaises(ValueError):
            outlines.view(self.reader, file="defs.svh")

    def test_preview_and_paging_including_equal_lines(self):
        wide = "\u96ea" * 150
        for n in range(104):
            self.fact(2, "enum_member", f"STATE_{n}", n // 5 + 2, wide)
        offset = 0
        names = []
        while offset is not None:
            page = outlines.view(self.reader, file="other.VH", limit=7, offset=offset)
            self.assertLessEqual(len(page["items"]), 7)
            for item in page["items"]:
                names.append(item["name"])
                if item["kind"] == "enum_member":
                    self.assertEqual(item["detail"], wide[:120])
            offset = page["next_offset"]
            if offset is not None:
                self.assertEqual(offset, len(names))
                self.assertLess(offset, 105)
        self.assertEqual(names, ["other_t"] + [f"STATE_{n}" for n in range(104)])
        self.assertEqual(self.reader.find(name="STATE_1")["items"][0]["detail"], wide)

    def test_default_and_explicit_find(self):
        result = self.reader.find(limit=40)
        self.assertEqual(
            {row["kind"] for row in result["items"]},
            {"define", "class", "method", "typedef", "enum_member"},
        )
        for kind in ("typedef", "enum_member", "parameter", "localparam", "include"):
            with self.subTest(kind=kind):
                rows = self.reader.find(kind=kind, file="defs.SvH")["items"]
                self.assertTrue(rows)
                self.assertTrue(
                    all(row["kind"] == kind and row["file"] == "defs.SvH" for row in rows)
                )
        hits = self.reader.find(kind="enum_member", name="START")["items"]
        self.assertEqual({row["file"] for row in hits}, {"defs.SvH", "defs.svh.sv"})

    def test_ordinary_outline_and_partial_indexes(self):
        for path, index in (("defs.svh.sv", "ix_outline"), ("defs.SvH", "ix_header_outline")):
            statements = []
            self.db.set_trace_callback(statements.append)
            page = outlines.view(self.reader, file=path)
            self.db.set_trace_callback(None)
            query = next(s for s in statements if "FROM fact " in s)
            plan = [r["detail"] for r in self.db.execute("EXPLAIN QUERY PLAN " + query)]
            self.assertTrue(any(index in step for step in plan), plan)
            self.assertFalse(any("TEMP B-TREE" in step for step in plan), plan)
            if index == "ix_outline":
                self.assertEqual([x["kind"] for x in page["items"]], ["define", "class", "method"])
                self.assertNotIn("detail", query)
        self.db.execute("DROP INDEX ix_header_outline")
        self.assertEqual(outlines.view(self.reader, file="defs.SvH"), page)
