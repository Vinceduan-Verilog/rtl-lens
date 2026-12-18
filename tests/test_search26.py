"""Indexed search boundaries for hot nets, alternative writes and literal fragments."""

from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

import catalog
from debug_rtl import upstream_updates
from debug_sample import sample
from debug_scopes import probe
from debug_start import DECLARATIONS
from navigate import Reader, _name_matches
from protocol import invoke


class Search26(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.index = self.root / "catalog.db"
        self.db = sqlite3.connect(str(self.index))
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(catalog.TABLES + "PRAGMA user_version=9021;")
        self.db.executemany(
            "INSERT INTO meta VALUES (?, ?)",
            [("schema", catalog.SCHEMA), ("state", "ready"), ("root", str(self.root))],
        )

    def add(self, fid, facts):
        self.db.execute(
            "INSERT INTO src(id,path,tier,lang,lines,size,mtime) VALUES(?,?,'full','sv',10,1,1)",
            (fid, f"{fid}.sv"),
        )
        catalog.write_facts(self.db, fid, facts)

    def reader(self):
        self.db.commit()
        r = Reader(self.index)
        self.addCleanup(r.db.close)
        return r

    def test_repeated_pin_found_after_the_declaration_page(self):
        # The same module name exists in many files, both limits apply.
        for fid in range(1, 20):
            self.add(fid, catalog.emit("module leaf; assign ready = valid; endmodule", "sv"))
        filler = "".join(f"module t{i}; endmodule\n" for i in range(DECLARATIONS + 5))
        self.add(20, catalog.emit(filler + "module leaf; assign ready = valid; endmodule", "sv"))
        r = self.reader()
        out = invoke(
            r, "debug_start", dict(symptom="unexpected value", terms="ready", file="20.sv")
        )
        self.assertTrue(out["coverage"]["declaration_cap_hit"])
        self.assertEqual(out["signals"][0]["signal"], "ready")
        self.assertEqual({s["file"] for s in out["signals"]}, {"20.sv"})

    def test_hot_prefix_skips_runs_and_file_order_changes(self):
        def runs(scope, count, name):
            return (("driver", scope, name, "assign", "src", i, i) for i in range(count))

        self.add(1, runs("old", 20000, "bank_busy"))
        self.add(2, runs("match", 1, "bank_busy"))
        self.add(3, runs("other", 5000, "bank_busy"))
        self.add(4, [])
        self.assertFalse(probe(self.db, ["bank_busy"], [], "4.sv"))
        self.assertFalse(probe(self.db, ["bank_busy"], [], "missing.sv"))
        for scope in ("match", "promoted"):
            if scope == "promoted":
                catalog.drop_source(self.db, 2)
                self.add(2, runs(scope, 1, "bank_busy"))
            statements, ticks = [], []
            self.db.set_trace_callback(statements.append)
            self.db.set_progress_handler(lambda: ticks.append(1) or len(ticks) > 50, 100)
            try:
                pins = probe(self.db, ["bank_busy"], [], "2.sv")
                aliases = probe(self.db, [], ["bank"], "2.sv")
            finally:
                self.db.set_progress_handler(None, 0)
                self.db.set_trace_callback(None)
            self.assertEqual(pins, {(2, scope): 69})
            self.assertEqual(aliases, {(2, scope): 28})
            for sql in statements:
                for plan in self.db.execute("EXPLAIN QUERY PLAN " + sql):
                    self.assertNotIn("TEMP B-TREE", plan[-1], sql)
                    self.assertNotIn("SCAN ", plan[-1], sql)

    def test_exact_local_pin_precedes_repeated_extensions(self):
        self.add(1, [("driver", "wanted", "abc", "assign", "x", 1, 1)])
        catalog.write_facts(
            self.db,
            1,
            (("driver", "other", "abc_valid", "assign", "x", i, i) for i in range(2, 40)),
        )
        self.db.execute("PRAGMA reverse_unordered_selects=ON")
        self.assertEqual(probe(self.db, ["abc"], [], "1.sv")[(1, "wanted")], 69)

    def test_prefix_checks_local_names_beyond_global_limit(self):
        self.add(1, (("port", "a", f"addr_{i}", "input", "", i, i) for i in range(200)))
        self.add(2, [("port", "b", "addr_z", "input", "", 3, 3)])
        self.assertEqual(probe(self.db, [], ["addr"], "2.sv"), {(2, "b"): 24})
        self.assertFalse(probe(self.db, [], ["none"], "2.sv"))

    def test_external_nonconsecutive_rows_do_not_leak(self):
        self.add(1, [("port", "leaf", "a", "input", "", 1, 1)])
        self.add(2, (("driver", "alien", "ready", "assign", "b", i, i) for i in range(20)))
        catalog.write_facts(self.db, 1, [("port", "leaf", "ready", "input", "", 9, 9)])
        self.assertEqual(probe(self.db, ["ready"], [], "1.sv"), {(1, "leaf"): 69})
        self.assertFalse(probe(self.db, ["a"], [], "2.sv"))

    def test_repeated_ports_sample_edges_and_middle(self):
        self.add(
            1,
            (
                ("port", "unit", name, "input", "", i, i)
                for name in ("aaa", "mid", "zzz")
                for i in range(1, 101)
            ),
        )
        s = sample(self.db, "unit", [], "", (), pins=["mid"])
        lines = {r["first"] for r in s if r["name"] == "mid"}
        self.assertTrue({1, 2, 50, 99, 100} <= lines)
        self.assertLessEqual(len(lines), 6)

    def test_full_site_budget_still_keeps_both_port_edges(self):
        terms = [f"bus{i}" for i in range(8)]
        pins = [f"mid{i}" for i in range(16)]

        def dense():
            for i in range(32):
                yield "driver", "u", "front", "assign", "d", i, i
            for kind in ("port", "driver", "bind"):
                for prefix in ("A", "z"):
                    for i in range(60):
                        yield kind, "u", prefix, "", "d", i, i
                for term in terms:
                    for spelling in (term, term.upper()):
                        for i in range(10):
                            yield kind, "u", spelling, "", "d", i, i
                for name in pins:
                    for i in range(1, 17):
                        yield kind, "u", name, "", name, i, i
            for i in range(32):
                yield "driver", "u", "rear", "assign", "d", i, i

        self.add(1, dense())
        rows = sample(self.db, "u", terms, "1.sv", terms, pins=pins)
        self.assertLessEqual(len(rows), 912)
        sites = {r["first"] for r in rows if r["kind"] == "port" and r["name"] == pins[-1]}
        self.assertTrue({1, 16} <= sites)

    def test_same_role_operands_and_write_alternatives(self):
        source = """module sel;
assign cp = en;
assign a = src;
assign b = alt;
always_ff @(posedge clk) out <= cp ? a : b;
endmodule
"""
        self.add(1, catalog.emit(source, "sv"))
        catalog.write_facts(
            self.db, 1, (("driver", "sel", "a", "assign", "d", i, i) for i in range(7, 33))
        )
        lead = dict(signal="out", line=5, module="sel", file="1.sv", kind="driver", tier="full")
        rows = list(upstream_updates(self.reader(), [lead]))
        self.assertEqual(
            [(r["name"], r["role"]) for r in rows],
            [("a", "data_candidate"), ("cp", "selector_candidate"), ("b", "data_candidate")],
        )
        extra = rows[0]["other_write_lines"]
        self.assertLessEqual(len(extra), 5)
        self.assertIn(32, extra)
        self.assertNotIn(rows[0]["line"], extra)

    def test_lead_near_last_assignment_and_ambiguous_origins(self):
        source = "module m;\nassign p = a;\n"
        source += "always_ff @(posedge c) q <= p;\n" * 12
        self.add(1, catalog.emit(source + "endmodule\n", "sv"))
        lead = dict(signal="q", line=14, module="m", file="1.sv", kind="driver", tier="full")
        self.assertEqual([x["name"] for x in upstream_updates(self.reader(), [lead])], ["p"])
        catalog.write_facts(self.db, 1, [("driver", "m", "q", "assign", "d", 14, 14)])
        self.assertEqual(list(upstream_updates(self.reader(), [lead])), [])

    def test_infix_literal_strict_case_special_chars_and_paging(self):
        names = ["z_X", "a_x", "y_x", "a_x_more", "literal?[2]_", "100%_ok", "abc", "abcabc"]
        self.add(1, (("driver", "u", n, "assign", "p", i, i) for i, n in enumerate(names, 1)))
        r = self.reader()
        seen = []
        r.db.create_function("name_matches", 2, lambda n, p: seen.append(p) or _name_matches(n, p))
        patterns = (
            "*_x*", "**_x***", "*?[*", "*[2]*", "*%_*", "*X*", "*X",
            "a*c", "abc*abc", "*a*x*", "*_?*", "a*",
        )
        for pat in patterns:
            with self.subTest(pattern=pat):
                offset, hits = 0, []
                while offset is not None:
                    page = r.find(name=pat, kind="driver", limit=2, offset=offset)
                    hits.extend(item["name"] for item in page["items"])
                    offset = page["next_offset"]
                self.assertCountEqual(hits, [n for n in names if _name_matches(n, pat)])
        self.assertIn("abc*abc", seen)
        self.assertNotIn("*_x*", seen)
        self.assertNotIn("*?[*", seen)
