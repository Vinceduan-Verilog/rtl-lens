"""High fanout shortcuts must preserve the exact named-port query."""
import sqlite3
import subprocess
import sys
import unittest
from pathlib import Path

import test_path_limits_followup as fixture


def fanout(n, *, extra="", mode="input", decl=True):
    leaf = f"module sink({mode} d); endmodule\n" if decl else ""
    return (leaf + "module drive(output q); endmodule\nmodule top(input clk);\n"
            + "\n".join(f"sink load_{i}(.d(clk));" for i in range(n))
            + "\n" + extra + "\nendmodule")


class Fanout(unittest.TestCase):
    build = fixture.PathLimits.build
    ask = fixture.PathLimits.ask

    def trace(self, **opts):
        seen = []
        self.r.db.set_trace_callback(seen.append)
        try:
            steps = self.ask("clk", **opts)["steps"]
        finally:
            self.r.db.set_trace_callback(None)
        return steps, any("SELECT w.site FROM wiring" in q for q in seen)

    def test_skip_only_when_every_named_connection_is_the_wrong_direction(self):
        self.build(fanout(2051))
        self.assertEqual(self.trace(), ([], False))
        rows, slow = self.trace(readers=True, limit=8)
        self.assertTrue(slow)
        self.assertEqual(len(rows), 8)
        self.build(fanout(2051, mode="output"))
        self.assertEqual(self.trace(readers=True), ([], False))
        rows, slow = self.trace(limit=7)
        self.assertTrue(slow)
        self.assertEqual(len(rows), 7)

    def test_no_fake_net_at_a_clipped_identifier_boundary(self):
        prefix = "a" * (277 - len(" | half"))
        self.build(f"module top(input {prefix}, seed, output y); "
                   f"wire half; assign half=seed; assign y={prefix} | half_signal; endmodule")
        result = self.ask("half", readers=True)
        self.assertTrue(result["truncated"])
        self.assertFalse(result["steps"])
        self.assertNotIn("half", [s.get("name") for s in self.ask("y", depth=2)["steps"]])

    def test_long_connection_after_a_large_input_only_fanout(self):
        elements = ",".join(f"n{i:04d}" for i in range(90))
        self.build(fanout(67, extra="drive tail(.q({" + elements + ",clk}));"))
        out = self.ask("clk")
        self.assertTrue(out["truncated"])
        self.assertTrue(any("500" in s for s in out["notes"]))
        path = self.ask("clk", to_module="drive", to_signal="q")
        self.assertEqual(path["status"], "interrupted")
        self.assertIn("clipped_binding", path["stops"])

    def test_pruning_checks_freshness_of_opposite_child(self):
        self.build(fanout(71, decl=False))
        root = self.r.root
        child = root / "leaf.sv"
        child.write_text("module sink(input d); endmodule\n", encoding="utf8")
        (root / "list.f").write_text("top.sv\nleaf.sv\n", encoding="utf8")
        subprocess.run([sys.executable, "-IB", str(Path(__file__).resolve().parents[1] / "lens.py"),
                        "index", "--root", str(root), "--db", str(root / "live.db"), "-f", "list.f",
                        "--mode", "full"], capture_output=True, check=True)
        self.r = fixture.Reader(root / "live.db")
        self.addCleanup(self.r.db.close)
        self.assertEqual(self.ask("clk")["freshness"]["checked"], 2)
        child.write_text("module sink(output d); endmodule\n", encoding="utf8")
        self.assertEqual(self.ask("clk")["freshness"]["status"], "stale")

    def test_disabled_bindings_still_consume_the_site_limit(self):
        body = "module drive(output q); endmodule\nmodule top(output y);\n`ifndef USE_NEW\n"
        body += "".join(f"drive old_{i}(.q(y));\n" for i in range(65))
        body += "`else\ndrive last(.q(y));\n`endif\nendmodule"
        self.build(body, "+define+USE_NEW")
        limited = self.ask("y", limit=4)
        self.assertFalse(limited["steps"])
        self.assertTrue(limited["truncated"])

    def test_one_late_driver_is_not_lost(self):
        self.build(fanout(2051, extra="drive last(.q(clk));"))
        rows, slow = self.trace(limit=1)
        self.assertTrue(slow)
        self.assertEqual([r["name"] for r in rows], ["last"])

    def test_wide_binding_probe_never_rescans_the_whole_scope(self):
        self.build(fanout(131))
        seen = []
        self.r.db.set_trace_callback(seen.append)
        self.ask("clk")
        self.r.db.set_trace_callback(None)
        probes = [q for q in seen if "length(f.detail)=500" in q]
        self.assertTrue(probes)
        for statement in probes:
            plan = self.r.db.execute("EXPLAIN QUERY PLAN " + statement).fetchall()
            self.assertTrue(any("ix_wide_actual" in r[-1] for r in plan))

    def test_unknown_inout_and_conflicting_directions(self):
        for body in (fanout(131, decl=False), fanout(131, mode="inout"),
                     fanout(131) + "\nmodule sink(output d); endmodule"):
            self.build(body)
            rows, slow = self.trace()
            self.assertTrue(slow)
            self.assertTrue(rows)

    def test_optional_summary_and_child_edits(self):
        self.build(fanout(131))
        db = self.r.root / "test.db"
        with sqlite3.connect(str(db)) as writer:
            self.addCleanup(writer.close)
            self.assertEqual(writer.execute("SELECT sum(hits) FROM wire_groups").fetchone()[0], 131)
            writer.execute("UPDATE fact SET target='output' WHERE scope='sink' AND kind='port'")
            writer.commit()
            self.assertTrue(self.trace()[0])
            writer.execute("UPDATE fact SET target='input' WHERE scope='sink' AND kind='port'")
            writer.execute("DELETE FROM wire_groups")
            writer.commit()
            self.assertEqual(self.trace(), ([], True))
            writer.execute("DROP TABLE wire_groups")
            writer.commit()
            old = fixture.Reader(db)
            self.addCleanup(old.db.close)
            self.r = old
            self.assertEqual(self.trace(), ([], True))

    def test_removing_and_reusing_file_ids_invalidates_groups(self):
        self.build(fanout(131))
        with sqlite3.connect(str(self.r.root / "test.db")) as writer:
            self.addCleanup(writer.close)
            self.assertTrue(writer.execute("SELECT 1 FROM wire_groups").fetchone())
            writer.execute("DELETE FROM src")
            self.assertFalse(writer.execute("SELECT 1 FROM wire_groups").fetchone())
