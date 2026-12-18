"""Exercise streamed headers, the SQLite refresh path and the public queries."""

import unittest
from argparse import Namespace
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import catalog
import stream_sv
from navigate import Reader


class SemanticTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / "test.db"

    def write(self, name, text):
        (self.root / name).write_bytes(text.encode("utf8"))

    def build(self, manifest, mode="units"):
        self.write("test.f", manifest)
        args = Namespace(
            root=self.root,
            db=self.db,
            filelist=["test.f"],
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
            checkpoint=0,
            rebuild=False,
            verify=False,
        )
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            self.stats = catalog.index(args)
        reader = Reader(self.db)
        self.addCleanup(reader.db.close)
        return reader

    def test_conditions_change_without_reparse(self):
        self.write(
            "defs.svh",
            """`ifdef ON
typedef logic quick_t;
`elsif SLOW
typedef logic slow_t;
`else
typedef logic other_t;
`endif
`undef ON
`ifndef ON
typedef logic final_t;
`endif
""",
        )
        r = self.build("+define+ON=0+SLOW\ndefs.svh")

        def states(reader):
            return {
                row["name"]: row["config_state"] for row in reader.find(kind="typedef")["items"]
            }

        self.assertEqual(
            states(r),
            dict(quick_t="enabled", slow_t="disabled", other_t="disabled", final_t="enabled"),
        )
        item = r.find(kind="config_define", name="O*")["items"][0]
        self.assertEqual((item["file"], item["line"], item["detail"]), ("test.f", 1, "0"))
        r = self.build("-D SLOW=1\ndefs.svh")
        self.assertEqual(self.stats["reused"], 1)
        self.assertEqual(
            states(r),
            dict(quick_t="unknown", slow_t="unknown", other_t="disabled", final_t="enabled"),
        )
        self.assertEqual(r.find(kind="config_define", name="ON")["items"], [])

    def test_macros_and_provenance(self):
        self.write(
            "defs.svh",
            r"""`define OUT(x) \
  (`WIDTH + x)
`ifdef ENABLE
localparam W = `OUT(`WIDTH); // `HIDDEN
`endif
string s = "`HIDDEN";
/* `HIDDEN */
`include "defs.vh"
`ifdef ENABLE
localparam C=1;
`endif
""",
        )
        self.write("defs.vh", "`define WIDTH 8\n")
        with patch.object(stream_sv, "BLOCK", 1):
            r = self.build("-DENABLE\ndefs.svh")
        page = r.find(kind="macro_ref")["items"]
        self.assertEqual(
            [(row["name"], row["line"]) for row in page], [("WIDTH", 2), ("OUT", 4), ("WIDTH", 4)]
        )
        self.assertEqual(page[0]["target"], "OUT")
        self.assertEqual(page[0]["candidates"][0]["file"], "defs.vh")
        self.assertEqual(page[1]["config_state"], "enabled")
        self.assertEqual(r.find(name="C")["items"][0]["config_state"], "unknown")

    def test_cross_file_type_candidates(self):
        self.write(
            "use.svh",
            """typedef p::word_t alias_t;
word_t counter;
typedef q::ghost_t ghost_alias;
""",
        )
        self.write("p.sv", "package p; typedef int word_t; endpackage")
        self.write("r.svh", "package r; typedef bit word_t; endpackage")
        for mode in ("map", "full"):
            r = self.build("p.sv\nr.svh\nuse.svh", mode)
            page = r.find(kind="type_ref", file="use.svh")["items"]
            self.assertEqual(
                [row["resolution"] for row in page], ["candidate", "ambiguous", "unresolved"]
            )
            self.assertEqual(page[0]["candidates"][0]["file"], "p.sv")
            self.assertNotIn("scope", page[1])
            self.assertEqual(len(page[1]["candidates"]), 2)

    def test_nested_branches_and_duplicates(self):
        self.write(
            "cfg.vh",
            """`define N 2
`ifdef YES
`ifndef MISS
localparam K=`N;
`else
localparam B=`ABSENT;
`endif
`endif
`ifdef YES && UNKNOWN
typedef bit maybe_t;
`endif
""",
        )
        r = self.build("-DYES +define+N=0+N=1+N=3\ncfg.vh")
        result = r.query("overview", {"file": "cfg.vh"})
        refs = [x for x in result["items"] if x["kind"] == "macro_ref"]
        self.assertEqual([x["resolution"] for x in refs], ["ambiguous", "unresolved"])
        self.assertEqual(len(refs[0]["conditions"]), 2)
        self.assertEqual(refs[0]["config_state"], "unknown")
        self.assertTrue(refs[0]["more_candidates"])
        self.assertEqual(r.find(name="maybe_t")["items"][0]["config_state"], "unknown")
        cfg = r.query("find", {"kind": "config_define", "name": "N", "limit": 2})
        self.assertEqual(cfg["next_offset"], 2)
        self.assertEqual(cfg["freshness"]["status"], "unchecked")

    def test_refresh_drops_old_guards_and_updates_candidates(self):
        self.write("base.vh", "`ifdef FLAG\ntypedef logic t_t;\n`endif\n")
        self.write("use.vh", "t_t x;\n")
        r = self.build("-DFLAG\nbase.vh\nuse.vh")
        query = {"kind": "type_ref", "name": "t_t"}
        ref = r.query("find", query)["items"][0]
        self.assertEqual(ref["candidates"][0]["config_state"], "enabled")
        self.write("base.vh", "// no flag\ntypedef int y_t;\n")
        r = self.build("-DFLAG\nbase.vh\nuse.vh")
        self.assertEqual(self.stats["reused"], 1)
        self.assertEqual(r.query("find", query)["items"][0]["resolution"], "unresolved")
        self.assertNotIn("config_state", r.find(name="y_t")["items"][0])
