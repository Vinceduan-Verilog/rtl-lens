"""Cross-file search and numeric evidence, using small synthetic designs."""

from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import catalog
from debug_start import vocabulary
from navigate import Reader
from protocol import encode, invoke, MAX_BYTES
import source_search


class EvidenceSearch(unittest.TestCase):
    def make(self, sources):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        db = self.root / "index.sqlite"
        with closing(sqlite3.connect(str(db))) as conn:
            conn.executescript(catalog.TABLES + "PRAGMA user_version=9021;")
            conn.executemany(
                "INSERT INTO meta VALUES (?,?)",
                [("root", str(self.root)), ("schema", catalog.SCHEMA), ("state", "ready")],
            )
            for i, (name, source) in enumerate(sources.items(), 1):
                path = self.root / name
                path.parent.mkdir(exist_ok=True, parents=True)
                path.write_bytes(source.encode())
                st = path.stat()
                conn.execute(
                    "INSERT INTO src(id,path,lang,mtime,size,lines,tier) "
                    "VALUES(?,?,'sv',?,?,?,'units')",
                    (i, name, st.st_mtime_ns, st.st_size, len(source.splitlines())),
                )
            conn.commit()
        self.r = Reader(db)
        self.addCleanup(self.r.db.close)

    def page(self, text, **opts):
        return self.r.query("search_file", dict(text=text, **opts))

    def test_register_literal_and_test_vector(self):
        self.make(
            {
                "csr.sv": "localparam STATUS=16'h0_AbC;\nlocalparam OTHER=32'hdaBc;\n",
                "stim.svh": "check(32'h00000abc, 513);\n// 0xabc\n",
            }
        )
        out = invoke(self.r, "debug_start", dict(symptom="寄存器 0xAbC 读值错误。"))
        self.assertIn("register", out["categories"])
        self.assertIn("readers=true", out["checks"][0])
        self.assertEqual(
            {(s["file"], s["line"]) for s in out["evidence"]}, {("csr.sv", 1), ("stim.svh", 1)}
        )
        self.assertLessEqual(out["coverage"]["bytes_read"], 2 * 1024**2)
        scoped = invoke(self.r, "debug_start", dict(symptom="APB read 0xabc", file="csr.sv"))
        self.assertEqual([s["file"] for s in scoped["evidence"]], ["csr.sv"])
        hidden = invoke(self.r, "debug_start", dict(symptom="APB read 0xabc", module="other"))
        self.assertFalse(hidden["evidence"])

    def test_decimal_and_stale(self):
        self.make({"x.sv": "send(16385);\nrun(1638);\n", "y.sv": "send(1638);\n"})
        (self.root / "y.sv").write_bytes(b"changed\n")
        d = invoke(self.r, "debug_start", {"symptom": "1638 bytes mismatch"})
        self.assertEqual([(s["file"], s["line"]) for s in d["evidence"]], [("x.sv", 2)])
        self.assertTrue(d["coverage"]["needs_refresh"])
        self.assertEqual(d["coverage"]["skipped"], 1)

    def test_x_dimensions_and_unknown(self):
        for phrase in ("8 x 64", "64 frames x 8 bytes", "32 列 X 8 行", "2x8", "0x3000"):
            cat = vocabulary(phrase, "", {"components": []})[0]
            self.assertNotIn("xprop", cat)
        for phrase in ("32 rows x 16 bytes, X on output", "Z on bus", "数据变成 X"):
            self.assertIn("xprop", vocabulary(phrase, "", {"components": []})[0])

    def test_before_and_after_file_boundaries(self):
        self.make({"z.sv": "hit\nmiss\nhit\n", "a.sv": "hit_id\nhit\nhit\n", "w.svh": "hit\n"})
        cursor = {}
        got = []
        for _ in range(9):
            page = self.page("hit", limit=1, whole_word=True, **cursor)
            got.extend((i["file"], i["line"]) for i in page["items"])
            if page["stop"] == "eof":
                break
            cursor = dict(offset=page["next_offset"], line=page["next_line"])
        self.assertEqual(got, [("a.sv", 2), ("a.sv", 3), ("w.svh", 1), ("z.sv", 1), ("z.sv", 3)])
        part = self.page("hit", contains="z.sv")
        self.assertEqual(len(part["items"]), 2)
        self.assertEqual(part["stop"], "eof")
        with self.assertRaises(ValueError):
            self.page("hit", contains="z", file="z.sv")
        with self.assertRaises(ValueError):
            self.page("hit", file="")

    def test_page_budget_and_skip_removed(self):
        self.make({"a.v": "foo\n", "b.v": "hit\n", "c.v": "hit\n"})
        with patch.object(source_search, "BUDGET", 6):
            page = self.page("hit")
            self.assertEqual(
                (page["stop"], page["next_offset"], page["next_line"]), ("budget", 1, 1)
            )
            self.assertLessEqual(page["scanned_bytes"], 6)
        (self.root / "b.v").unlink()
        page = self.page("hit", offset=1)
        self.assertEqual(page["stop"], "skipped")
        self.assertEqual(page["next_offset"], 2)
        self.assertEqual(self.page("hit", offset=2)["items"][0]["file"], "c.v")

    def test_protocol_response_budget_cursor(self):
        self.make({"x%d.v" % i: ("hit " + "寄" * 150 + "\n") * 7 for i in range(8)})

        # Use the project tool through the managed call contract.
        class Client:
            def call(_, name, args, read):
                return read(self.r, name, args)

        cursor = {}
        hits = []
        for _ in range(10):
            page = invoke(Client(), "search_file", dict(text="hit", limit=40, **cursor))
            self.assertLessEqual(len(encode(page).encode()), MAX_BYTES)
            hits.extend((v["file"], v["line"]) for v in page["items"])
            if page["stop"] == "eof":
                break
            cursor = dict(offset=page["next_offset"], line=page["next_line"])
        self.assertEqual(hits, [("x%d.v" % i, n) for i in range(8) for n in range(1, 8)])

    def test_prefix_and_file_budgets(self):
        self.make({"x%d.sv" % i: "// " + ("a" * 1024) + "\ncheck(0x7e1);\n" for i in range(52)})
        with patch("debug_literals.SCAN_BYTES", 2000):
            out = invoke(self.r, "debug_start", {"symptom": "reg 0x7e1"})
            self.assertEqual(out["coverage"]["bytes_read"], 2000)
            self.assertEqual(len(out["evidence"]), 1)
        self.assertEqual(
            invoke(self.r, "debug_start", {"symptom": "reg 0x7e1"})["coverage"]["literal_prefixes"],
            48,
        )

    def test_numeric_bounds_and_invalid_context(self):
        self.make({"x.sv": "assign flag = '0;\n"})
        out = invoke(self.r, "debug_start", {"symptom": "9" * 4096})
        self.assertEqual(out["evidence"], [])
        with self.assertRaisesRegex(ValueError, "0\\.\\.512"):
            invoke(self.r, "snippet", dict(file="x.sv", line=1, context=513))
