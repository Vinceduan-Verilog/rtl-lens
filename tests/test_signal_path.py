"""Named-port paths are occurrence-aware and stop before sequential arcs."""

from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from navigate import Reader
from protocol import MAX_BYTES, encode, invoke

TOOL = Path(__file__).resolve().parents[1]
LEAF = "module leaf(input d, output q); assign q = d; endmodule\n"


class SignalPath(unittest.TestCase):
    def build(self, src, files=None, *options):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        for name, text in {**(files or {}), "top.sv": src}.items():
            (root / name).write_text(text, encoding="utf-8")
        db = root / "lens.db"
        subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                str(TOOL / "lens.py"),
                "index",
                "--root",
                str(root),
                "--db",
                str(db),
                *options,
            ],
            check=True,
            stdout=subprocess.PIPE,
        )
        self.r = Reader(db)
        self.addCleanup(self.r.db.close)

    def ask(self, start, goal, module="top", depth=8, **kwargs):
        out = invoke(
            self.r,
            "signal",
            dict(module=module, signal=start, to_signal=goal, depth=depth, **kwargs),
        )
        self.assertLessEqual(len(encode(out).encode("utf-8")), MAX_BYTES)
        self.assertEqual(out["view"], "signal_path")
        if out["status"] == "found":
            path = out["steps"]
            self.assertTrue(path)
            self.assertEqual([s["hop"] for s in path], list(range(1, len(path) + 1)))
            self.assertEqual(
                [s["at"] for s in path] + [out["goal"]], [out["start"]] + [s["to"] for s in path]
            )
            self.assertTrue(all(s["file"] and s["line"] and s["basis"]["relation"] for s in path))
        else:
            self.assertEqual(out["steps"], [])
        return out

    def test_real_example_two_stage_backpressure_both_directions(self):
        rtl = TOOL / "example" / "rtl"
        self.build(
            (rtl / "stream_top.sv").read_text("utf-8"),
            {"stage.sv": (rtl / "byte_stage.sv").read_text("utf-8")},
        )
        path = self.ask("in_ready", "out_ready", "stream_top", depth=6)
        self.assertEqual(path["status"], "found")
        self.assertEqual(path["wave_root"], "stream_top")
        self.assertEqual((path["start_path"], path["end_path"]), ("in_ready", "out_ready"))
        self.assertEqual(
            [s.get("instance") for s in path["steps"]],
            ["u_first", None, "u_first", "u_second", None, "u_second"],
        )
        reverse = self.ask("out_ready", "in_ready", "stream_top", readers=True)
        self.assertEqual(
            [s["to"] for s in reverse["steps"]], [s["at"] for s in reversed(path["steps"])]
        )
        self.assertEqual(
            self.ask("in_ready", "out_ready", "stream_top", depth=5)["status"], "interrupted"
        )
        self.assertEqual(self.ask("out_ready", "in_ready", "stream_top")["status"], "no_path")

    def test_multiple_occurrences_never_alias_and_same_instance_feedback_is_valid(self):
        self.build(
            LEAF
            + """
module top;
  leaf a(.d(x), .q(y));
  leaf b(.d(y), .q(z));
endmodule
"""
        )
        # a.q -> b.d exists but it is not a path from a.q to a.d.
        self.assertEqual(self.ask("q", "d", "leaf", readers=True)["status"], "no_path")
        self.assertEqual(self.ask("y", "z")["status"], "no_path")
        self.assertEqual(self.ask("y", "x")["status"], "found")
        self.assertEqual(self.ask("z", "x")["status"], "found")
        self.assertEqual(self.ask("d", "y", "leaf", to_module="top")["start_path"], "b.d")
        self.assertEqual(self.ask("z", "d", to_module="leaf")["end_path"], "b.d")
        self.build(LEAF + "module top; leaf self(.d(loop), .q(loop)); endmodule")
        p = self.ask("q", "d", "leaf", readers=True)
        self.assertEqual((p["start_path"], p["end_path"]), ("self.q", "self.d"))
        self.assertEqual(self.ask("q", "missing", "leaf")["status"], "no_path")

    def test_short_path_and_guard_direction(self):
        self.build("""module top(input en, x, output logic y);
        always_comb begin
          y = 0;
          if (en) y = x;
        end
        assign t = y;
        assign q = t | y;
        endmodule""")
        self.assertEqual(len(self.ask("q", "y")["steps"]), 1)
        for start, goal, readers in (("q", "en", False), ("en", "q", True)):
            p = self.ask(start, goal, readers=readers)
            self.assertEqual(len(p["steps"]), 2)
            self.assertCountEqual([s["basis"]["relation"] for s in p["steps"]], ["rhs", "guard"])
        self.assertNotIn("view", self.r.signal("top", "q"))

    def test_never_cross_storage_or_constants(self):
        self.build("""module top(input clk, d);
        localparam CONST = 1;
        always_ff @(posedge clk) ff <= d;
        always @(negedge clk) legacy <= d;
        always_latch if (clk) hold = d;
        initial init = d;
        assign tied = 1'b0;
        assign conf = CONST;
        endmodule""")
        for q in ("ff", "legacy", "hold", "init"):
            self.assertEqual(self.ask(q, "d")["status"], "interrupted")
            self.assertEqual(self.ask("d", q, readers=True)["status"], "interrupted")
        self.assertEqual(self.ask("tied", "b0")["status"], "no_path")
        self.assertEqual(self.ask("conf", "CONST")["status"], "no_path")

    def test_unknown_contexts_and_directions(self):
        self.build(
            LEAF
            + """
module dup(output q); assign q = d; endmodule
module dup(output q); assign q = d; endmodule
module top;
  bad u0(.q(a));
  dup u1(.q(b));
  leaf u2[3:0](.d(x),.q(c));
  if (USE) begin : g leaf u3(.d(x),.q(d)); end
  leaf u4(x,e);
  leaf u5(.d(x[3]),.q(f));
  leaf u6(.d(x),.q(g));
  leaf u6(.d(y),.q(h));
  leaf u7(.unknown(i));
endmodule"""
        )
        for seed in "abcdefghi":
            with self.subTest(seed=seed):
                self.assertEqual(self.ask(seed, "x")["status"], "unknown")
        self.assertIn("ambiguous_module", self.ask("b", "d", to_module="dup")["stops"])
        self.assertIn("unknown_direction", self.ask("i", "x")["stops"])

    def test_missing_detail_and_definition_freshness(self):
        top = "module top; leaf u(.q(y),.d(x)); endmodule"
        self.build(top, {"leaf.sv": LEAF}, "--mode", "map", "--detail", "top.sv")
        out = self.ask("y", "x")
        self.assertEqual((out["status"], out["needs_full"]), ("unknown", ["leaf"]))
        self.build(top, {"leaf.sv": LEAF})
        (self.r.root / "leaf.sv").write_text("module leaf; endmodule", encoding="utf-8")
        direct = self.ask("y", "q", to_module="leaf", depth=1)
        self.assertEqual(direct["freshness"]["status"], "stale")
        self.assertEqual(direct["stale_files"], ["leaf.sv"])

    def test_limits_invalid_and_interrupted(self):
        self.build("module top; assign out = a | b | c; endmodule")
        short = self.ask("out", "c", limit=2)
        self.assertEqual(
            (short["status"], short["stops"], short["examined"]), ("interrupted", ["limit"], 2)
        )
        self.assertEqual(self.ask("out", "c", limit=3)["status"], "found")
        with patch.object(self.r, "_drivers", side_effect=sqlite3.OperationalError("interrupted")):
            self.assertIn("query_timeout", self.ask("out", "a")["stops"])
        for kwargs in (
            {"to_module": "x"},
            {"to_signal": "out"},
            {"to_signal": "a.b"},
            {"to_signal": "a[0]"},
        ):
            with self.assertRaises(ValueError):
                invoke(self.r, "signal", dict(module="top", signal="out", **kwargs))

    def test_overwide_evidence_never_returns_half_a_path(self):
        unit = "unit_" + "x" * 234
        nets = ["wire_" + "n" * 234 + str(i) for i in range(11)]
        src = "\n".join(f"assign {a} = {b};" for a, b in zip(nets, nets[1:]))
        self.build(f"module {unit};\n{src}\nendmodule")
        result = self.ask(nets[0], nets[-1], module=unit, depth=10)
        self.assertEqual(result["status"], "interrupted")
        self.assertEqual(result["stops"], ["output_limit"])
