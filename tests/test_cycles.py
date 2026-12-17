"""Query-level checks including real full and coarse databases."""

from contextlib import closing
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import protocol
from navigate import Reader


SOURCE = """module hopper(input clk, input take, input [2:0] view);
logic [7:0] vacant, live;
logic [2:0] saved;
always_ff @(posedge clk) if (take) saved <= view;
always_comb begin
    vacant = ~live;
    if (take) vacant[view] = 1'b1;
end
always_ff @(posedge clk)
    if (take) live[saved] <= 1'b0;
endmodule
"""
HOME = Path(__file__).resolve().parents[1]


class CycleTools(unittest.TestCase):
    def build(self, code=SOURCE, mode="full", extra=""):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        self.file = folder / "test.sv"
        self.file.write_text(code, encoding="utf8")
        if extra:
            (folder / "extra.sv").write_text(extra, encoding="utf8")
        db = folder / "test.db"
        subprocess.check_output(
            [
                sys.executable,
                "-I",
                "-B",
                str(HOME / "lens.py"),
                "index",
                "--root",
                str(folder),
                "--db",
                str(db),
                "--mode",
                mode,
            ]
        )
        self.reader = Reader(db)
        self.addCleanup(self.reader.db.close)

    def ask(self, name="vacant", module="hopper", **kwargs):
        result = protocol.invoke(
            self.reader, "cycle_trace", dict(module=module, signal=name, **kwargs)
        )
        self.assertLessEqual(len(protocol.encode(result).encode()), protocol.MAX_BYTES)
        return result

    def snippet(self, **kwargs):
        return protocol.invoke(self.reader, "snippet", dict(file="test.sv", line=7, **kwargs))

    def test_lookup_and_hints(self):
        self.build()
        result = self.ask()
        self.assertEqual(result["status"], "found")
        self.assertEqual(result["freshness"]["status"], "verified")
        self.assertEqual(result["checks"][0]["line"], 7)
        self.assertEqual(result["checks"][0]["state_index"], "saved")
        self.assertEqual(self.snippet()["cycle_hint"]["comb_index"], "view")
        near = self.snippet(context=0)
        self.assertNotIn("cycle_hint", near)
        self.assertEqual(near["cycle_context"]["outside_excerpt"], [4, 6, 10])
        wide = self.snippet(context=0, also=[4, 6, 10])
        self.assertIn("cycle_hint", wide)
        self.assertEqual(self.ask("none")["status"], "no_local_driver")
        self.assertEqual(self.ask(module="none")["status"], "missing")
        with self.assertRaises(ValueError):
            self.ask("a[0]")
        self.file.write_text(SOURCE + "// changed\n", encoding="utf8")
        stale = self.ask()
        self.assertEqual(stale["status"], "stale")
        self.assertEqual(stale["steps"], [])
        self.assertEqual(stale["checks"], [])

    def test_scope_and_tier(self):
        self.build(mode="units")
        self.assertEqual(self.ask()["status"], "needs_full")
        self.assertNotIn("cycle_hint", self.snippet())
        self.build(extra=SOURCE)
        self.assertEqual(self.ask()["status"], "ambiguous")
        self.assertNotIn("cycle_hint", self.snippet())

    def test_no_cross_statement_evidence(self):
        self.build(
            SOURCE.replace(
                "always_comb begin\n    vacant = ~live;\n    ",
                "wire x; assign x=view; always_comb begin vacant=~live; ",
            )
        )
        self.assertEqual(self.ask("x")["checks"], [])
        self.assertEqual(self.ask("x")["status"], "found")
        self.assertTrue(self.ask()["checks"])

    def test_connected_peer_requires_reverse_path_and_respects_user_scope(self):
        from cycles import hint

        block = SOURCE.replace("input clk,", "input clk, output ack,")
        link = """module source(input ok, output fire); endmodule
module wrap;
wire enable, feedback;
source u_source(.ok(feedback),.fire(enable));
hopper u_hopper(.ack(feedback),.take(enable));
endmodule
"""
        leads = {"signals": [{"module": "source", "tier": "full"}]}
        self.build(block, extra=link)
        found = hint(self.reader, "debug_start", {}, leads)
        self.assertEqual(found["via_binding"]["parent"], "wrap")
        self.assertEqual(found["via_binding"]["input_net"], "feedback")
        self.assertIsNone(hint(self.reader, "debug_start", {"module": "source"}, leads))
        self.assertIsNone(hint(self.reader, "debug_start", {"file": "extra.sv"}, leads))
        self.build(block, extra=link.replace(".ok(feedback)", ".ok(other)"))
        self.assertIsNone(hint(self.reader, "debug_start", {}, leads))

    def test_large_unit_exact_lookup(self):
        code = "\n".join("wire gen_%s = view[0];" % i for i in range(1550))
        self.build(SOURCE.replace("endmodule", code + "\nendmodule"))
        result = self.ask()
        self.assertEqual(result["checks"][0]["line"], 7)
        self.assertTrue(result["coverage"]["partial"])
        self.assertEqual(self.snippet()["cycle_hint"]["line"], 7)

    def test_hint_order_uses_distinguishing_module_words(self):
        from cycles import _leads

        names = ["filter_in", "filter_tx", "filter_rx", "filterTemp", "filter_crc"]
        leads = {"signals": [{"module": m, "tier": "full"} for m in names]}
        for word, expected in [
            ("RX", "filter_rx"),
            ("filterTemp", "filterTemp"),
            ("校验CRC错误", "filter_crc"),
            ("temp alarm", "filterTemp"),
        ]:
            self.assertEqual(_leads({"symptom": word}, leads)[0], expected)
        for word in ["filter", "in filter", "preTX 0x00 64 ns", "RTX", "64 TX2"]:
            self.assertEqual(_leads({"symptom": word}, leads), names[:4])
        self.assertEqual(_leads({"module": "filter_in", "symptom": "TX"}, leads), ["filter_in"])
        self.assertEqual([s["module"] for s in leads["signals"]], names)

    def test_trace_on_stdio(self):
        from mcp_bench import Stdio

        self.build()
        cmd = [
            sys.executable,
            "-I",
            "-B",
            str(HOME / "lens.py"),
            "serve",
            "--root",
            str(self.file.parent),
            "--db",
            str(self.file.with_name("managed.db")),
            "--detail",
            self.file.name,
        ]
        with closing(Stdio(cmd, subprocess.DEVNULL)) as c:
            c.initialize()
            c.build("index_refresh", 30)
            d = c.call("cycle_trace", module="hopper", signal="saved")
            self.assertIn("E0", d["steps"][0]["timing"])
            self.assertEqual(d["steps"][0]["edge"], "posedge clk")

    def test_hint_order_uses_distinct_local_terms_without_common_words(self):
        from cycles import _leads

        leads = {
            "signals": [
                {
                    "module": "output_path_8",
                    "signal": "err_o",
                    "detail": "err_o <- parity_bad | stuck",
                    "tier": "full",
                },
                {
                    "module": "input_path_4",
                    "signal": "err_o",
                    "detail": "err_o <- overheat | stuck",
                    "tier": "full",
                },
            ]
        }
        chosen = _leads({"symptom": "output high after overheat at cycle 8"}, leads)
        self.assertEqual(chosen, ["input_path_4", "output_path_8"])
        self.assertEqual(_leads({"symptom": "stuck output"}, leads)[0], "output_path_8")
