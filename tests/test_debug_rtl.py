"""Local symptom clues must stay bounded even for a large repeated module."""

from pathlib import Path
import sqlite3
from types import SimpleNamespace
import unittest

import catalog
from debug_rtl import candidates
import stream_sv


EXAMPLE = Path(__file__).resolve().parents[1] / "example" / "rtl"


class DebugRTL(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(catalog.TABLES)
        self.reader = SimpleNamespace(db=self.db)

    def add(self, path, text, tier="full"):
        fid = self.db.execute(
            "INSERT INTO src(path,lang,tier) VALUES(?,?,?)", (path, "sv", tier)
        ).lastrowid
        rows = catalog.emit(text, "sv")
        if tier == "map":
            rows = (r for r in rows if r[0] in stream_sv.KEEP)
        if tier == "units":
            rows = (r for r in rows if r[0] == "module")
        catalog.write_facts(self.db, fid, rows)
        return fid

    def test_stall_data_and_reset_are_different(self):
        self.add("rtl/byte_stage.sv", (EXAMPLE / "byte_stage.sv").read_text("utf-8"))
        stall = candidates(self.reader, "byte_stage", ["stall"], ["ready"], limit=3)
        self.assertEqual(len(stall), 3)
        self.assertEqual([s["signal"] for s in stall[:2]], ["in_ready", "full_q"])
        self.assertIn("full_q", stall[0]["detail"])
        self.assertEqual((stall[1]["line"], stall[1]["kind"]), (24, "driver"))
        self.assertIn("in_ready", stall[1]["detail"])
        self.assertIn("feeds in_ready", stall[1]["reason"])
        data = candidates(self.reader, "byte_stage", ["data"], [])
        self.assertEqual(data[0]["signal"], "data_q")
        self.assertIn("in_ready && in_valid", data[0]["detail"])
        reset = candidates(self.reader, "byte_stage", ["reset"], [])
        self.assertEqual((reset[0]["signal"], reset[0]["line"]), ("full_q", 22))
        self.assertIn("negedge rst_n", reset[0]["detail"])
        self.assertNotIn("clk", {r["signal"] for r in reset})

    def test_instances_and_disambiguation(self):
        text = (EXAMPLE / "stream_top.sv").read_text("utf-8")
        for tier in ("units", "map", "full"):
            self.add(tier + ".sv", text, tier)
        self.assertEqual(candidates(self.reader, "stream_top", ["stall"], [], file="units.sv"), [])
        light = candidates(self.reader, "stream_top", ["stall"], [], file="map.sv")
        self.assertEqual(light[0]["signal"], "in_ready")
        self.assertEqual(light[0]["detail"], "output in_ready")
        self.assertEqual({r["kind"] for r in light}, {"port"})
        full = candidates(self.reader, "stream_top", ["stall"], ["mid_ready"], file="full.sv")
        self.assertEqual(full[0]["signal"], "mid_ready")
        self.assertEqual(full[0]["kind"], "bind")
        self.assertIn("out_ready(mid_ready)", full[0]["detail"])
        self.assertEqual({r["file"] for r in full}, {"full.sv"})
        self.assertEqual(candidates(self.reader, "stream_top", [], [], file="../other.sv"), [])

    def test_register_with_uninformative_name_and_x_literal(self):
        self.add(
            "local.v",
            """module local_top(input clk,input x,input y,output ready,output data);
          reg q;
          assign ready = !q;
          always @(posedge clk) if (x) q <= y;
          assign data = 8'hxx;
        endmodule""",
        )
        stall = candidates(self.reader, "local_top", ["stall"], [], limit=2)
        self.assertIn("q", {r["signal"] for r in stall})
        unknown = candidates(self.reader, "local_top", ["xprop"], [], limit=1)
        self.assertEqual(unknown[0]["signal"], "data")
        self.assertIn("X/Z literal", unknown[0]["reason"])
        self.assertEqual(candidates(self.reader, "local_top", [], [], limit=0), [])

    def test_indexed_budget_and_repeated_rows(self):
        # Place a wanted identifier in the middle, behind many equal-key rows.
        fid = self.add("large.v", "module top; endmodule")
        self.db.executemany(
            "INSERT INTO fact(fid,scope,kind,name,target,detail,first) VALUES(?,?,?,?,?,?,?)",
            (
                (fid, "top", kind, side, "d", "net_1", i + 1)
                for kind in ("bind", "driver")
                for side in ("aaa", "zzz")
                for i in range(6000)
            ),
        )
        self.add("other.v", "module top(input a,output shared); assign shared=a; endmodule")
        self.db.execute(
            "INSERT INTO fact(fid,scope,kind,name,target,detail,first) "
            "VALUES(?, 'top','driver','cfg_latch','assign','enable',17)",
            (fid,),
        )
        calls = []
        self.db.set_progress_handler(lambda: calls.append(1) or len(calls) > 40, 1000)
        try:
            config = candidates(self.reader, "top", ["config"], ["cfg_latch"], file="large.v")
            other = candidates(self.reader, "top", [], [], file="other.v")
        finally:
            self.db.set_progress_handler(None, 0)
        self.assertEqual(config[0]["signal"], "cfg_latch")
        self.assertEqual(len({r["signal"] for r in config}), len(config))
        self.assertEqual(other[0]["signal"], "shared")
        self.assertEqual({r["file"] for r in other}, {"other.v"})


if __name__ == "__main__":
    unittest.main()
