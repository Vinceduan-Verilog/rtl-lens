"""Exercise name and site budgets independently of the final symptom ranking."""

import sqlite3
import unittest

import catalog
from debug_rtl import _sample


class LocalSampling(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(catalog.TABLES)
        self.db.executemany(
            "INSERT INTO src(id,path,tier) VALUES(?,?,'full')",
            [(i, f"unit{i}.v") for i in range(1, 4)],
        )

    def add(self, rows, fid=1):
        catalog.write_facts(self.db, fid, rows)

    def test_replicas_and_shared_instance_keys(self):
        names = ("bus3_coreDropMask_q", "bus3_nextdropmask_q", "bus3_mid_drop_mask_q")

        def filler(prefix):
            for i in range(3000):
                name = f"bus3_{prefix}{i:05d}_q"
                yield "driver", "u", name, "assign", "x", i, i
                yield "bind", "u", "same", "in", prefix, i, i
                if i < 128:
                    yield "port", "u", name, "input", "", i, i

        self.add(filler("a"))
        self.add(("driver", "u", n, "assign", "x", i, i) for n in names for i in range(1, 102))
        self.add(
            [
                ("bind", "u", "same", "in", "mid_drop_mask", 41, 41),
                ("bind", "u", "same", "in", "mid_drop_mask", 42, 42),
                ("bind", "u", "same", "in", "mid_drop_mask", 43, 43),
                ("bind", "u", "writer", "out", "mid_drop_mask", 44, 44),
                ("port", "u", "core_drop_mask", "output", "", 44, 44),
            ]
        )
        self.add(filler("z"))
        trace, ticks = [], []
        self.db.set_trace_callback(trace.append)
        self.db.set_progress_handler(lambda: ticks.append(1) or len(ticks) > 800, 100)
        coverage = {}
        try:
            rows = _sample(self.db, "u", ["drop", "mask"], "unit1.v", (), coverage)
        finally:
            self.db.set_trace_callback(None)
            self.db.set_progress_handler(None, 0)
        for sql in trace:
            self.assertNotIn("OFFSET", sql.upper())
            for row in self.db.execute("EXPLAIN QUERY PLAN " + sql):
                self.assertNotIn("SCAN ", row[-1], sql)
                self.assertNotIn("TEMP B-TREE", row[-1], sql)
        self.assertLessEqual(len(rows), 912)
        self.assertEqual(len({r["id"] for r in rows}), len(rows))
        self.assertEqual(coverage["driver_scopes_sliced"], 1)
        self.assertEqual(coverage["driver_rows_sampled"], sum(r["kind"] == "driver" for r in rows))
        for name in names:
            lines = {r["first"] for r in rows if r["name"] == name}
            self.assertTrue({1, 6, 50, 51, 96, 101} <= lines, (name, lines))
            self.assertLessEqual(len(lines), 14)
        self.assertEqual(
            {r["name"] for r in rows if r["detail"] == "mid_drop_mask"}, {"same", "writer"}
        )
        self.assertIn("core_drop_mask", {r["name"] for r in rows if r["kind"] == "port"})

    def test_middle_letter_and_compound_hint(self):
        def block(prefix):
            for i in range(1024):
                code = "".join(chr(97 + (i >> shift) % 16) for shift in (8, 4, 0))
                yield "driver", "u", f"lane_{prefix}{code}", "assign", "x", i, i

        self.add(block("a"))
        self.add([("driver", "u", "lane_nextFetchGate_q", "assign", "x", 42, 42)])
        self.add(block("z"))
        rows = _sample(self.db, "u", ["fetch_gate"], "", ())
        self.assertIn("lane_nextFetchGate_q", {r["name"] for r in rows})

    def test_output_recovers_writer_in_skipped_numeric_family(self):
        name = "lane_1000_busy"
        self.add([("port", "u", name, "output", "", 1, 1)])
        self.add(("driver", "u", f"lane_{i:04d}_q", "assign", "x", i, i) for i in range(2000))
        self.add([("driver", "u", name, "assign", "x", 2400, 2400)])
        rows = _sample(self.db, "u", ["busy"], "", ())
        self.assertEqual({r["kind"] for r in rows if r["name"] == name}, {"driver", "port"})

    def test_exact_spelling_in_middle_file_and_coverage(self):
        pin = "lane_0500_PendingQ"
        for fid in (1, 2, 3):
            self.add(
                (("driver", "u", f"lane_{i:04d}_q", "assign", "y", i, i) for i in range(1000)), fid
            )
            self.add((("driver", "u", pin, "assign", "x", i, i) for i in range(1, 201)), fid)
            self.add((("driver", "other", pin, "assign", "z", i, i) for i in range(100)), fid)
        coverage = {}
        rows = _sample(self.db, "u", [pin.lower()], "unit2.v", (), coverage, pins=[pin])
        self.assertEqual({(r["scope"], r["path"]) for r in rows}, {("u", "unit2.v")})
        self.assertIn(100, {r["first"] for r in rows if r["name"] == pin})
        self.add([("driver", "tiny", "q", "assign", "in", 4, 4)])
        only = _sample(self.db, "tiny", [], "", (), coverage)
        self.assertEqual(len(only), 1)
        self.assertEqual(
            coverage, {"driver_rows_sampled": len(rows) + 1, "driver_scopes_sliced": 1}
        )
