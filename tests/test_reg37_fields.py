"""A decoded field, not a read data literal or adjacency, links a name to a word."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import answer_audit
import evidence
import register_review as reg
import test_submission31


_RTL = """module regs(input logic [15:0] paddr, output logic [31:0] prdata);
  localparam IX = 16'h444, REM = IX+4;
  logic [31:0] index_value, remaining;
  always_comb case(paddr)
    IX: prdata = index_value;
    REM: prdata = remaining;
    default: prdata = '0;
  endcase
endmodule"""
_ROW = ("ns=40 APB clock=c scope=u sample=pre valid=1 ready=1 write=0 "
        "addr=0x444 prdata=0 pslverr=0")


def _sample(text=_ROW, **kwargs):
    return dict(line=2, time="40", text=text, **kwargs)


class Fields(unittest.TestCase):
    def test_table_and_prose(self):
        for text in [
            "APB 读 0x444 `prdata=0x0` —— **remaining 字段为 0**",
            "remaining 字段地址为 0x444", "0x444 对应字段 remaining",
            "0x444 是 remaining 字段", "L2 软件读到 remaining 字段为零",
            "| 日志行 | 地址 | 字段名 | 读值 |\n|--|--|--|--|\n| L2 | 0x444 | remaining | 0x448 |",
        ]:
            with self.subTest(text=text):
                out = reg.review(text, source=_RTL, samples=[_sample()])
                self.assertEqual(out["status"], "contradicted")
                issue, = out["issues"]
                self.assertEqual(issue["kind"], "register_field")
                self.assertEqual((issue["decoded"], issue["decode_line"]), ("index_value", 5))
                self.assertEqual((issue["actual"], issue["source_line"]), ("0x448", 6))
                self.assertEqual(issue["line"], len(text.splitlines()))
                yes = reg.review(text.replace("remaining", "index_value"), source=_RTL, samples=[_sample()])
                self.assertEqual(yes["fields"]["status"], "matched")
                self.assertEqual(yes["unchecked"], 0)

    def test_only_accepted_reads(self):
        draft = "L2 软件读到 bytes=0"
        out = reg.review(draft, samples=[_sample()])
        self.assertEqual(out["status"], "inconclusive")
        item, = out["fields"]["unresolved"]
        self.assertEqual((item["read_data"], item["address"], item["log_lines"]), ("0x0", "0x444", [2]))
        for old, new in [
            ("write=0", "write=1"), ("ready=1", "ready=0"), ("prdata=0", "data=0"),
            ("pre", "post"), ("addr=0x444", "addr=0x444 paddr=0x448"),
            ("pslverr=0", "pslverr=1"), ("valid=1", "valid=1 reset=1"),
            ("sample=pre", "sample=pre stage=post"), ("sample=pre", ""),
            ("clock=c", ""), ("scope=u", ""), ("scope=u", "scope=x"),
        ]:
            with self.subTest(new=new):
                self.assertFalse(reg.review(draft, samples=[_sample(_ROW.replace(old, new))]))
        self.assertFalse(reg.review(draft, samples=[_sample(clipped=True)]))
        self.assertFalse(reg.review(draft, samples=[_sample(), _sample()]))
        self.assertFalse(reg.review(draft, samples=[_sample(weak_time_field=True)]))
        self.assertFalse(reg.review("L2/L3 软件读到 bytes=0", samples=[_sample()]))

    def test_ambiguous_claim(self):
        text = "bytes 字段的确切 APB 地址（0x444 或 0x448）取决于寄存器映射。"
        out = reg.review(text, mapping={"bytes": 0x448})
        self.assertEqual(out["fields"]["unresolved"][0]["alternatives"], ["0x444", "0x448"])
        self.assertEqual((out["checked"], out["unchecked"], out["issues"]), (0, 1, []))
        for text in ("prdata=0x444 是 bytes 字段的值", "APB 读回 0x444，bytes 字段为零",
                     "举例：APB 读 0x444，bytes 字段为零", "不是 bytes 字段地址为 0x444",
                     "bytes 字段地址为 0x444+4", "```sv\nbytes 字段地址为 0x444\n```",
                     "APB 读取 0x444/0x448，bytes 字段为零"):
            with self.subTest(text=text):
                self.assertFalse(reg.review(text, mapping={"bytes": 0x448}).get("issues"))

    def test_unclear_decode(self):
        for rtl in [
            _RTL.replace("localparam", "parameter"),
            _RTL.replace("case(paddr)", "case(paddr[7:2])"),
            _RTL.replace("REM:", "IX:"),
            _RTL.replace("default:", "16'h440: prdata = remaining; default:"),
            _RTL.replace("remaining;", "remaining[15:0];"),
            _RTL.replace("endmodule", "case(paddr) endcase endmodule"),
            _RTL.replace("case(paddr)", "casez(paddr)"),
            _RTL.replace("IX:", "IDX_UNKNOWN:"),
        ]:
            with self.subTest(rtl=rtl):
                out = reg.review("APB 读 0x444 是 remaining 字段", source=rtl)
                self.assertEqual((out["status"], out["checked"]), ("inconclusive", 0))

    def test_conditional_overrides_and_remapped_address_do_not_conflict(self):
        for rtl in [
            _RTL.replace("always_comb case", "always_comb if (bank) case").replace(
                "endcase", "endcase else prdata=remaining;"),
            _RTL.replace("always_comb case", "always_comb begin case").replace(
                "endcase", "endcase if (test) prdata=remaining; end"),
            _RTL.replace("always_comb case(paddr)",
                         "wire [15:0] addr=paddr+4; always_comb case(addr)"),
            _RTL.replace("always_comb", "if (BANK) begin : g wire x; always_comb").replace(
                "endcase", "endcase end"),
            _RTL.replace("always_comb", "for (genvar i=0; i<0; i++) begin : g wire x; always_comb").replace(
                "endcase", "endcase end"),
            _RTL.replace("endmodule", "assign prdata = other; endmodule"),
            _RTL.replace("input logic [15:0]", "input logic [7:0]"),
            _RTL.replace("input logic [15:0]", "input logic [0:15]"),
            _RTL.replace("output logic", "input logic"),
        ]:
            with self.subTest(rtl=rtl):
                out = reg.review("APB 读 0x444 是 remaining 字段", source=rtl)
                self.assertEqual((out["status"], out["checked"]), ("inconclusive", 0))

    def test_partial_address_does_not_fall_back_to_cited_sample(self):
        for suffix in (" << 2", " & 0x44", " ^ 0x44", " | 0x40", " 还是 0x448",
                       " 或 0x448", "、0x448", " or 0x448", " 至 0x448", "% 4"):
            for prefix in ("", "L2 软件读，"):
                for body in ("remaining 字段地址为 0x444" + suffix,
                             "APB 读 0x444" + suffix + "，remaining 字段是零"):
                    with self.subTest(prefix=prefix, body=body):
                        out = reg.review(prefix + body, source=_RTL, samples=[_sample()])
                        self.assertFalse(out.get("issues"))

    def test_indexed_word_is_a_hint(self):
        rtl = """module peripheral;
           always_comb if (enabled) prdata = packet[16*paddr[3:1] +: 16];
        endmodule"""
        out = reg.review("APB 读 0x1a，bytes 字段为 0", source=rtl)
        field, = out["fields"]["unresolved"]
        self.assertEqual(field["candidate_slices"], [
            dict(signal="packet", source_line=2, word=5, lsb=80, msb=95, nearby_enable="enabled"),
        ])
        self.assertEqual(out["status"], "inconclusive")
        self.assertFalse(out["checked"])

    def test_payload_size_is_not_a_register_and_identical_values_are_not_ownership(self):
        for text in ("| L4 | 400 | PACKET addr=0x444 bytes=8 valid=1 ready=1 |",
                     "WRITE addr=0x444 bytes=8", "addr=0x444 index=1 count=3"):
            self.assertFalse(reg.review(text, source=_RTL))
        rows = [_sample(), dict(line=3, time="41", text=_ROW.replace("40 ", "41 ").replace("444", "448"))]
        result = reg.review("L2 APB 读 0x444 ，remaining 字段为 0", samples=rows)
        first, = result["fields"]["unresolved"]
        self.assertEqual(first["log_lines"], [2])
        self.assertEqual(result["checked"], 0)
        self.assertFalse(reg.review("L2 软件读到 bytes=0", samples=rows + [
            dict(line=4, time="40", text="ns=40 RESET rst_n=0"),
        ]))

    def test_caps_and_dual_draft(self):
        s = "APB 读 0x444 是 remaining 字段\n"
        many = s * 500
        out = reg.review(many, source=_RTL)
        self.assertEqual(out["fields"]["conflicts"], 500)
        self.assertEqual(out["omitted_issues"] + len(out["issues"]), 500)
        self.assertLessEqual(len(json.dumps(out)), 3072)
        with TemporaryDirectory() as d:
            log = Path(d) / "trace.log"
            log.write_text(_ROW + "\n")
            out = answer_audit.audit(s, evidence.Source(log), source=_RTL,
                                     previous=s.replace("remaining", "index_value"))
        self.assertEqual(out["revision"]["recommendation"], "hold_revision")
        self.assertEqual(out["revision"]["introduced"], 1)

    def test_mcp_and_stop_request_a_decode_without_disclosing_draft_text(self):
        draft = "L1 软件读到 INERT_SENTINEL 字段为 0。"
        result = test_submission31.Submission().ask(_ROW + "\n", draft=draft)
        item, = result["registers"]["fields"]["unresolved"]
        self.assertEqual((item["address"], item["read_data"]), ("0x444", "0x0"))
        with TemporaryDirectory() as d:
            log = Path(d) / "sample.log"
            log.write_text(_ROW + "\n")
            out = answer_audit.audit(draft, evidence.Source(log))
        self.assertEqual(out["conflicts"], 0)
        reason = answer_audit._hook(out, True, True)["reason"]
        self.assertIn("寄存器字段", reason)
        self.assertNotIn("INERT_SENTINEL", reason)
