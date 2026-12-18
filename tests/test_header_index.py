"""Check header discovery, streaming and upgrade behavior through the on-disk index."""

import sqlite3
import unittest
from argparse import Namespace
from contextlib import closing, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import catalog
import stream_sv
from navigate import Reader


class HeaderIndex(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "src"
        self.db = self.root.parent / "index.db"
        self.write("top.sv", 'package outer;\n`include "all.svh"\nendpackage\n')
        self.write("design.f", "+incdir+inc\ntop.sv\n")

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf8"))
        return path

    def build(self, mode="units"):
        args = Namespace(
            root=self.root,
            db=self.db,
            filelist=["design.f"],
            source=[],
            scripts=[],
            incdir=[],
            paths="root",
            exclude=[],
            detail=[],
            structure=[],
            max_mib=None,
            mode=mode,
            no_uvm_auto=False,
            checkpoint=1,
            rebuild=False,
            verify=False,
        )
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            return catalog.index(args)

    def names(self):
        with closing(sqlite3.connect(str(self.db))) as db:
            return [r[0] for r in db.execute("SELECT path FROM src ORDER BY path")]

    def test_units_literal_include_closure_and_stale_removal(self):
        self.write("inc/all.svh", '`include /* a */ "inner/types.SVH"\n`include "misc.vh"\n')
        self.write("inc/inner/types.SVH", '`include "../all.svh"\ntypedef logic flag_t;\n')
        self.write("inc/misc.vh", "`define BITS 7\n")
        self.write("inc/unused.svh", "typedef int spare_t;")
        self.assertEqual(self.build()["indexed"], 4)
        self.assertEqual(self.build()["reused"], 4)
        self.assertEqual(
            self.names(), ["inc/all.svh", "inc/inner/types.SVH", "inc/misc.vh", "top.sv"]
        )
        r = Reader(self.db)
        with closing(r.db):
            hit = r.find(kind="typedef", name="flag_t")["items"][0]
            self.assertNotIn("scope", hit)
            self.assertEqual(hit["line"], 2)
            self.assertEqual(r.find(kind="define", name="BITS")["items"][0]["detail"], "7")
            self.assertEqual(r.overview()["issues"], 0)
        self.write("inc/all.svh", '`include "misc.vh"\n')
        stats = self.build()
        self.assertEqual((stats["indexed"], stats["reused"]), (1, 2))
        self.assertEqual(self.names(), ["inc/all.svh", "inc/misc.vh", "top.sv"])

    def test_ignore_comments_strings_macro_bodies_and_nonheaders(self):
        self.write("inc/decoy.svh", "typedef bit wrong_t;")
        self.write("inc/data.txt", "module wrong; endmodule")
        self.write("inc/all.svh", "`define REAL 3\n")
        self.write("../foreign.svh", "typedef bit outside_t;")
        self.write(
            "top.sv",
            r"""/* `include "decoy.svh" */
module top;
    initial $display("text `include \"decoy.svh\"");
    // `include "decoy.svh"
    `define GENERATE \
      `include "decoy.svh"
    `include "data.txt"
    `include "../foreign.svh"
    `include "all.svh"
endmodule
""",
        )
        with patch.object(stream_sv, "BLOCK", 1):
            self.build()
        self.assertEqual(self.names(), ["inc/all.svh", "top.sv"])
        r = Reader(self.db)
        with closing(r.db):
            self.assertEqual(r.overview()["issues"], 1)
            self.assertFalse(r.find(name="decoy.svh")["items"])
            self.assertEqual(r.find(name="all.svh")["items"][0]["line"], 9)
            self.assertEqual(r.find(name="top")["items"][0]["end"], 10)

    def test_directives_and_virtual_methods_across_windows(self):
        text = r"""`ifndef MSG_H
`define MSG_H
`define ADD(a,b) \
  ((a) + \
   (b))
package msg;
virtual class C;
  pure virtual function int size();
  extern virtual task init();
  virtual function void foo();
    localparam int HIDDEN = 42;
  endfunction
  typedef enum {ONE, TWO} state_t;
endclass
localparam int A=1, B=2;
endpackage
`endif
"""
        path = self.write("inc/all.svh", text.replace("\n", "\r\n"))
        for tier in ("units", "map", "full"):
            for block in (1, 47, 65536):
                with self.subTest(tier=tier, block=block), patch.multiple(
                    stream_sv, BLOCK=block, WINDOW=8
                ):
                    stream = stream_sv.Blocks(path, self.fail)
                    rows = list(stream_sv.extract(stream, tier))
                    self.assertIn(("define", "", "ADD", "", "(a,b) ((a) + (b))", 3, 5), rows)
                    self.assertIn(("enum_member", "C", "ONE", "state_t", "", 13, 13), rows)
                    self.assertEqual([r[2] for r in rows if r[0] == "typedef"], ["state_t"])
                    self.assertEqual(
                        [r[1:3] for r in rows if r[0] == "localparam"], [("msg", "A"), ("msg", "B")]
                    )
                    if tier == "full":
                        self.assertEqual([r[2] for r in rows if r[0] == "class"], ["C"])
                        self.assertEqual(
                            [r[2] for r in rows if r[0] == "method"], ["size", "init", "foo"]
                        )

    def test_legacy_units_are_upgraded_once(self):
        self.write("inc/all.svh", "typedef bit alive_t;\n")
        self.build()
        with closing(sqlite3.connect(str(self.db))) as db, db:
            db.execute("DROP TRIGGER header_drop")
            db.execute("DROP TABLE header_sources")
            db.execute("DROP INDEX ix_header_outline")
            db.execute("DELETE FROM fact WHERE kind IN ('include','typedef')")
        self.assertEqual(self.build()["indexed"], 2)
        self.assertEqual(self.build()["reused"], 2)
        r = Reader(self.db)
        with closing(r.db):
            self.assertEqual(len(r.find(name="alive_t")["items"]), 1)

    def test_full_small_and_streamed_parent_directives_match(self):
        parent = '`define BODY \\\n `include "wrong.svh"\n`include "all.svh"\n'
        self.write("inc/all.svh", "typedef bit alive_t;\n")
        self.write("inc/wrong.svh", "typedef bit wrong_t;\n")
        for padding in ("", "// pad\n" * 150000):
            self.write("top.sv", parent + padding)
            self.build("full")
            self.assertEqual(self.names(), ["inc/all.svh", "top.sv"])
            r = Reader(self.db)
            with closing(r.db):
                hit = r.find(kind="define", name="BODY")["items"][0]
                self.assertEqual((hit["line"], hit["end"]), (1, 2))
                self.assertEqual(hit["detail"], '`include "wrong.svh"')
