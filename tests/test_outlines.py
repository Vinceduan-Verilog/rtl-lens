"""Design summaries must stay compact and explicit about their evidence."""

from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from navigate import Reader
from protocol import invoke

TOOL = Path(__file__).resolve().parents[1]
DESIGN = """\
module leaf (input logic d, output logic q);
  assign q = d;
endmodule

module top #(parameter N = 2) (
  input logic clk, rst_n, s_tvalid_i, bad_valid, bad_ready,
  output logic s_tready_o
);
  leaf u0 (.d(q), .q(tmp));
  leaf u1 (.d(tmp), .q(z));
  not_in_list black_box ();
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) q <= 0;
    else q <= s_tvalid_i;
  end
  assign s_tready_o = z;
  assert property (@(posedge clk) z |-> q);
endmodule
module recursive;
  recursive nested();
endmodule
module dup; endmodule
module dup; endmodule
"""


class DesignViews(unittest.TestCase):
    def build(self, mode="full", design=DESIGN):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        (root / "dut.sv").write_text(design, encoding="utf-8")
        (root / "types.sv").write_text(
            "package pkg;\nclass top;\nfunction void f();\n"
            "check_q: assert(q);\nendfunction\nendclass\nendpackage\n",
            encoding="utf-8",
        )
        (root / "gen.rb").write_text("def build(x)\nend\n", encoding="utf-8")
        db = root / "test.db"
        subprocess.run(
            [
                sys.executable,
                "-B",
                "-I",
                str(TOOL / "lens.py"),
                "index",
                "--root",
                str(root),
                "--db",
                str(db),
                "--mode",
                mode,
            ],
            check=True,
            stdout=subprocess.PIPE,
        )
        reader = Reader(db)
        self.addCleanup(reader.db.close)
        return lambda **args: invoke(reader, "overview", args)

    def test_card_and_heuristics(self):
        ask = self.build()
        card = ask(module="top", limit=2)
        self.assertEqual(card["status"], "ok")
        self.assertEqual(card["definitions"][0]["line"], 5)
        self.assertEqual(card["definitions"][0]["end"], 18)
        self.assertEqual(
            card["counts"], dict(ports=6, instances=3, assertions=1, parameters=1, always_blocks=1)
        )
        self.assertEqual(card["parameters"][0]["name"], "N")
        self.assertEqual(card["not_indexed"], [])
        self.assertEqual(card["freshness"]["status"], "verified")
        self.assertEqual(card["next_offset"], 2)
        rest = ask(module="top", offset=card["next_offset"])
        self.assertIsNone(rest["next_offset"])
        names = [p["name"] for p in card["items"] + rest["items"]]
        self.assertEqual(len(set(names)), 6)
        self.assertEqual(names, sorted(names))
        self.assertEqual(len(card["interfaces"]["items"]), 1)
        pair = card["interfaces"]["items"][0]
        self.assertEqual((pair["valid"], pair["ready"]), ("s_tvalid_i", "s_tready_o"))
        self.assertEqual(len(card["domains"]["items"]), 1)
        event = card["domains"]["items"][0]
        self.assertEqual(event["event"], "posedge clk or negedge rst_n")
        self.assertEqual(event["example_driver"], "q")

    def test_tier_gaps_are_distinct_from_zero(self):
        units = self.build("units")
        card = units(module="top")
        self.assertEqual(card["tier"], "units")
        self.assertTrue(all(value is None for value in card["counts"].values()))
        self.assertNotIn("interfaces", card)
        self.assertIn("[units only]", units(top="top")["markdown"])
        mapped = self.build("map")(module="leaf")
        self.assertEqual(
            mapped["counts"],
            dict(ports=2, instances=0, assertions=None, parameters=0, always_blocks=None),
        )
        self.assertNotIn("domains", mapped)

    def test_exact_file_and_order(self):
        ask = self.build()
        first = ask(file="dut.sv", limit=2)
        self.assertEqual([x["name"] for x in first["items"]], ["leaf", "top"])
        self.assertEqual(first["next_offset"], 2)
        self.assertEqual(ask(file="dut.sv", offset=2)["items"][0]["name"], "recursive")
        self.assertEqual(
            [x["kind"] for x in ask(file="types.sv")["items"]], ["package", "class", "method"]
        )
        self.assertEqual(ask(file="gen.rb")["items"][0]["name"], "build")
        for bad in ("dut", "../dut.sv", "*.sv"):
            with self.assertRaises(ValueError):
                ask(file=bad)

    def test_missing_ambiguous_and_invalid(self):
        ask = self.build()
        self.assertEqual(ask(module="missing")["status"], "not_found")
        self.assertEqual(ask(module="dup")["status"], "ambiguous")
        self.assertNotIn("counts", ask(module="dup"))
        self.assertIn("[ambiguous]", ask(top="dup")["markdown"])
        for args in (
            dict(module=""),
            dict(file=" "),
            dict(limit=3),
            dict(module="top", file="dut.sv"),
            dict(top="top", offset=1),
            dict(file="dut.sv", depth=2),
            dict(module="top", format="markdown"),
            dict(top="top", depth=11),
            dict(module="top", limit=41),
            dict(file="dut.sv", offset=-1),
        ):
            with self.subTest(args=args), self.assertRaises(ValueError):
                ask(**args)

    def test_markdown_tree(self):
        ask = self.build()
        tree = ask(top="top", format="markdown")
        self.assertEqual(tree["edge_count"], 2)
        self.assertFalse(tree["truncated"])
        self.assertIn("leaf x2", tree["markdown"])
        self.assertIn("not_in_list x1", tree["markdown"])
        self.assertIn("[unresolved]", tree["markdown"])
        self.assertIn("dut.sv:5", tree["markdown"])
        self.assertIn("[already shown]", ask(top="recursive", depth=10)["markdown"])
        self.assertIn("[depth limit]", ask(top="top", depth=1)["markdown"])
        self.assertTrue(ask(top="top", limit=1)["truncated"])
        self.assertEqual(ask(top="bad\n```\nname")["markdown"].count("```"), 2)

    def test_large_design_is_bounded(self):
        ports = ", ".join("d%03d" % n for n in range(333))
        assignments = "".join("assign q%d = 0;\n" % n for n in range(333))
        instances = "".join(
            "abc%s%d inst%s%d();\n" % ("x" * 200, n, "y" * 200, n) for n in range(40)
        )
        ask = self.build(
            design=f"module broad(input {ports});\n{assignments}{instances}endmodule\n"
        )
        card = ask(module="broad", offset=320, limit=20)
        self.assertEqual(card["counts"]["ports"], 333)
        self.assertEqual(card["counts"]["instances"], 40)
        self.assertEqual(len(card["items"]), 13)
        self.assertIsNone(card["next_offset"])
        for field in ("domains", "interfaces"):
            self.assertEqual(card[field]["sampled"], 256)
            self.assertTrue(card[field]["possibly_more"])
        tree = ask(top="broad", limit=40)
        self.assertTrue(tree["truncated"])
        self.assertLessEqual(len(tree["markdown"].encode("utf-8")), 10240)
        self.assertTrue(tree["markdown"].endswith("```\n"))
