"""Exercise bounded summaries and source-based status without an MCP client."""

import contextlib
import io
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest

import catalog
from navigate import Reader
from protocol import invoke


class NavigationMetadata(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "rtl"
        self.root.mkdir()
        self.db = self.root.parent / "lens.db"

    def write(self, path, text):
        (self.root / path).write_text(text, encoding="utf-8")

    def build(self, mode="full", profile=None, focus=None):
        args = SimpleNamespace(
            root=self.root,
            db=self.db,
            mode=mode,
            no_uvm_auto=True,
            max_mib=None,
            checkpoint=0,
            source=[],
            detail=[],
            structure=[],
            exclude=[],
            filelist=[],
            incdir=[],
            scripts=[],
            rebuild=False,
            verify=False,
        )
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            catalog.index(args, profile=profile, focus=focus)
        reader = Reader(self.db)
        self.addCleanup(reader.db.close)
        return reader

    def test_coverage_counts_tiers_and_ignored_suffixes(self):
        self.write("core.SV", "module core; endmodule")
        self.write("helper.rb", "def run; end")
        self.write("external.vhd", "-- outside supported languages")
        self.write("broken.v", "\x00")
        for n in range(40):
            self.write("file.x%d" % n, "")
        info = self.build().overview()["coverage"]
        self.assertEqual(info["status"], "recorded")
        self.assertEqual(info["selected_files"], 3)
        self.assertEqual(info["indexed_files"], 2)
        self.assertEqual(info["skipped_files"], 1)
        self.assertEqual(info["indexed_extensions"], {".sv": 1, ".rb": 1})
        self.assertEqual(info["skipped_extensions"], {".v": 1})
        self.assertEqual(info["ignored_extensions"][".vhd"], 1)
        self.assertEqual(sum(info["ignored_extensions"].values()), 41)
        self.assertLessEqual(len(info["ignored_extensions"]), 25)
        self.assertEqual(info["hdl_files"], 1)
        self.assertEqual(info["hierarchy_files"], 1)
        self.assertEqual(info["signal_files"], 1)
        self.assertEqual(self.build().overview()["coverage"], info)

    def test_counts_aggregate_batches_and_refresh_after_definition_changes(self):
        self.write(
            "core.sv",
            "module core;\n"
            + "".join(f"missing u_{n}();\n" for n in range(2050))
            + "bus intf(); runner bench(); package_name err(); endmodule\n"
            + "interface bus; endinterface program runner; endprogram\n"
            + "package package_name; endpackage\n",
        )
        r = self.build("map")
        summary = invoke(r, "overview", {})
        self.assertEqual(summary["issues"], 0)
        info = summary["unresolved_instances"]
        self.assertEqual(info["status"], "counted")
        self.assertEqual((info["count"], info["types"]), (2051, 2))
        missing = next(row for row in info["examples"] if row["target"] == "missing")
        self.assertEqual(
            missing,
            dict(target="missing", sites=2050, name="u_0", line=2, scope="core", file="core.sv"),
        )
        self.write("ip.sv", "module missing; endmodule\nmodule missing; endmodule")
        self.build("map")
        self.assertEqual(r.overview()["unresolved_instances"]["count"], 1)
        (self.root / "ip.sv").unlink()
        self.build("map")
        self.assertEqual(r.overview()["unresolved_instances"], info)

    def test_promotions_and_legacy_database(self):
        self.write("top.sv", "module top; unknown u(); assign tie = 1'b1; endmodule")
        r = self.build("units", profile="demo")
        self.assertEqual(r.signal("top", "tie")["status"], "needs_full")
        self.assertEqual(r.overview()["coverage"]["hierarchy_files"], 0)
        self.assertEqual(r.overview()["unresolved_instances"]["count"], 0)
        self.build("units", profile="demo", focus={"top.sv": "map"})
        self.assertEqual(r.signal("top", "tie")["status"], "needs_full")
        self.assertEqual(r.overview()["coverage"]["hierarchy_files"], 1)
        self.assertEqual(r.overview()["unresolved_instances"]["count"], 1)
        self.build("units", profile="demo", focus={"top.sv": "full"})
        self.assertEqual(r.signal("top", "tie")["status"], "constant")
        self.assertEqual(r.overview()["coverage"]["signal_files"], 1)
        with contextlib.closing(sqlite3.connect(str(self.db))) as writer, writer:
            writer.execute("DELETE FROM meta WHERE k IN ('coverage','unresolved_instances')")
            writer.execute("DROP INDEX ix_outline")
        old = Reader(self.db)
        self.addCleanup(old.db.close)
        legacy = old.overview()
        self.assertEqual(legacy["unresolved_instances"]["status"], "unavailable")
        self.assertNotIn("count", legacy["unresolved_instances"])
        self.assertEqual(legacy["coverage"]["status"], "unavailable")
        self.assertEqual(legacy["coverage"]["signal_files"], 1)

    def test_shallow_walk_checks_the_direction_source(self):
        self.write("top.sv", "module top; leaf u(.q(net)); endmodule")
        self.write("leaf.sv", "module leaf(output q); assign q=1; endmodule")
        r = self.build()
        params = dict(module="top", signal="net", depth=1)
        self.assertEqual(invoke(r, "signal", params)["freshness"]["checked"], 2)
        self.write("leaf.sv", "module leaf(input q); endmodule")
        stale = invoke(r, "signal", params)
        self.assertEqual(stale["freshness"]["status"], "stale")
        self.assertEqual(stale["stale_files"], ["leaf.sv"])

    def test_legacy_writer_cannot_reuse_markers(self):
        self.write("a.sv", "module a; endmodule")
        self.write("b.sv", "module b; endmodule")
        r = self.build()
        with contextlib.closing(sqlite3.connect(str(self.db))) as db, db:
            # Emulate an old writer dropping a source and inserting the same id.
            fid = db.execute("SELECT id FROM src WHERE path='b.sv'").fetchone()[0]
            row = db.execute("SELECT * FROM src WHERE id=?", (fid,)).fetchone()
            db.execute("DELETE FROM src WHERE id=?", (fid,))
            db.execute("INSERT INTO src VALUES(?,?,?,?,?,?,?,?)", row)
            db.execute("INSERT OR REPLACE INTO meta VALUES('built_utc','another build')")
        self.assertIsNone(invoke(r, "overview", {"module": "b"})["counts"]["parameters"])
        self.assertEqual(r.overview()["coverage"]["status"], "unavailable")
        self.assertEqual(r.overview()["unresolved_instances"]["status"], "unavailable")
        self.write("b.sv", "module b #(parameter W=1); endmodule")
        self.assertEqual(
            invoke(self.build(), "overview", {"module": "b"})["counts"]["parameters"], 1
        )

    def test_large_outline_and_find_return_usable_offsets(self):
        self.write("big.v", "".join("module m%d; endmodule\n" % n for n in range(50003)))
        r = self.build("units")
        for tool, params in [("find", dict(kind="module")), ("overview", dict(file="big.v"))]:
            page = invoke(r, tool, dict(params, offset=50000, limit=1))
            self.assertEqual(page["next_offset"], 50001)
            last = invoke(r, tool, dict(params, offset=page["next_offset"]))
            self.assertEqual(len(last["items"]), 2)

    def test_signal_status_and_relative_wave_candidates(self):
        self.write(
            "stack.sv",
            """
module leaf(input d, output q); assign q = d; endmodule
module middle(output y); leaf #(.W(1)) core(.d(1'b0), .q(y)); endmodule
module top(input x, output y);
    middle block_i(.y(y));
    mystery u(.q(net));
    assign tied = 8'h10;
    always_comb if (x) cond = 1'b1;
endmodule
""",
        )
        r = self.build()
        self.assertEqual(r.signal("typo", "x")["status"], "missing_module")
        self.assertEqual(r.signal("top", "x")["status"], "port_only")
        self.assertEqual(r.signal("top", "absent")["status"], "no_drivers")
        self.assertEqual(r.signal("top", "absent", readers=True)["status"], "no_readers")
        self.assertEqual(r.signal("top", "tied")["status"], "constant")
        self.assertEqual(r.signal("top", "cond")["status"], "ok")
        self.assertEqual(r.signal("leaf", "d")["status"], "constant")
        missing = r.signal("top", "net", depth=1)
        self.assertEqual(missing["status"], "unknown_direction")
        step = missing["steps"][0]
        self.assertNotIn("wave_path", step)
        self.assertEqual(
            step["basis"], dict(definition="unique", peer_definition="missing", direction="unknown")
        )
        out = invoke(r, "signal", {"module": "top", "signal": "y", "depth": 7})
        self.assertEqual(out["status"], "ok")
        self.assertEqual(
            [s["wave_path"] for s in out["steps"]],
            ["block_i.y", "block_i.core.q", "block_i.core.q", "block_i.core.d"],
        )
        for s in out["steps"]:
            self.assertEqual(s["wave_root"], "top")
            self.assertEqual(s["basis"]["definition"], "unique")
        parent = r.signal("leaf", "d")["steps"][0]
        self.assertEqual((parent["wave_root"], parent["wave_path"]), ("middle", "core.d"))
        self.assertEqual(parent["basis"]["direction"], "known")

    def test_ambiguous_definitions_and_generated_paths(self):
        self.write(
            "alts.sv",
            """
module fork_a(output q); assign q = 0; endmodule
module fork_a(input q); endmodule
module leaf(output q); assign q = 1; endmodule
module top;
    fork_a alt(.q(net));
    if (ENABLED) begin : g leaf u(.q(gout)); end
    leaf ua[2:0](.q(abus));
endmodule
""",
        )
        r = self.build()
        dup = r.signal("fork_a", "q")
        self.assertEqual(dup["status"], "ambiguous_module")
        self.assertEqual(dup["steps"][0]["basis"]["definition"], "multiple")
        conflict = r.signal("top", "net")["steps"][0]
        self.assertEqual(conflict["basis"]["peer_definition"], "multiple")
        self.assertEqual(conflict["basis"]["direction"], "conflicting")
        for signal in ("net", "gout", "abus"):
            steps = r.signal("top", signal)["steps"]
            self.assertTrue(steps)
            self.assertFalse(any("wave_path" in s for s in steps))

    def test_middle_stars_and_literal_pattern_characters(self):
        self.write(
            "mods.sv",
            """
module axi_read_port; endmodule
module axi_write_port; endmodule
module AXI_write_port; endmodule
module a; endmodule
""",
        )
        self.write("design.rb", 'File.write("model[1]?.sv", "text")\nFile.write("model10.sv", "")')
        r = self.build()

        def find(name):
            return sorted(s["name"] for s in r.find(name=name, kind="module")["items"])

        self.assertEqual(find("axi*port"), ["axi_read_port", "axi_write_port"])
        self.assertEqual(find("*write**p*t"), ["AXI_write_port", "axi_write_port"])
        self.assertEqual(find("a*a"), [])
        self.assertEqual(find("axi*"), find("axi*port"))
        self.assertEqual(find("*"), find(""))
        self.assertEqual(find("*a" * 100 + "z"), [])
        matches = r.find(name="m*[1]?.sv", category="scripts", kind="script_file")
        self.assertEqual([s["name"] for s in matches["items"]], ["model[1]?.sv"])
