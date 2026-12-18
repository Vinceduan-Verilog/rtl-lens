"""Statement ranking for transport and accounting reports, in both languages."""

import unittest

import debug_clues
import debug_intent
import test_debug_selection as setup


class SymptomClues(unittest.TestCase):
    def test_healthy_bus_and_register_states(self):
        for background in (
            "接口没有总线报错",
            "状态寄存器读出正常的 0x8020",
            "first byte enables correct (0xa0)",
            "no bus error on software reads",
            "中断正常",
        ):
            self.assertEqual(debug_clues.focus(background + "，寄存器读回全零"), "寄存器读回全零")
        for uncertain in (
            "写入后还是没有总线报错",
            "注错后无总线错误",
            "状态寄存器并非正常的0x20",
            "地址正常，下一拍卡死",
            "control not correct (0x0)",
            "expected no bus error on software reads",
        ):
            self.assertIn(uncertain, debug_clues.focus(uncertain + "，数据正确"))

    def test_no_numeric_or_context_only_promotion(self):
        for q in (
            "寄存器预期值为0x0，实际值为0x01",
            "错误记录应全零，实际为0x10",
            "错误记录不得读回零",
            "寄存器偏移为0x00",
            "寄存器读0x0000，实际返回0x12",
            "register read 0x0 returns 0x12",
            "register reads 0 bytes",
            "队列模式下寄存器读回正常",
            "队列未处理新任务",
            "写地址 0x80",
            "写地址期望为 0x80",
            "读取位置跳到下一块时，读地址应按步长推进",
            "中断状态寄存器地址0x208期望为0x20，实际为0x40",
            "页尾地址进位正常，只有帧数不对",
        ):
            with self.subTest(query=q):
                roles = debug_intent.parse(debug_clues.focus(q)).roles
                self.assertFalse({"read_zero", "boundary", "credit"} & roles.keys())

    def test_repeated_tokens_are_bounded(self):
        for text in ("读" * 4096, "read " + "out " * 1000, "返回" * 2048, "页" * 4096):
            self.assertFalse(debug_intent.parse("寄存器" + text).roles)

    def test_operation_prefers_address_over_index(self):
        intent = debug_intent.parse("跨页后地址回绕，进位丢失")
        winner, why = intent.rank("io", "page_d", "driver", "{pos[55:8],pos[7:4]+1}", "", "")
        self.assertIn("carry", why)
        for rhs in ["pos[7:4] + 1", "{bus[9:0], pos[base +: W]}", "rom[pos[7:4] + 1]"]:
            score, _ = intent.rank("io", "page_d", "driver", rhs, "", "")
            self.assertLess(score, winner)


class LocalRanking(unittest.TestCase):
    design = """module unit(input logic clk, go, take, ack, fault, reset);
logic [47:0] fetch_addr, next_addr, end_addr;
logic [7:0] irqStatus, event_data, regs, saved, usedSlots;
logic [7:0] event_log[32];
logic fault_seen, entryValid;
assign irqStatus = {fault,go};
assign end_addr = fetch_addr + length;
assign next_addr = {fetch_addr[47:11],fetch_addr[10:3]+8'd1};
always_ff @(posedge clk) begin
 if (reset) entryValid <= 0;
 else if (fault) entryValid <= irq_enable[channel];
 if (fault) saved <= payload;
 if (go) event_log[wr] <= {kind[channel], owner, timestamp};
 if (take && event_log[rd][7]) usedSlots <= usedSlots - 1;
 else if (go) usedSlots <= usedSlots + 1;
end
assign rdata = entryValid ? saved : 0;
endmodule
"""

    def test_both_tiers(self):
        examples = (
            ("数据拍数正常，写地址过页后回绕", 8),
            ("首笔写入无误，第二笔写地址落到0x1000，预期0x1800", 8),
            ("byte enables correct (0x1), next write address wraps at page boundary", 8),
            ("Read address lost carry across a block boundary", 8),
            ("中断状态正常，异常详情读回全零", 11),
            ("复位完成。软件读取也没有总线报错。可是状态寄存器总是读出零", 11),
            ("No bus error on software reads, fault detail words read all zero", 11),
            ("完成队列取走所有条目后，分类额度未归还", 13),
            ("queue credits wrong after reading all completion records", 13),
        )
        for tier in ("units", "full"):
            fixture = setup.Selection()
            self.addCleanup(fixture.doCleanups)
            fixture.project({"chip.v": self.design}, tier)
            for query, line in examples:
                with self.subTest(tier=tier, query=query):
                    out = fixture.ask(query)
                    self.assertIn(line, [r["line"] for r in out["signals"][:2]])
                    self.assertLessEqual(out["coverage"]["modules_sampled"], 24)
                    self.assertIn(
                        {8: "arithmetic", 11: "payload", 13: "owner"}[line], out["checks"][0]
                    )
            result = fixture.ask("出队后可用信用点数偏小", terms="irqStatus")
            self.assertIn("irqStatus", [r["signal"] for r in result["signals"]])
            self.assertIn(14, [r["line"] for r in result["signals"][:3]])
