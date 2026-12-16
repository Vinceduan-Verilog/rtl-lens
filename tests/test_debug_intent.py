"""Independent, local statement comparisons with no project-specific vocabulary."""

import unittest

from debug_intent import parse


class IntentTests(unittest.TestCase):
    def prefer(self, symptom, winner, *others):
        intent = parse(symptom)

        def score(row):
            name, expr, guard, event = (*row, "", "")[:4]
            points, why = intent.rank("unit", name, "driver", expr, guard, event)
            self.assertEqual(bool(points), bool(why))
            self.assertIsInstance(points, int)
            self.assertLessEqual(points, 90)
            return points

        top = score(winner)
        self.assertGreaterEqual(top, 30)
        for other in others:
            self.assertGreater(top, score(other), other)

    def test_counters_and_feedback(self):
        self.prefer(
            "Packet counter increments twice",
            ("packetCnt_d", "packetCnt_q + 1'b1"),
            ("packetCnt_d", "0"),
            ("packetCnt_d", "packetCnt_q - 1"),
            ("packetCnt_d", "other_packetCnt_q + 1"),
            ("cycleCnt_d", "cycleCnt_q + 1"),
        )
        self.prefer(
            "写指针不前进",
            ("wr_ptr", "full ? wr_ptr : wr_ptr + step"),
            ("rd_ptr", "rd_ptr + step"),
            ("wr_ptr", "mem[wr_ptr +: WIDTH]"),
        )
        self.prefer("计数器清零", ("cnt", "'0"), ("cnt", "cnt + 1"))

    def test_expiration_and_pending(self):
        self.prefer(
            "倒计时中断未置位",
            ("pending_d", "1'b1", "tmr_q == 1"),
            ("pending_d", "1'b1", "uart_timeout"),
            ("pending_d", "1'b0", "tmr_q == 1"),
        )
        self.prefer(
            "Watchdog countdown",
            ("tick_q", "tick_q - 1"),
            ("tick_q", "reload"),
            ("tick_q", "tick_q + 1"),
        )

    def test_false_feedback(self):
        intent = parse("packet counter")
        for name, rhs in [
            ("value", "packet . value + 1"),
            ("value", "defs :: value - 1"),
            ("value", 'show("(value + 1)")'),
            ("value", "array[value + 1]"),
            ("hff", "8'hff + step"),
            ("d12", "'d12 - delta"),
        ]:
            with self.subTest(rhs=rhs):
                self.assertEqual(intent.rank("block", name, "driver", rhs, "", ""), (0, ""))

    def test_mask_and_numbered_port(self):
        self.prefer(
            "Byte enables overwrite the wrong lane",
            ("wrMask", "8'd1 << addr[2:0]"),
            ("wrMask", "8'hff"),
            ("wrMask", "addr[2] ? upper : lower"),
            ("bus", "data << addr[2:0]"),
        )
        self.prefer(
            "寄存器堆第一路读正常，第二路读不对",
            ("operand_b", "bank[addr_b]"),
            ("operand_a", "bank[addr_a]"),
            ("operand_b", "op[3:0]"),
        )
        self.prefer(
            "Wrong third operand",
            ("rd_3", "file[decode]"),
            ("rd_13", "file[decode]"),
        )

    def test_slices_and_join(self):
        self.prefer(
            "Multiplier high word selection",
            ("result", "hi ? product[2*W-1:W] : product[W-1:0]"),
            ("result", "control[mode ? 3 : 1]"),
            ("product_cnt", "go ? hold : 0"),
        )
        self.prefer(
            "跨字取指的缓存和拼接",
            ("buf", "data[W-1:HALF]", "fetch_ok", "posedge clk"),
            ("buf", "'0", "rst", "posedge clk"),
            ("latched_flag", "valid", "fetch_ok", "posedge clk"),
            ("latched_flag", "|{tag_a, tag_b}", "fetch_ok", "posedge clk"),
        )
        self.prefer(
            "Reassemble fragments",
            ("assembled", "{saved, rx[7:0]}"),
            ("assembled", "rx"),
        )

    def test_control_updates(self):
        self.prefer(
            "Next state transition",
            ("state_d", "SEND", "state_q : WAIT && go"),
            ("state_d", "state_q"),
            ("state_d", "IDLE", "!rst_n"),
        )
        self.prefer(
            "轮转仲裁没有推进",
            ("rr_base_d", "winner_idx + 1", "ack"),
            ("rr_base_d", "'0", "rst"),
            ("rr_base_d", "rr_base_q + 1"),
            ("packet_cnt", "packet_cnt + 1", "ack"),
        )
        self.prefer(
            "Which input mux is selected?",
            ("output_q", "sel ? north : south"),
            ("output_q", "south"),
        )

    def test_arbitration_uses_the_selected_value(self):
        intent = parse("round robin arbitration")
        points, _ = intent.rank(
            "scheduler", "next_bank", "driver", "bank_sel + 1'b1", "bank_ack", "posedge clk"
        )
        self.assertGreater(points, 60)
        for name, expr in [
            ("priority_mask", "active << off"),
            ("rr_bank", "entries[base +: W]"),
            ("slots_pending", "slots_pending - 1"),
        ]:
            self.assertEqual(intent.rank("scheduler", name, "driver", expr, "", ""), (0, ""))

    def test_bounded_aliases_and_neutral_requests(self):
        for prompt in ("缓存数据反压", "byte", "AXI write response", "UVM_FATAL [CFG]", "超时"):
            intent = parse(prompt)
            self.assertEqual(intent.terms, [])
            self.assertEqual(intent.rank("u", "cnt", "driver", "cnt + 1", "", ""), (0, ""))
        intent = parse("定时中断 字节计数器 读指针 字节掩码 操作数 乘积高位 状态机 拼接")
        self.assertTrue(intent.terms)
        self.assertLessEqual(len(intent.terms), 24)
        self.assertEqual(intent.terms, list(dict.fromkeys(t.lower() for t in intent.terms)))
        self.assertEqual(intent.rank("u", "cnt", "bind", "cnt + 1", "", ""), (0, ""))
