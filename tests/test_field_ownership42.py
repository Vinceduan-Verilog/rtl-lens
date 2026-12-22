"""Check only explicit address claims. A repeated data value is a lead."""

import json
import unittest

import field_ownership as ownership
import test_debug_selection
from test_reg37_fields import _ROW, _RTL, _sample


_NEXT = dict(line=3, time="41", text=_ROW.replace("40 ", "41 ").replace("444", "448"))
_DRAFT = "L2 APB 读 0x444 counter 字段=0"


class Ownership(unittest.TestCase):
    project = test_debug_selection.Selection.project

    def test_recompute_both_offsets(self):
        for statement in [
            "base=0x200，base+16/+20 对应 0x208/0x20c（count_lo/hi）",
            "基址为0x0200，0x208/0x20C 对应 基址+0x10/+0x14",
            "CSR_BASE: 0x200，**CSR_BASE+16/+20** → 0x208/0x20c",
            "- CSR_BASE = 0x200，CSR_BASE+16/+20 对应地址 0x208/0x20c",
        ]:
            with self.subTest(statement=statement):
                out = ownership.review("# 结论\n" + statement, [])
                item, = out["issues"]
                self.assertEqual(item["line"], 2)
                self.assertEqual(item["actual"], ["0x210", "0x214"])
                self.assertEqual(out["status"], "contradicted")
                self.assertIn("0x210/0x214", ownership.hint(out))
        ok = ownership.review("base=0x200，base+16/+20 → 0x210/0x214", [])
        self.assertEqual((ok["checked"], ok["conflicts"]), (1, 0))
        self.assertTrue(ok["partial"])
        self.assertFalse(ownership.hint(ok))

    def test_ambiguous_base_or_arithmetic(self):
        for claim in [
            "假设 base=0x400，base+8 = 0x405",
            "base=0x400，base+8 = 0x404 + 4",
            "base=0x400，base+8 = 0x404/0x408",
            "base=0x400，base+8/4 = 0x404/0x408",
            "base=0x400，APB 读回 0x404 对应 base+8",
            "base=0x400，base+8 对应 0x404（读回值）",
            "offset + base=0x400，base+8 = 0x404",
            "base=0x400，base+8 = 0x404_",
            "base=0x400，base+8 = 0x404（字偏移）",
            "base=0x400，base+8 = 0x404 是错误的",
            "base=0x400，base+08 = 0x404",
            "base=0x400，base=0x404，base+8=0x404",
            "base=0xffffffffffffffff，base+1=0x0",
            "base=0x400\nbase+8 = 0x404",
            "base=0x400，m.base+8 = 0x404",
            "~~~sv\nbase=0x400，base+8 = 0x404\n~~~",
            "0x404/0x408 对应 count_lo/count_hi",
        ]:
            with self.subTest(claim=claim):
                self.assertFalse(ownership.review(claim, []))

    def test_static_base_requires_unconditional_constant(self):
        self.project({"r.sv": "module regs; localparam logic [15:0] STATUS_BASE=16'h200;"
                      " parameter ALT_BASE=16'h200; endmodule"})
        claim = "STATUS_BASE+8=0x210"
        result = ownership.review(claim, [], reader=self.reader, module="regs")
        self.assertEqual(result["issues"][0]["actual"], ["0x208"])
        self.assertEqual(result["issues"][0]["source_line"], 1)
        self.assertFalse(ownership.review(claim, [], reader=self.reader, module="other"))
        self.assertFalse(ownership.review("ALT_BASE+8=0x210", [], reader=self.reader, module="regs"))

    def test_swapped_pair_requires_two_unique_decoded_fields(self):
        self.project({"regs.sv": _RTL})
        for claim in [
            "remaining/index_value @ 0x444/0x448",
            "0x444/0x448 对应 remaining/index_value",
        ]:
            out = ownership.review(claim, [], reader=self.reader, module="regs")
            item, = out["issues"]
            self.assertEqual(item["kind"], "register_word_pair")
            self.assertEqual(item["source_lines"], [6, 5])
            self.assertEqual(item["actual"], ["0x448", "0x444"])
            self.assertIn("译码", ownership.hint(out))
        for claim in [
            "remaining/foo @ 0x444/0x448",
            "remaining/index_value @ 0x444/0x44c",
            "读回值 0x444/0x448 对应 remaining/index_value",
            "prdata=0x444/0x448（remaining/index_value）",
        ]:
            self.assertFalse(ownership.review(claim, [], reader=self.reader, module="regs"))
        out = ownership.review("index_value/remaining @ 0x444/0x448", [],
                               reader=self.reader, module="regs")
        self.assertEqual((out["checked"], out["conflicts"]), (1, 0))

    def test_decode_alias_is_not_a_unique_owner(self):
        rtl = _RTL.replace("default:", "16'h44c: prdata = remaining;\n    default:")
        self.project({"regs.sv": rtl})
        claim = "remaining/index_value @ 0x444/0x448"
        self.assertFalse(ownership.review(claim, [], reader=self.reader, module="regs"))

    def test_equal_reads_are_only_a_lead(self):
        for draft in [_DRAFT, "APB 读回 0x448 是计数字段", "L3 软件读取状态寄存器"]:
            out = ownership.review(draft, [_sample(), _NEXT])
            self.assertEqual((out["checked"], out["conflicts"], out["unchecked"]), (0, 0, 1))
            item, = out["unresolved"]
            self.assertEqual(item["kind"], "equal_readback")
            self.assertEqual(item["addresses"], ["0x444", "0x448"])
            self.assertEqual(item["log_lines"], [2, 3])
            self.assertIn("相邻寄存器", ownership.hint(out))
        for draft in ["APB 读 0x444", "软件读到状态字段=0x444", "L6 APB 读 0x444 字段"]:
            self.assertFalse(ownership.review(draft, [_sample(), _NEXT]))
        repeated = ownership.review((_DRAFT + "\n") * 32, [_sample(), _NEXT])
        self.assertEqual(repeated["unchecked"], 1)
        self.assertFalse(repeated["limited"])

    def test_skip_untrusted_or_unrelated_samples(self):
        for old, new in [
            ("clock=c", "clock=d"), ("scope=u", "scope=x"), ("ns=", "ps="),
            ("write=0", "write=1"), ("valid=1", "valid=0"), ("ready=1", "ready=0"),
            ("pre", "post"), ("prdata=0", "prdata=1"), ("pslverr=0", "pslverr=1"),
            ("pre", "pre reset=1"), ("pre", "pre paddr=0x444"), ("448", "444"),
        ]:
            with self.subTest(new=new):
                second = dict(_NEXT, text=_NEXT["text"].replace(old, new))
                self.assertFalse(ownership.review(_DRAFT, [_sample(), second]))
        for samples in [
            [_sample(), dict(_NEXT, line=4)], [_sample(clipped=True), _NEXT],
            [_sample(), _NEXT, _NEXT], [_sample(), _NEXT] * 257,
            [_sample(), dict(_NEXT, line={})],
        ]:
            self.assertFalse(ownership.review(_DRAFT, samples))

    def test_width_hint_never_proves_truncation(self):
        for text in ["日志 payload 只打印 64 位", "log payload only shows 64 bits",
                     "日志仅打印了 payload 的低 64 位", "日志只打印低64位"]:
            out = ownership.review(text, [])
            self.assertEqual(out["status"], "review_required")
            self.assertEqual(out["unresolved"][0]["kind"], "printed_width")
            self.assertIn("前导零", ownership.hint(out))
            self.assertNotIn("payload", ownership.hint(out))
        for text in ["日志 payload=0x84", "payload 宽度 64 位", "日志 payload 只打印 64 位？"]:
            self.assertFalse(ownership.review(text, []))

    def test_report_and_hints_are_bounded(self):
        out = ownership.review("base=0x20，base+8=0x24\n" * 200, [])
        self.assertTrue(out["limited"])
        self.assertEqual(out["omitted_issues"], out["conflicts"] - 3)
        self.assertLess(len(json.dumps(out)), 2000)
        self.assertFalse(ownership.hint(dict(issues=[dict(line=1, actual=["0x1\nexec"])])))
