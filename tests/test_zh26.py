"""Symptom ranking with healthy context, failures and mixed-language signals."""

from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import debug_clues
import debug_intent
import debug_replica
from debug_start import vocabulary
from failure_sites import Candidates
from navigate import Reader
from protocol import invoke


class ChineseClues(unittest.TestCase):
    def test_qualified_success_can_describe_the_failure(self):
        for symptom in (
            "写寄存器要写两次才成功，中断没有使能",
            "加载后计数器值才正确，偶发超时",
            "读10次只有1次正确，偶发丢数",
            "Only 1 of 3 reads passed, lane 1 is stuck",
            "Only the low byte is correct, upper byte reads 0",
            "接口只在空闲时通过，随后掉线",
        ):
            self.assertEqual(debug_clues.focus(symptom), symptom)
        self.assertEqual(debug_clues.focus("报文正常，中断未响应"), "中断未响应")

    def test_continuations_keep_the_subject(self):
        for text in ("状态机复位正常，启动后卡死", "计数器正常，递增出错",
                     "DMA正常，上电后死锁", "接口正常，初始化之后无响应"):
            self.assertEqual(debug_clues.focus(text), text)
        self.assertEqual(debug_clues.focus("写地址正常，启动后中断丢失"), "启动后中断丢失")

    def test_english_failure_actions(self):
        for text, action in (
            ("After a software clear the counter doesn't increment", "up"),
            ("Software clears the counter but it fails to count down", "down"),
            ("The counter is loaded correctly but doesn't count up", "up"),
            ("The timer is reloaded on match but stops decrementing", "down"),
            ("Software clears the counter and the counter no longer increments", "up"),
            ("After reload the counter won’t increment", "up"),
            ("The counter is unable to decrement after clear", "down"),
            ("Clear failed while counter increments", "clear"),
            ("Load works but increment is broken", "up"),
        ):
            self.assertEqual(debug_intent.parse(text).action, action, text)

    def test_zero_readback_and_expected_values(self):
        for text in ("SPI读回数据为0", "读到的数据为 0", "read data is 0", "回读数据为零",
                     "期望寄存器读回0x10，实际读回0", "APB寄存器读回的数据是零"):
            intent = debug_intent.parse(text)
            self.assertIn("read_zero", intent.roles, text)
            self.assertNotIn("packing", intent.roles, text)
            self.assertLess(intent.rank("u", "result", "driver", "data >> shift", "", "")[0],
                            intent.rank("u", "rdata", "driver", "en ? payload : 0", "", "")[0])
        for text in ("期望寄存器读回0，实际读回0x10", "期望信号读出数据为0，实际为1",
                     "expected register read 0, got 0x1", "SPI读回数据为0.5", "写数据为0",
                     "expect read data 0, got 1", "bytes observed 0.5"):
            self.assertFalse({"read_zero", "packing"} & debug_intent.parse(text).roles.keys(), text)
        for text in ("读回数据部分为0", "移位后数据为0", "高字节为0"):
            self.assertIn("packing", debug_intent.parse(text).roles, text)

    def test_checker_terms_next_to_chinese(self):
        for text, word in (("awready一直为0", "aw"), ("该ARVALID错了", "ar"),
                           ("apb读回数据为0", "prdata")):
            self.assertIn(word, Candidates(text, text).concepts)
        for text in ("awready_q卡死", "my_apb读失败", "araddr2悬空"):
            self.assertFalse(Candidates(text, text).concepts)

    def test_negation_and_intermittent_failures_survive(self):
        for failed in (
            "中断未能正常结束",
            "中断未完全符合预期",
            "数据并非没有错误",
            "注错后没有错误",
            "计数器并不是完全正确",
            "校验从未符合预期",
            "数据没有全部正确",
            "通道 0 偶尔正常",
            "复位后输出应该正常",
            "触发超时后才正常",
            "UVM_ERROR [FIFO] 读回正常",
        ):
            with self.subTest(failed=failed):
                self.assertEqual(debug_clues.focus(f"{failed}，错误地址都正常"), failed)
        # A request for the healthy behavior alone must remain searchable.
        self.assertEqual(debug_clues.focus("清零正常。"), "清零正常。")

    def test_healthy_terms_are_not_weak_aliases(self):
        categories, hints, _ = vocabulary(
            "AXI写地址正确，计数器停滞，错误地址都正常", "", {"components": []}
        )
        self.assertEqual(categories, ["stall"])
        for word in ("fault", "err_addr", "addr", "axi", "awvalid", "wr"):
            self.assertNotIn(word, hints.terms)
        self.assertEqual(debug_clues.focus("数据没有错误，但是计数器漏计"), "计数器漏计")

    def test_subjects_and_ordinals_in_contrasts(self):
        for text in ("计数器正常，但随后卡死", "计数器正常，之后不再递增"):
            self.assertIn("count", debug_intent.parse(debug_clues.focus(text)).roles)
        text = debug_clues.focus("寄存器堆第一路读正常，第二路读不对")
        self.assertIn("2", debug_intent.parse(text).ordinal)
        for text in ("地址数据过期", "字节数组丢失", "字节数值偏大", "报文数据错误"):
            self.assertNotIn("count", debug_intent.parse(text).roles)

    def test_failure_takes_priority_over_other_actions(self):
        for text, action in (
            ("清零后计数器递增", "up"),
            ("计数器未递增，软件已清零", "up"),
            ("计数器递增两次，尝试清零", "up"),
            ("计数器正常递增，第二次加载失败", "load"),
            ("定时器重装时无法递减", "down"),
            ("通道清零失败，计数器继续递增", "clear"),
            ("计数器预期递增两次，实际清零", "clear"),
            ("计数器应当清零，实际递增", "up"),
        ):
            with self.subTest(text=text):
                self.assertEqual(debug_intent.parse(text).action, action)

    def test_ascii_boundaries_around_chinese_and_hdl_names(self):
        for text, role in (
            ("这个watchdog超时", "count"),
            ("该FSM卡住", "state"),
            ("写pointer停滞", "pointer"),
            ("AXI的WSTRB错误", "mask"),
            ("触发IRQ未置位", "irq"),
        ):
            self.assertIn(role, debug_intent.parse(text).roles, text)
        for text in ("my_watchdog_q超时", "FSM123超时", "wstrb_backup错误", "ptr_t超时"):
            self.assertFalse(debug_intent.parse(text).terms, text)
        self.assertIn("valid", debug_clues.topics("输出valid卡住"))
        self.assertNotIn("valid", debug_clues.topics("输出valid_q卡住"))

    def test_ranges_cannot_choose_a_single_replica(self):
        for text in ("lane 3 to 6", "bank 2 THROUGH #4", "port 1–3", "通道1至3"):
            self.assertIsNone(debug_replica.parse(text), text)
        self.assertTrue(debug_replica.parse("通道3超时").matches("channel_3_ready"))


class SymptomRanking(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        root = Path(temp.name)
        (root / "tracker.sv").write_text(
            """module tracker(input logic clk, rst, step, irq, err, input logic [31:0] addr);
logic [15:0] packet_count; logic irq_pending; logic [31:0] error_addr;
always_ff @(posedge clk) begin
  if (rst) packet_count <= 0;
  else if (step) packet_count <= packet_count + 1;
end
always_ff @(posedge clk) if (err) error_addr <= addr;
always_ff @(posedge clk) if (irq) irq_pending <= 1;
logic [31:0] written_bytes;
always_ff @(posedge clk) if (step) written_bytes <= written_bytes + 8;
endmodule
""",
            encoding="utf8",
        )
        cls.readers = {}
        tool = str(Path(__file__).resolve().parents[1] / "lens.py")
        for tier in ("units", "full"):
            db = root / (tier + ".db")
            subprocess.run(
                [
                    sys.executable, "-IB", tool, "index", "--mode", tier,
                    "--root", str(root), "--db", str(db),
                ],
                capture_output=True,
                check=True,
            )
            reader = Reader(db)
            cls.addClassCleanup(reader.db.close)
            cls.readers[tier] = reader

    def test_same_failure_before_and_after_healthy_context(self):
        for tier, reader in self.readers.items():
            for symptom in (
                "报文计数器递增两次",
                "错误地址正常，报文计数器递增两次才成功，中断没有使能",
                "After a software clear the counter doesn't increment",
                "报文计数器递增两次，清零功能正常",
                "清零功能正常，报文计数器递增两次",
                "报文计数器递增两次但清零功能正常",
                "计数器不递增，寄存器已清零",
                "中断正常但计数器不再递增",
                "计数器正常，但随后卡死",
                "数据没有错误，但是计数器漏计",
                "计数器漏计，错误地址没有错误",
                "计数器未完全符合预期，错误地址正常",
                "计数器停滞",
                "计数器停滞，错误地址都正常",
                "错误地址都正常，计数器停滞",
                "错误地址正常而计数器停滞",
                "计数器停滞，错误地址正常.",
                "计数器停滞；error_addr 正确。\n中断也正常",
                "错误地址都正常，但是清零后计数器未递增",
            ):
                with self.subTest(tier=tier, symptom=symptom):
                    row = invoke(reader, "debug_start", dict(symptom=symptom))["signals"][0]
                    self.assertEqual((row["signal"], row["line"]), ("packet_count", 5))

    def test_reported_byte_count_with_healthy_data_and_interrupt(self):
        args = dict(
            symptom="传输完成，目的地址数据全部正确，中断也正常，但是发生写响应错误时，"
            "软件读出的成功传输字节数偏小"
        )
        for reader in self.readers.values():
            result = invoke(reader, "debug_start", args)
            self.assertEqual(result["signals"][0]["signal"], "written_bytes")
            self.assertIn("data", result["categories"])

    def test_failed_clear_is_not_a_healthy_qualifier(self):
        for reader in self.readers.values():
            args = dict(symptom="计数器未能正常清零，递增功能正常")
            row = invoke(reader, "debug_start", args)["signals"][0]
            self.assertEqual((row["signal"], row["line"]), ("packet_count", 4))

    def test_strong_evidence_and_terms_never_use_reduced_text(self):
        for reader in self.readers.values():
            result = invoke(
                reader,
                "debug_start",
                dict(
                    symptom="UVM_ERROR [CHK] 计数器停滞，tracker.sv:7 的错误地址正常",
                    terms="error_addr",
                ),
            )
            self.assertIn("[CHK]", result["first_report_hint"])
            self.assertIn("error_addr", [r["signal"] for r in result["signals"]])
            locations = [r["line"] for r in result["evidence"] if r["kind"] == "log_location"]
            self.assertEqual(locations, [7])

    def test_length_limit_allows_many_short_clauses(self):
        phrase = "复位正常，" * 818 + "计数器停滞。"
        self.assertEqual(len(phrase), 4096)
        result = invoke(self.readers["units"], "debug_start", dict(symptom=phrase))
        self.assertEqual(result["signals"][0]["line"], 5)
        with self.assertRaises(ValueError):
            invoke(self.readers["units"], "debug_start", dict(symptom=phrase + "。"))
