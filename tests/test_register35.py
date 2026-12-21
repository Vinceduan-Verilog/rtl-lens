"""Static register-address review, ambiguity and indexed-source boundaries."""
import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import register_review
import protocol
from navigate import Reader
from register_review import review


RTL = """`timescale 1ns/1ps
module config_regs #(
    parameter int PAD = 32,
    localparam logic [15:0] BASE = 16'h8000
)();
    localparam logic [31:0] STATUS = 32'h8004,
        TEMPERATURE = BASE + 8,
        ALERT = (TEMPERATURE + 32'd4), /* comment */
        STATUS_COPY = STATUS;
    parameter OFFSET = 8'd12;
    localparam CONDITIONAL = BASE + OFFSET;
    function logic f();
        localparam HIDDEN = 16'h0012;
        return 1;
    endfunction
    // localparam DOC = 16'h20;
    localparam string DOC = "localparam FAKE = 16'h40;";
endmodule
"""


class RegisterReview(unittest.TestCase):
    def test_mixed_mapping_prose_and_locations(self):
        text = ("初步检查。\n按 case 顺序推断：`0x8004=STATUS`、`0x8008=ALERT`、"
                "**0x800c** 对应寄存器 `TEMPERATURE`（尚未直接查源码）。")
        report = review(text, source=RTL)
        self.assertEqual(report["status"], "contradicted")
        self.assertEqual((report["checked"], report["matched"], report["unchecked"]), (3, 1, 0))
        a, b = report["issues"]
        self.assertEqual((a["name"], a["actual"], a["source_line"]), ("ALERT", "0x800c", 8))
        self.assertEqual((a["line"], a["constants_at_claimed"]), (2, ["TEMPERATURE"]))
        self.assertEqual((b["actual"], b["line"], b["source_line"]), ("0x8008", 2, 7))
        corrected = text.replace("0x8008", "0x800c").replace("**0x800c**", "**0x8008**")
        self.assertEqual(review(corrected, source=RTL)["matched"], 3)

    def test_name_address_forms(self):
        for claim in ("STATUS @ 0x8004", "STATUS 地址是 0X8004", "STATUS（16'h80_04）",
                      "`STATUS` 的地址为 `0x8_004`", "0x8004 is STATUS", "0x8004（STATUS）",
                      "0x8004 -> STATUS", "0x8004 是 STATUS", "寄存器映射 STATUS=0x8004",
                      "STATUS offset: 0x8004", "0x8004=STATUS_COPY", "STATUS 位于 0x8004",
                      "STATUS（地址：0x8004）"):
            with self.subTest(claim=claim):
                self.assertEqual(review(claim, source=RTL)["status"], "matched")

    def test_markdown_table_only_address_column(self):
        text = ("| 寄存器 | 地址 | 读值 |\n|---|---|---|\n"
                "| `ALERT` | 0x8004 | 0x800c |\n| STATUS | 0x8004 | 0x9000 |")
        result = review(text, source=RTL)
        self.assertEqual(result["checked"], 2)
        issue, = result["issues"]
        self.assertEqual((issue["line"], issue["actual"]), (3, "0x800c"))
        self.assertEqual(issue["constants_at_claimed"], ["STATUS", "STATUS_COPY"])
        for repl in ("预期地址", "读值", "地址 | 地址"):
            self.assertFalse(review(text.replace("地址", repl), source=RTL))

    def test_untrusted_draft_does_not_select_files_or_establish_evidence(self):
        with patch.object(register_review.assertion_context, "_resolve", side_effect=AssertionError):
            self.assertFalse(review("module x 0x8004=ALERT"))
            self.assertFalse(review("APB 0x8004=0x80 STATUS=0x80", project=object(), module="x"))
        with self.assertRaises(ValueError):
            review("0x8004=ALERT", module="../x")
        for text in ("STATUS=0x1", "0x8004=0", "0x8004→0x8", "APB 读回 0x8004=0x1",
                     "不是 0x8004=ALERT", "举例： 0x8004=ALERT", "如果 0x8004=ALERT",
                     "0x8004=ALERT ?", "0x8004 is not ALERT", "0x8004=ALERT is wrong",
                     "0x8004=ALERT[1]", "0x8004=ALERT + 8", "0x8004 = (ALERT + 4)",
                     "0x8004=ALERT || EVENT", "0x8004是ALERT的复位值", "0x8004=ALERT 是错误的",
                     "0x8004 是寄存器 ALERT 的值", "0x8004 = ALERT 内容", "0x8004 is ALERT value",
                     "0x0 + 0x8004=ALERT", "0x8004=ALERT.foo", "m.ALERT @ 0x8004",
                     "~~~sv\n0x8004=ALERT\n~~~", "> 0x8004=ALERT", "```\n0x8004=ALERT",
                     "\t0x8004=ALERT", "0x8__004=ALERT", "0x8004X=ALERT", "0x8004=ALERT$"):
            with self.subTest(text=text):
                self.assertFalse(review(text, source=RTL).get("issues"))

    def test_overrides_and_nested_scopes_abstain(self):
        for name in ("PAD", "OFFSET", "CONDITIONAL", "HIDDEN", "FAKE", "DOC", "status"):
            with self.subTest(name=name):
                result = review("0x7777=" + name, source=RTL)
                self.assertEqual(result["status"], "inconclusive")
                self.assertFalse(result["checked"])
                self.assertEqual(result["unchecked"], 1)
                if name in ("PAD", "OFFSET", "CONDITIONAL"):
                    self.assertIn("default", result["unresolved"][0])

    def test_unknown_values_and_widths(self):
        for expression in ("8'h1ff", "1/0", "4'd8+4'd8", "5-8", "-1", "8'shff", "12'hxf0",
                           "32'h100 +", "8'b120", "u.ADDR", "16'(16'h40)", "WIDTH + 1",
                           "(8'h12", "0" * 8000, "16'h0080 * 4", "{8'h00,8'h10}"):
            with self.subTest(expr=expression[:40]):
                source = f"module t; localparam ENTRY={expression}; endmodule"
                self.assertEqual(review("0x4=ENTRY", source=source)["status"], "inconclusive")
        for decl in ("logic [3:0] ENTRY=16'h22", "logic signed [7:0] ENTRY=8'hff",
                     "logic [W-1:0] FIRST=16'hff, ENTRY=4", "signed ENTRY=8'hff",
                     "logic [W-1:0] ENTRY=200", "type_t ENTRY=16'h20", "logic [7:0] ENTRY[0:1]=3"):
            result = review("0x0=ENTRY", source=f"module t; localparam {decl}; endmodule")
            self.assertFalse(result["checked"])

    def test_module_selection_and_directives(self):
        other = "module other; localparam ALERT=16'h9000; endmodule"
        text = "0x9000=ALERT"
        self.assertEqual(review(text, source=RTL + other)["status"], "inconclusive")
        self.assertEqual(review(text, module="other", source=RTL + other)["status"], "matched")
        for source in (RTL + RTL, RTL[:-10], "`ifdef FEATURE\n" + RTL + "`endif",
                       RTL.replace("STATUS =", "STATUS = 4, STATUS ="), RTL + " " * (256*1024)):
            with self.subTest(length=len(source)):
                out = review(text, source=source, module="config_regs")
                self.assertEqual(out["status"], "inconclusive")
                self.assertIn("reason", out)

    def test_affixes_are_only_candidates_even_if_unique(self):
        source = "module t; localparam REG_EVENT=16'h0200, X_ADDR=8'h80; endmodule"
        out = review("0x40=EVENT", source=source)
        self.assertEqual((out["checked"], out["issues"]), (0, []))
        self.assertEqual(out["unresolved"][0]["candidates"], [
            {"constant": "0x200", "source_name": "REG_EVENT", "source_line": 1},
        ])
        self.assertEqual(review("X_ADDR=0x80", source=source)["status"], "matched")
        ambiguous = source.replace("X_ADDR", "EVENT_ADDR")
        result = review("0x200=EVENT", source=ambiguous)
        self.assertEqual(result["status"], "inconclusive")
        self.assertEqual(len(result["unresolved"][0]["candidates"]), 2)
        self.assertFalse(review("0x200=EVENT", mapping={"REG_EVENT": 0x200})["checked"])

    def test_macro_and_parameterized_offsets_do_not_establish_an_address(self):
        text = "0x407=CTRL"
        source = """module automatic csr #(parameter logic [11:0] BANK = 12'h400)();
            localparam BASE = BANK + 8'h4;
            localparam CTRL = BASE + 1;
            endmodule"""
        for extra in ("", "\n`ifdef FEATURE\nlocalparam CTRL = 32'h0;\n`endif\n"):
            code = source.replace("endmodule", extra + "endmodule")
            for name in ("", "csr"):
                out = review(text, source=code, module=name)
                self.assertEqual((out["checked"], out["unchecked"]), (0, 1))
                self.assertFalse(out["issues"])
        inline = source.replace("BASE + 1", "`OFFSET(CTRL)")
        self.assertIn("preprocessed", review(text, source=inline)["reason"])
        fixed = source.replace("parameter", "localparam")
        self.assertEqual(review(text, source=fixed)["issues"][0]["actual"], "0x405")
        self.assertFalse(review(text, source=fixed + "\nmodule csr1; endmodule")["checked"])
        self.assertFalse(review(text, source=fixed, module="cs")["checked"])

    def test_large_draft_and_source_caps(self):
        maximum = "E" * 64
        mapped = {maximum: (1 << 256) - 1, "ALIAS": 0}
        draft = ("0x0=" + maximum + "\n") * 350
        report = review(draft, mapping=mapped)
        self.assertEqual(350, report["omitted_issues"] + len(report["issues"]))
        self.assertLessEqual(len(json.dumps(report)), 3072)
        self.assertEqual(review("STATUS地址" + " " * 31000 + "0x8004", source=RTL)["matched"], 1)
        too_many = ",".join(f"R{i}=1" for i in range(4100))
        source = "module huge; localparam " + too_many + "; endmodule"
        self.assertIn("too many", review("0x1=R0", source=source)["reason"])

    def test_explicit_mapping_and_limits(self):
        text = "0x2000=FLAG"
        result = review(text, mapping={"FLAG": "0x0", "MISS": 8192})
        self.assertEqual(result["issues"][0]["constants_at_claimed"], ["MISS"])
        for wrong in ({}, {"A": -1}, {"FLAG": True}, {"BAD?": 1}, {"BIG": 1 << 256}):
            with self.assertRaises(ValueError):
                review(text, mapping=wrong)
        with self.assertRaises(ValueError):
            review(text, source=RTL, mapping={"FLAG": 0})
        report = review((text + "\n") * 250, mapping={"FLAG": 0})
        self.assertEqual(report["omitted_issues"] + len(report["issues"]), 250)
        self.assertLessEqual(len(json.dumps(report)), 3072)
        with self.assertRaises(ValueError):
            review("x" * 32769, source=RTL)

    def test_indexed_unique_stale_and_oversized(self):
        with TemporaryDirectory() as d:
            folder = Path(d)
            src = folder / "cfg.sv"
            db = folder / "out.sqlite"
            src.write_text(RTL, encoding="utf8")
            other = folder / "huge.sv"
            other.write_text("module giant; localparam ALERT=0; endmodule\n" + " " * 262144)
            for k in (1, 2):
                (folder / f"duplicate{k}.sv").write_text("module dup; localparam ALERT=0; endmodule")
            subprocess.run([sys.executable, "-IB", str(Path(__file__).resolve().parents[1] / "lens.py"),
                            "index", "--root", d, "--db", str(db), "--mode", "units"],
                           capture_output=True, check=True)
            reader = Reader(db)
            try:
                def query(module="config_regs"):
                    return review("0x400=ALERT", project=reader, module=module)

                self.assertEqual(query()["file"], "cfg.sv")
                self.assertEqual(query()["issues"][0]["source_line"], 8)
                self.assertEqual(query("missing")["status"], "inconclusive")
                self.assertEqual(query("dup")["status"], "inconclusive")
                self.assertIn("256 KiB", query("giant")["reason"])
                path = folder / "trace.log"
                path.write_text("ns=1 BUS clock=c scope=r sample=pre valid=1 ready=1\n")
                protocol.attach(reader, path)
                args = dict(module="other", register_module="config_regs",
                            draft="0x8004=ALERT", previous_draft="0x8004=STATUS")
                out = protocol.invoke(reader, "transaction_chain", dict(answer_review=args))
                self.assertIn("registers", out["submission"]["conflicts"])
                self.assertEqual(out["registers"]["issues"][0]["actual"], "0x800c")
                self.assertEqual(out["revision"]["introduced"], 1)
                self.assertLessEqual(len(protocol.encode(out).encode()), protocol.MAX_BYTES)
                src.write_text("module config_regs; endmodule")
                self.assertEqual(query()["status"], "inconclusive")
            finally:
                reader.db.close()
