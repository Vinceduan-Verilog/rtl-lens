"""Source-only plans against small, freshly built RTL indexes."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from navigate import Reader
from wave_plan import plan, validate_plan

HOME = Path(__file__).resolve().parents[1]
RTL = """module ctrl #(parameter W=8)(input clk, rst_n, en, ready, bypass,
    input [2:0] wr, rd, input [W-1:0] data, output logic [W-1:0] q);
    localparam ZERO = 1'b0;
    wire fire = en && ready;
    always_ff @(posedge clk or negedge rst_n)
        if (!rst_n) q <= '0;
        else if (fire) q[wr] <=
            data[rd];
        else if (bypass) q[wr] <= ZERO;
    wire mirror = q;
    wire tied = 1'b0;
endmodule
"""


class WavePlan(unittest.TestCase):
    def build(self, text=RTL, mode="full"):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.src = root / "ctrl.sv"
        self.src.write_text(text, encoding="utf8")
        db = root / "index.db"
        subprocess.check_output(
            [
                sys.executable,
                "-I",
                "-B",
                str(HOME / "lens.py"),
                "index",
                "--root",
                str(root),
                "--db",
                str(db),
                "--mode",
                mode,
            ]
        )
        self.reader = Reader(db)
        self.addCleanup(self.reader.db.close)

    def ask(self, signal="q", module="ctrl", **kw):
        result = plan(self.reader, module, signal, "tb.dut.g[1].u", **kw)
        self.assertLessEqual(len(json.dumps(result)), 10000)
        self.assertEqual(result["basis"], "inferred")
        self.assertIs(result["observed"], False)
        self.assertLessEqual(len(result["signals"]), kw.get("limit", 12))
        return result

    def test_branch_and_multiline_indices(self):
        self.build()
        d = self.ask(line=8)
        self.assertEqual(d["status"], "found")
        self.assertEqual(d["freshness"]["status"], "verified")
        self.assertEqual(d["file"], "ctrl.sv")
        self.assertEqual(d["definition_line"], 1)
        self.assertEqual(
            d["signals"], ["q", "clk", "rst_n", "fire", "wr", "rd", "data", "en", "ready"]
        )
        self.assertEqual(d["roles"]["wr"], ["write_index"])
        self.assertEqual(d["roles"]["rd"], ["index"])
        self.assertIn("gate", d["roles"]["fire"])
        self.assertIn("reset", d["roles"]["rst_n"])
        self.assertEqual([s["line"] for s in d["evidence"]], [7, 4])
        write = d["evidence"][0]
        self.assertEqual(write["end"], 8)
        self.assertEqual(write["op"], "<=")
        self.assertIn("q[wr]", write["source"])
        self.assertIn("data[rd]", write["source"])
        self.assertIn(["if", "fire"], write["controls"])
        self.assertEqual(write["edge"], "posedge clk")
        self.assertNotIn("data", self.ask(line=9)["signals"])
        self.assertEqual(self.ask(line=6)["signals"], ["q", "clk", "rst_n"])
        miss = self.ask(line=5)
        self.assertEqual(miss["status"], "line_not_found")
        self.assertEqual(miss["signals"], [])
        self.assertEqual(miss["driver_lines"], [6, 7, 9])

    def test_competing_writes_aliases_and_constants(self):
        self.build()
        d = self.ask()
        self.assertEqual([r["line"] for r in d["evidence"][:3]], [6, 7, 9])
        self.assertIn("bypass", d["signals"])
        self.assertNotIn("ZERO", d["signals"])
        self.assertIn("clk", self.ask("mirror")["signals"])
        self.assertEqual(self.ask("tied")["signals"], ["tied"])
        self.assertTrue(self.ask("tied")["evidence"][0]["literal_rhs"])
        for name in ("W", "ZERO"):
            constant = self.ask(name)
            self.assertEqual(constant["status"], "constant")
            self.assertFalse(constant["signals"])
        self.assertEqual(self.ask("en")["status"], "no_local_driver")
        self.assertFalse(self.ask("missing")["signals"])
        one = self.ask(limit=1)
        self.assertEqual(one["signals"], ["q"])
        self.assertIn("signal_limit", one["stops"])
        self.assertTrue(one["coverage"]["partial"])
        selected = self.ask("q[2]", limit=3)
        self.assertEqual(selected["signals"], ["q[2]", "clk", "rst_n"])
        self.assertEqual(selected["roles"]["q[2]"], ["target"])
        self.assertIn("signal=q", selected["next"])
        self.assertIn("base_name_only", selected["stops"])
        self.assertEqual(self.ask("q[7:0]")["signals"][0], "q[7:0]")

    def test_never_rebase_a_child_formal_or_hierarchical_term(self):
        self.build("""module leaf(input k, output y);
    wire child_data = k;
    assign y = child_data;
endmodule
module ctrl(input x, output q, alias_out);
    leaf u(.k(x), .y(q));
    assign alias_out = u.child_data | x;
endmodule
""")
        d = self.ask()
        self.assertEqual(d["status"], "no_local_driver")
        self.assertEqual(d["signals"], [])
        self.assertEqual(d["evidence"][-1]["kind"], "bind")
        self.assertEqual(d["evidence"][-1]["line"], 6)
        alias = self.ask("alias_out")
        self.assertEqual(alias["signals"], ["alias_out", "x"])
        self.assertIn("qualified_reference", alias["stops"])

    def test_cases_local_symbols_and_loop_iterator(self):
        self.build("""module ctrl(input clk, input [2:0] data, sel, output logic [2:0] q);
    typedef enum logic [1:0] {IDLE, BUSY} state_t;
    always_ff @(posedge clk)
        for (int i = 0; i < 3; i++)
            case (sel)
                IDLE: q[i] <= '0;
                BUSY: q[i] <= data[i];
                default: q[i] <= 1'bx;
            endcase
endmodule
""")
        result = self.ask()
        self.assertEqual(result["signals"], ["q", "clk", "sel", "data"])

    def test_dynamic_case_labels_and_unresolved_assignments(self):
        self.build("""module ctrl(input ok, err, data, output logic q);
    always_comb
        case (1'b1)
            ok: q = data;
            err: q = '0;
        endcase
    always_comb if (ok) status = data; else status = data;
endmodule
""")
        result = self.ask()
        self.assertEqual(result["signals"], ["q", "ok", "err", "data"])
        self.assertEqual(result["roles"]["ok"], ["gate"])
        ambiguous = self.ask("status")
        self.assertIn("unresolved_lhs", ambiguous["stops"])
        self.assertNotIn("op", ambiguous["evidence"][0])

    def test_missing_coarse_duplicate_and_stale(self):
        self.build(mode="units")
        self.assertEqual(self.ask()["status"], "needs_full")
        self.assertEqual(self.ask(module="other")["status"], "missing")
        self.build(RTL + RTL)
        duplicate = self.ask()
        self.assertEqual(duplicate["status"], "ambiguous")
        self.assertFalse(duplicate["signals"])
        self.build()
        self.src.write_text(RTL + "// changed\n", encoding="utf8")
        stale = self.ask()
        self.assertEqual(stale["status"], "stale")
        self.assertFalse(stale["evidence"])
        self.assertFalse(stale["signals"])

    def test_change_after_last_read_invalidates_candidates(self):
        self.build()
        read = self.reader.snippet

        def mutate(*args, **kw):
            read(*args, **kw)
            self.src.write_text(RTL + "// edited\n", encoding="utf8")

        with patch.object(self.reader, "snippet", mutate):
            result = self.ask()
        self.assertEqual(result["status"], "stale")
        self.assertFalse(result["signals"])
        self.assertFalse(result["evidence"])

    def test_exact_lookups_and_sample_limits(self):
        unrelated = "\n".join("wire other_%d = en;" % n for n in range(2000))
        writes = "\n".join("assign z[%d] = data[%d];" % (n, n) for n in range(320))
        self.build(RTL.replace("endmodule", unrelated + "\n" + writes + "\nendmodule"))
        calls = []
        self.reader.db.set_trace_callback(calls.append)
        d = self.ask(line=7)
        self.assertLess(len(calls), 32)
        self.assertEqual(d["coverage"]["source_pages"], 1)
        self.assertEqual(self.ask("z", line=2112)["status"], "found")
        self.assertIn("driver_limit", self.ask("z")["stops"])
        late = self.ask("z", line=2312)
        self.assertEqual(late["status"], "line_not_found")
        self.assertIn("driver_limit", late["stops"])

    def test_oversize_evidence(self):
        writes = "\n".join("if (sel%d) q <= data%d; // %s" % (i, i, "注" * 310) for i in range(8))
        self.build("module ctrl; always_ff @(posedge clk) begin\n" + writes + "\nend endmodule")
        result = self.ask()
        self.assertEqual(result["status"], "found")
        self.assertIn("output_limit", result["stops"])
        self.assertEqual(result["evidence"][0]["line"], 2)

    def test_names_must_fit_the_wave_reader(self):
        self.build("module ctrl; wire q = d + " + "x" * 129 + "; endmodule")
        plan = self.ask()
        self.assertEqual(plan["signals"], ["q", "d"])
        self.assertIn("unsupported_name", plan["stops"])

    def test_validate(self):
        valid = dict(module="abc", signal="out[0]", scope="tb.dut.g[1].u", line=1, limit=16)
        validate_plan(**valid)
        for key, values in {
            "scope": ["", ".dut", "tb.", "a..b", "a[-1]", "a[ i ]", "tb.*", "x" * 385],
            "signal": ["a.b", "q[x]", "q[1:x]", "q[*]", "a b", "1", 1, "x" * 129],
            "module": ["a.b", "a[1]", "", None],
            "line": [0, -1, True, "1", 2**53],
            "limit": [0, 17, True, 1.0],
        }.items():
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    validate_plan(**dict(valid, **{key: value}))
