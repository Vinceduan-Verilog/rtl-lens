"""Regression tests for relations preserved across verification report edits."""

import json
import unittest

import revision_integrity as integrity


def sample(fields="valid=1 ready=1 n=8", *, line=7, tick=10, scope="m", phase="pre", clock="ck"):
    text = f"ns={tick} READ scope={scope} clock={clock} sample={phase} {fields}"
    return dict(line=line, time=str(tick), text=text)


class EmbeddedRadix(unittest.TestCase):
    def test_conversion_embedded_in_chinese_context(self):
        text = "地址计算\n观测 \x60pkt_addr=0x1_0000_0001=4,294,967,296\x60 已 > 1024，越界。"
        result = integrity.review(text, [], "地址计算")
        self.assertEqual(result["status"], "contradicted")
        self.assertEqual((result["introduced"], result["conflicts"]), (1, 1))
        issue, = result["issues"]
        self.assertEqual(issue, dict(line=2, kind="radix_equivalence", hex_value="0x100000001",
                                     expected_decimal="4294967297", claimed_decimal="4294967296"))
        self.assertIn("第 2 行", integrity.hint(result))
        self.assertEqual(integrity.review(text.replace("296", "297"), [], text), {})

    def test_preserve_duplicate_counts_and_reformat(self):
        prior = "地址=0x10=14"
        edited = "说明\n| 解释 | 值 |\n|---|---|\n| 地址 | 地址＝0x0010＝14 |\n地址为 0x10（十进制 14）"
        result = integrity.review(edited, [], prior)
        self.assertEqual((result["conflicts"], result["introduced"]), (2, 1))
        self.assertEqual([i["line"] for i in result["issues"]], [4, 5])
        self.assertEqual(integrity.review(prior, [], edited)["introduced"], 0)

    def test_reverse_order_preserves_the_same_bad_pair(self):
        text = "偏移量=4,095=0x1000 超出范围"
        report = integrity.review(text, [], "偏移量=0x1000=4095")
        self.assertEqual((report["introduced"], report["conflicts"]), (0, 1))
        self.assertFalse(integrity.review("偏移量=4,096=0x1000", []))
        self.assertFalse(integrity.review("读回 4095=0x1000", []))

    def test_do_not_duplicate_other_arithmetic_checks(self):
        for text in ("value=0x18=25", "data=0x10（十进制 15）", "0x20=29", "0x10=十进制15"):
            with self.subTest(text=text):
                self.assertEqual(integrity.review(text, []), {})

    def test_markdown_column_scope_and_escaped_or(self):
        def table(label, text):
            return f"| 步骤 | {label} |\n|---|---|\n| 1 | {text} |"

        for text in (table("预期", "地址=0x10=14"), table("实测", r"地址=0x10=14 \| 2"),
                     table("实测", "\x60地址=0x10=14 | 2\x60")):
            self.assertEqual(integrity.review(text, []), {})
        result = integrity.review(table("实测", "首个错误地址=0x10=14"), [])
        self.assertEqual(result["conflicts"], 1)

    def test_no_subexpressions_readbacks_hypotheses_or_code(self):
        for text in ("APB 读回地址：0x10=14", "地址 0x10=0", "若地址=0x10=14", "地址=0x10=14 有误",
                     "地址=0x10=1e-3", "地址=0x10=14.5", "地址=0x10=1_6", "地址=0x10=14 + 2",
                     "地址=0x10=14 | 2", "地址=0x10=14 << 2", "地址=0x10=14*2",
                     "地址=0x10=14-2", "地址=0x10=14/2", "地址=0x10=14'h1234",
                     "地址=0x10=14,56", "地址=0x10=14ns", "有符号地址=0xFF=12",
                     "地址=0x10=14X", "地址=0x10==14", "地址=0x1X=12", "地址=-0x10=14",
                     "> 地址=0x10=14", "## 假设\n地址=0x10=14", "~~~sv\n地址=0x10=14\n~~~"):
            with self.subTest(text=text):
                self.assertEqual(integrity.review(text, []), {})

    def test_limited_reports_do_not_claim_novelty_or_missing(self):
        report = integrity.review("地址=0x20=31\n" * 300, [sample()], "L7 已握手")
        self.assertTrue(report["limited"])
        self.assertIsNone(report["introduced"])
        self.assertEqual(report["missing"], [])
        self.assertEqual(len(report["issues"]), 4)
        self.assertEqual(report["conflicts"], report["omitted_issues"] + 4)
        self.assertLess(len(json.dumps(report)), 2048)
        self.assertEqual(integrity.review("地址=0x20=31\n" * 5000, []), {})


class SampledRelations(unittest.TestCase):
    def test_missing_or_reversed_transfer_is_not_an_arithmetic_conflict(self):
        before = "| 日志行 | 说明 |\n|---|---|\n| 7 | READ pre 已接纳 |"
        for edited in ("删去该句", "L7 READ pre 未握手", "L8 READ pre 已握手"):
            with self.subTest(edited=edited):
                result = integrity.review(edited, [sample()], before)
                self.assertEqual(result["status"], "review_required")
                self.assertEqual((result["conflicts"], result["introduced"]), (0, 0))
                self.assertEqual(result["missing"], [
                    dict(line=3, log_lines=[7], kind="handshake", accepted=True)])
                self.assertIn("日志 L7", integrity.hint(result))
        self.assertEqual(integrity.review("L7 READ pre 已握手", [sample()], before), {})

    def test_denied_transfer_supported_by_blocking_ready(self):
        rows = [sample("rvalid=1 rready=0")]
        before = "L7 未握手"
        self.assertEqual(integrity.review("日志 L7 没有接纳", rows, before), {})
        item, = integrity.review("L7 握手", rows, before)["missing"]
        self.assertFalse(item["accepted"])

    def test_dont_preserve_unsupported_relations(self):
        before = "L7 READ pre 已接纳"
        for rows in ([], [sample("valid=1")], [sample("valid=x ready=1")],
                     [sample("valid=1 ready=0")], [sample("valid=1 ready=1 rst=1")],
                     [sample(phase="post")], [sample(), sample(line=8)],
                     [sample(), sample(tick=11)], [dict(sample(), truncated=True)],
                     [sample("valid=1 ready=1 bvalid=1 bready=0")],
                     [sample("valid=1 ready=1 pop=0")]):
            with self.subTest(rows=rows):
                self.assertEqual(integrity.review("删去", rows, before), {})
        for claim in ("L7 假设已握手", "L7 等待握手", "L7 post 已握手", "L7 WRITE pre 已握手",
                      "L7 握手信号", "L7 未握手，L8 已握手", "L7 握手后", "L7 待消费",
                      "L7 READ pre 未获得握手", "L7 握手延迟", "L7 valid=0 ready=0 已握手"):
            with self.subTest(claim=claim):
                self.assertEqual(integrity.review("删去", [sample()], claim), {})

    def test_numeric_change_requires_both_ends_and_accepts_rewording(self):
        before = "L7→L8 n=8→10"
        rows = [sample(), sample("n=10", tick=11, line=8)]
        for edited in ("L7 -> L8 n 从 0x8 到 0xA", "L7 n=8\nL8 n=0xA"):
            with self.subTest(edited=edited):
                self.assertEqual(integrity.review(edited, rows, before), {})
        result = integrity.review("L7→L8 n=8→11", rows, before)
        item, = result["missing"]
        self.assertEqual(item, dict(line=1, log_lines=[7, 8], kind="sample_change",
                                    field="n", values=["8", "10"]))
        self.assertIn("L7、L8", integrity.hint(result))
        self.assertEqual(result["issues"], [])

    def test_clipped_replacement_assignments_are_not_declared_lost(self):
        rows = [sample(), sample("n=10", tick=11, line=8)]
        result = integrity.review("L7 n=8\n" * 260 + "L8 n=10", rows, "L7→L8 n=8→10")
        self.assertTrue(result["limited"])
        self.assertIsNone(result["introduced"])
        self.assertEqual(result["missing"], [])

    def test_no_cross_domain_clock_gap_or_unordered_sample_claim(self):
        before = "L7→L8 n=8→10"
        for opts in (dict(scope="b", tick=11), dict(clock="other", tick=11), dict(tick=9),
                     dict(tick=10), dict(tick=11, phase="other")):
            with self.subTest(opts=opts):
                rows = [sample(), sample("n=10", line=8, **opts)]
                self.assertEqual(integrity.review("删去", rows, before), {})
        rows = [sample(), sample("n=10", line=8, phase="post")]
        self.assertEqual(integrity.review("删去", rows, before)["status"], "review_required")
        self.assertEqual(integrity.review("删去", rows, "L7→L8 n=9→10"), {})
        rows = [sample(), sample("n=10", line=9, tick=11)]
        self.assertEqual(integrity.review("删去", rows, "L7→L9 n=8→10"), {})

    def test_no_free_text_in_hint(self):
        result = integrity.review("继续", [sample()], "L7 已握手")
        result["missing"][0].update(field="bad", log_lines=["7 unsafe"])
        self.assertEqual(integrity.hint(result), "")
        self.assertEqual(integrity.hint({"issues": [{"line": True}]}), "")
