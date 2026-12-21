"""Selected prose statements use mathematical integers and explicit time units."""

import json
import random
import unittest

from assertion_timing import derive
from draft_numbers import review


def clock():
    rows = [
        dict(line=n, time=str(t), text=f"ps={t} EDGE scope=top domain=clk sample=pre cycle={n}")
        for n, t in enumerate((2000, 2020), 1)
    ]
    return derive(rows, {"line": 1, "operator": "|=>"}, "ps")


class DraftNumbers(unittest.TestCase):
    def test_claims_in_markdown_and_clauses(self):
        text = (
            "中文数值复核\n"
            "| 行 | 核对 |\n"
            "| -- | -- |\n"
            "| 12 | `next = advance(cursor, size)`，和 0x22 ≥ 0x42 触发进位 → `carry=1` |\n"
            "因此 **0x10 + 5 = 0x15**。计算结果 1 + 2 × 3 = 9；0b1_0 < 0x2"
        )
        out = review(text)
        self.assertEqual((out["status"], out["checked"], out["matched"]), ("contradicted", 4, 1))
        self.assertEqual(
            [(i["line"], i["operator"], i["left"], i["right"]) for i in out["issues"]],
            [(4, ">=", "34", "66"), (5, "==", "7", "9"), (5, "<", "2", "2")],
        )

    def test_exact_integer_precedence(self):
        for claim in (
            "(-4 + 6) * (10 − 2) = 0x10", "sum: 0b10_11 + 1 = 12",
            "3 - 9 + 2 = -4", "1 + 2*3 != 8", "2≤2", "0x10 ≠ 0x11",
            "count = 9+(-4) = 5", "6 - (-7) >= 13", "2×0x10+2 ≥ 0x22",
            "正确值应为 10 + (−3) = **0x7**", f"{hex(2**255)} + 1 > {hex(2**255)}",
        ):
            with self.subTest(claim=claim):
                self.assertEqual(review(claim)["matched"], 1)
        # Independent arithmetic oracle for a range of widths and signs.
        generator = random.Random(433)
        for _ in range(90):
            x, y, z = [generator.randint(-256, 256) for _ in range(3)]
            a = f"{x}+({y})*({z})"
            b = x + y * z
            self.assertEqual(review(f"{a} = {b}")["matched"], 1)
            self.assertEqual(review(f"{a} = {b + 1}")["status"], "contradicted")

    def test_unknown_expression_never_becomes_a_contradiction(self):
        for claim in (
            "0x11 = 0x10 + 0x1 = 0x1", "q = 2 >= 3", "if 2 + 2 == 0", "0xff > 256 is false",
            "0x10 >= 0x11 不成立", "若满足，1>3", "**反例**：0xA > 11", "1>2？", "2 > 3 if ...",
            "3 + val = 4", "word & 4 = 1", "1 | 2 = 3", "2+2=9 | 12", "addr + 0x10=0x1",
            "0x2 + 0xx3 = 1", "1_0_ + 1 = 2", "8'h80 + 1 = 1", "2**4 + 3= 0",
            "1 /= 2", "2 / 1 = 3", "1 + 2 = 4 ns", "1.5 + 1 = 3", "1e3+1=2",
            "3 == 2 == 1", "0b12=1", "1 = 0x_1", "1 = -", "1 = )", "1 + (3)4 = 0",
            "1 + +2 = 2", "1 * (() = 0", "1 = 0x0p1", "1=__import__('os')",
            "a = 1 + 2 > 4", "3=1+2*3 /* wrong */", "1 > 2, wrong", "value 123 => 1 > 2",
            "4+0x10 = 0x14, not 0x15", "0x1``0 != 1", "3 > 2 = 4",
            "1>2，实为假。", "1>2，尚未验证", "**错误**：0x10 ≥ 0x11", "8 位回绕，0xff+1=0",
            "0x11-0x12=0xff", "0x8000=-32768", "8-bit wrap, 255+1=0", "- 1+2=3",
            "1" + "*1" * 64 + "=0", f"{2 ** 256} = 0",
        ):
            with self.subTest(claim=claim):
                self.assertEqual(review(claim)["status"], "inconclusive")

    def test_time_conflict_despite_correct_request(self):
        result = clock()
        self.assertEqual(result["evaluation_time"], "2020")
        for text in (
            "断言求值沿 = 2000 ps", "检查时刻是 2 ns", "下一拍 2 ns 求值",
            "**断言失败时刻**：2ns", "**evaluation time**: 2000 ps",
            "下一拍（2 ns）求值", "下一沿的求值时刻是 2 ns", "assertion check time = 2 ns",
            "求值时间为 ps=2000", "断言在 2 ns 失败", "2 ns 时后件求值", "断言失败时刻是2ns",
            "- **核查结果**：故障时在 ps=2000 求值，状态保持；在正确版本里正常。",
            "Evaluation time: 2,000 ps", "assertion fails at 2 ns", "the assertion at 2 ns fails",
            "2000 ps 触发，`2 ns` 断言失败。", "assertion evaluates at 0.000002 ms",
        ):
            with self.subTest(text=text):
                out = review(text, result)
                self.assertEqual(out["status"], "contradicted")
                issue, = out["issues"]
                self.assertEqual((issue["kind"], issue["expected"]), ("evaluation_time", "2020 ps"))
        out = review("断言失败时刻是 2ns。assertion fails at 2.02 ns.", result)
        self.assertEqual((out["matched"], out["checked"]), (1, 2))

    def test_explicit_units_and_exact_digits(self):
        self.assertEqual(review("求值时刻为 0.00202 µs", clock())["matched"], 1)
        self.assertEqual(review("assertion evaluates at 2,020 ps", clock())["matched"], 1)
        self.assertEqual(review("在 2 ns 触发，断言在 2.02 ns 求值。", clock())["matched"], 1)
        big = "123456789123456789123456789.012345678901234567"
        out = review(f"求值时刻为 {big} ps", dict(clock(), evaluation_time=big[:-1] + "8"))
        self.assertEqual(out["status"], "contradicted")

    def test_ambiguous_times_abstain(self):
        for text in (
            "2.02 ns", "触发沿 2000ps", "下一沿 2 ns 采样", "2ns处检查", "2ns时失败",
            "断言在 2ns 触发", "周期为 2 ns", "断言在 2ns 或 3ns 失败", "断言在 2ns 求值吗",
            "第一条断言在2ns失败", "assertion fails at 2", "evaluation at 2 MS",
            "断言不是在 2 ns 求值", "断言在 ps=2e3 求值", "失败时刻 2000 ps", "错误出现在2ns",
            "evaluation time = 2,00 ps", "assertion fails at 2 ns if enabled",
            "可能，断言在 2ns 求值", "检查沿 2000", "求值时间为 2ns？", "断言在 2ns 前失败",
            "module top; // 2ns 断言失败", "assertion fails at 2 - 3 ns",
        ):
            with self.subTest(text=text):
                self.assertEqual(review(text, clock())["status"], "inconclusive")
        for timing in (
            None, {}, dict(clock(), status="unknown"), dict(clock(), unit="mixed"),
            dict(clock(), evaluation_time=None), dict(clock(), offset_cycles=2),
        ):
            with self.subTest(timing=timing):
                self.assertEqual(review("下一沿 2ns 求值", timing)["status"], "inconclusive")

    def test_excluded_markup(self):
        text = (
            "> 2 > 3\n"
            "    2 > 3\n"
            "~~~verilog\n"
            "2 > 3\n"
            "~~~\n"
            "````sv\n"
            "```\n"
            "2 > 3\n"
            "````\n"
            "2 > 3\n"
            "```\n"
            "2 > 3\n"
        )
        result = review(text)
        self.assertEqual([item["line"] for item in result["issues"]], [10])

    def test_bounded_inputs_and_response(self):
        for value in ("", " ", None, 0, ["1>2"], "\n", "0" * 4097):
            with self.assertRaises(ValueError):
                review(value)
        out = review("2>3。" * 1024)
        self.assertLessEqual(len(json.dumps(out)), 1800)
        self.assertEqual(out["checked"], 1024)
        self.assertGreater(len(out["issues"]), 0)
        self.assertEqual(len(out["issues"]) + out["omitted_issues"], 1024)
        both = review("1>2。" * 800 + "断言在 1ns 失败。", clock())
        self.assertEqual({i["kind"] for i in both["issues"]}, {"arithmetic", "evaluation_time"})
        self.assertEqual(len(both["issues"]) + both["omitted_issues"], 801)
        for text in (")" * 4096, "9" * 720 + " > 1", "0 +" * 200 + "1=0", "("*640 + "2>3"):
            self.assertFalse(review(text, clock())["issues"])
