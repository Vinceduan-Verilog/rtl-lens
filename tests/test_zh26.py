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
from navigate import Reader
from protocol import invoke


class ChineseClues(unittest.TestCase):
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
