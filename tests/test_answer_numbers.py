"""Arithmetic checks must abstain when a draft does not state a unique claim."""

import json
import random
import unittest
from decimal import Decimal, localcontext

from answer_numbers import check


class AnswerNumbers(unittest.TestCase):
    def test_bit_states_and_positions(self):
        for claim in (
            "0x1_0000_0008 置 bit40",
            "0x1_0000_0008，bit40=1",
            "0x1_0000_0008 的 bit 40 置位",
            "0x1_0000_0008 即 bit40",
            "位图 0X1_0000_0008 中 bit40 为 1",
            "mask=0x1_0000_0008, bit40 is set",
            "0x1_0000_0008 sets bit 40",
            "0x1_0000_0008 has bit 40 high",
            "BIT 40 of 4294967304 is 1",
            "0x1_0000_0008（bit40=1）",
            "`busy_mask=0x1_0000_0008`，`bit 40` 已置位",
        ):
            with self.subTest(claim=claim):
                report = check("采样后。\r\n  复核；  " + claim + "。")
                self.assertEqual(report["status"], "contradicted")
                self.assertEqual(report["checked"], 1)
                issue, = report["issues"]
                self.assertEqual((issue["line"], issue["column"], issue["quote"]), (2, 8, claim))
                self.assertEqual(issue["kind"], "bit")
                self.assertEqual((issue["claimed"], issue["actual"], issue["bit"]), (1, 0, 40))
                self.assertEqual(issue["set_bits"], [3, 32])
                self.assertEqual(issue["decimal"], "4294967304")
                self.assertEqual(issue["hex"], "0x100000008")

    def test_clear_vs_set(self):
        out = check(
            "0x0 bit 3 清零。0x8 bit3为0。0x88 bit 3 已清零。0b1000 bit 3 is clear. "
            "0x8 bit3=1. 0b1000 sets bit 3. 0x8 bit 3 is high. 0x0 bit3=0."
        )
        self.assertEqual(out["checked"], 8)
        self.assertEqual(len(out["issues"]), 3)
        for issue in out["issues"]:
            self.assertEqual((issue["claimed"], issue["actual"]), (0, 1))

    def test_independent_bit_oracle(self):
        rng = random.Random(552)
        for i in range(256):
            value = rng.getrandbits(256)
            positions = [j for j, char in enumerate(f"{value:b}"[::-1]) if char == "1"]
            actual = int(i in positions)
            literal = (hex, bin, str)[i % 3](value)
            self.assertEqual(
                check(f"{literal} bit{i}={actual}")["status"], "consistent_on_checked_claims"
            )
            issue, = check(f"{literal} bit{i}={1 - actual}")["issues"]
            self.assertEqual((issue["actual"], issue["bit"]), (actual, i))
            self.assertEqual(issue["set_bits"], positions[:4] + positions[-4:])
            self.assertEqual(issue["omitted_bits"], len(positions) - 8)

    def test_exact_base_conversions(self):
        top = (1 << 256) - 1
        report = check(
            f"0xA=0010。0XfF 即 0b1111_1111。{top} equals {hex(top)}。"
            f"{hex(top)} = {top - 1}。0b1_010 is 0xB。0x09 等于 0b111。"
            "0x10 即十进制 17。"
        )
        self.assertEqual(report["checked"], 7)
        self.assertEqual(
            [i["correct"] for i in report["issues"]], [str(top), "0xa", "0b1001", "16"]
        )
        self.assertEqual(report["issues"][0]["omitted_bits"], 248)
        self.assertEqual(report["issues"][0]["hex"], hex(top))
        out = check("0x09（十进制10）。0x10 (decimal 16). 12 (decimal 0xFF).")
        self.assertEqual((out["checked"], out["unchecked"]), (2, 1))
        self.assertEqual(out["issues"][0]["correct"], "9")

    def test_time_conversion_keeps_lowest_digit(self):
        cases = [
            ("0.000000000000000001", "fs", "s", -15),
            ("12345678901234567890123456789012.123456789012345678", "s", "fs", 15),
            ("1.000000000000000001", "ns", "ps", 3),
            ("12", "us", "ms", -3),
            ("0000.125", "µs", "ns", 3),
        ]
        with localcontext() as ctx:
            ctx.prec = 90
            for value, unit, target, places in cases:
                with self.subTest(value=value):
                    exact = format(Decimal(value).scaleb(places).normalize(), "f")
                    out = check(f"{value} {unit}=0 {target}")
                    issue, = out["issues"]
                    self.assertEqual(issue["kind"], "time")
                    self.assertEqual(issue["correct"], exact + " " + target)
        good = check("1.001 ns equals 1001 ps. 000.0 s = 0 ps. 2 μs 即 2000.000 ns.")
        self.assertEqual((good["checked"], good["issues"]), (3, []))

    def test_unsupported_statements_are_not_contradictions(self):
        for text in (
            "bit40=1",
            "bit3=1 bit4=1",
            "mask0 bit3=1",
            "busy1 bit3=1",
            "`0x1``0` bit3=1",
            "busy=0x1, done.bit4=1",
            "busy=0x1，done=0x8，bit 3=1",
            "0x3 和 0x1 的 bit3=1",
            "0x8 != 0x4，bit 3 为 1",
            "0x8 == 7",
            "0x8 != 7",
            "0x8 & 0x1=7",
            "用 0x8 清零 bit 3",
            "write 0x8 to clear bit 3",
            "0x8 clears bit 3",
            "if 0x8 has bit 4 set",
            "if: 0x8 has bit 4 set",
            "假如 0x8 置 bit4",
            "0x8 并非 bit4=1",
            "0x8 does not have bit4 set",
            "0x8 bit 4 is set?",
            "0x8 bit4=1 是错的",
            "0x8 bit4=1 if enabled",
            "0x8 不是 7",
            "0x8 bit4=1'b0",
            "4'h10 bit0=1",
            "4'b10000 置 bit4",
            "0xx8 bit2=1",
            "0b10z0 bit2=1",
            "0b1020 bit2=1",
            "0x_8 bit2=1",
            "0x8__0 bit2=1",
            "0x8_ bit2=1",
            "0x8 bit256=1",
            "0x8 bit-1=1",
            "0x8 bit9999999999999=1",
            f"{hex(1 << 256)} bit1=1",
            "1.25 bit2=1",
            "-0x8 bit2=1",
            "0x8 + 1 = 8",
            "1 ns ≈ 999 ps",
            "1 MS = 999 ps",
            "delay 1ns = 999",
            "1e3 ps=99ns",
            "__import__('builtins').exit()",
        ):
            with self.subTest(text=text):
                out = check(text)
                self.assertEqual(out["status"], "inconclusive")
                self.assertEqual(out["checked"], 0)
                self.assertFalse(out["issues"])

    def test_partial_coverage_and_budget(self):
        report = check("0x8=8。if 0x8 sets bit 2。bit3=0")
        self.assertEqual((report["checked"], report["unchecked"]), (1, 2))
        self.assertIn("LSB=0", report["scope"])
        for claim in ("0x0=1", "0x8 的 bit 2 置位", f"{bin((1 << 256) - 1)} bit255=0"):
            count = 4096 // (len(claim) + 1)
            out = check(((claim + "。") * count).ljust(4096))
            self.assertEqual(out["checked"], count)
            self.assertEqual(out["omitted_issues"] + len(out["issues"]), count)
            self.assertGreater(out["omitted_issues"], 0)
            self.assertTrue(out["issues"])
            self.assertLessEqual(len(json.dumps(out).encode()), 2048)
        for value in ("", None, True, {}, [], "\n\t ", "a" * 4097):
            with self.assertRaises(ValueError):
                check(value)
