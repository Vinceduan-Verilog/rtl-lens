"""Verify file-local declaration and report budgets independently of ranking."""

import sqlite3
import unittest
from types import SimpleNamespace

import catalog
from debug_lookup import facts


class Lookup(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(catalog.TABLES)
        self.reader = SimpleNamespace(db=self.db)
        self.db.executemany(
            "INSERT INTO src(id,path,tier,lang) VALUES(?,?,'full','sv')",
            ((i, f"{i}.sv") for i in range(1, 5)),
        )

    def add(self, fid, kinds, count=1):
        self.db.executemany(
            "INSERT INTO fact(fid,kind,name,scope,detail,first,last) VALUES(?,?,'common','u',?,?,?)",
            ((fid, kind, "d" * 211, i, i) for kind in kinds for i in range(1, count + 1)),
        )

    def test_file_limits_apply_inside_kind_and_name_seeks(self):
        # Same name in other files and a long run of unrelated facts inside
        # the selected file must neither consume the page nor require a walk.
        self.add(1, ("module", "report"), 4000)
        self.add(2, ("bind", "instance"), 4000)
        self.add(2, ("module", "report"), 3)
        self.add(3, ("module", "report"), 4000)
        statements, ticks = [], []
        self.db.set_trace_callback(statements.append)
        self.db.set_progress_handler(lambda: ticks.append(1) or len(ticks) > 50, 100)
        try:
            units = facts(self.reader, ("module", "interface"), 2, file="2.sv")
            reports = facts(self.reader, ("report", "assertion"), 2, ["missing", "common"], "2.sv")
        finally:
            self.db.set_trace_callback(None)
            self.db.set_progress_handler(None, 0)
        for result, kind in ((units, "module"), (reports, "report")):
            self.assertEqual(
                [(r["file"], r["line"], r["kind"]) for r in result],
                [("2.sv", 1, kind), ("2.sv", 2, kind)],
            )
            self.assertEqual(result[0]["detail"], "d" * 200)
        plans = [
            row[-1] for sql in statements for row in self.db.execute("EXPLAIN QUERY PLAN " + sql)
        ]
        for index in ("ix_file", "ix_special", "ix_name"):
            self.assertTrue(any(index in plan and "SEARCH" in plan for plan in plans), plans)
        self.assertFalse(any("SCAN " in plan or "TEMP B-TREE" in plan for plan in plans), plans)

    def test_missing_empty_and_global(self):
        self.add(1, ("module", "driver"))
        self.add(3, ("module", "report"))
        for path in ("4.sv", "not-indexed.sv"):
            self.assertEqual(facts(self.reader, ("module",), 1, file=path), [])
        self.assertEqual([r["id"] for r in facts(self.reader, ("module",), 3)], [1, 3])
        self.assertEqual(facts(self.reader, ("module",), 0), [])
        self.assertEqual(facts(self.reader, ("report",), 1, ["common"])[0]["file"], "3.sv")

    def test_interleaved_external_index_never_leaks_other_files(self):
        self.add(1, ("module",))
        self.add(2, ("module", "report"))
        self.add(1, ("module",))
        units = facts(self.reader, ("module",), 3, file="1.sv")
        self.assertEqual([r["id"] for r in units], [1, 1])
        self.assertEqual(facts(self.reader, ("report",), 1, ["common"], "1.sv"), [])
