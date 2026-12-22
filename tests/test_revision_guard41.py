"""Regression tests for new observations and denials in edited Chinese reports."""

import ast
import json
import unittest
from copy import deepcopy
from pathlib import Path

import revision_delta as guard


def sample(fields="ptr=8 delta=0x20 tag=4", line=7, phase="pre", tick=10, scope="m"):
    text = f"ns={tick} READ scope={scope} clock=ck sample={phase} {fields}"
    return dict(line=line, time=str(tick), text=text)


def md(cell, ref="7", header="说明"):
    return f"| 日志行 | 时刻(ps) | {header} |\n|---|---|---|\n| {ref} | 10000 | {cell} |"


class RevisionGuard(unittest.TestCase):
    def test_natural_decimal_in_table_and_distance_not_a_second_event(self):
        first = md("READ pre：ptr=8，delta=0x20")
        final = md("距 L6 为 1 拍，READ pre：ptr=8，错误间隔进入预计算，此时 delta=0。")
        result = guard.review(final, [sample()], first)
        self.assertEqual((result["status"], result["introduced"]), ("contradicted", 1))
        item, = result["issues"]
        self.assertEqual((item["line"], item["field"], item["actual"]), (3, "delta", "0x20"))
        self.assertEqual(item["log_lines"], [7])
        self.assertEqual(result["missing"], [dict(line=3, log_line=7, field="delta")])
        self.assertIn("日志 L7", guard.hint(result))

    def test_reworded_and_duplicate_claims(self):
        first = md("8", header="ptr")
        self.assertFalse(guard.review("日志 L7：实测 ptr=0x8", [sample()], first))
        final = "日志 L7：实测 ptr=8。\nL7 当前 ptr=9。"
        out = guard.review(final, [sample()], first)
        self.assertEqual((out["introduced"], out["missing"]), (1, []))
        self.assertEqual(guard.review(final, [sample()], "L7 ptr=0x09")["introduced"], 0)
        self.assertEqual(guard.review(final + "\nL7 ptr=9", [sample()], final)["introduced"], 1)
        self.assertEqual(guard.review("L7 当前 ptr=10", [sample()], final)["introduced"], 1)
        self.assertFalse(guard.review("L7 ptr=8", [sample()], final))

    def test_lost_anchor_is_not_a_new_conflict(self):
        out = guard.review("L7 开始处理", [sample()], md("ptr=8，delta=0x20"))
        self.assertEqual(out["status"], "review_required")
        self.assertEqual((out["conflicts"], out["introduced"]), (0, 0))
        self.assertEqual({x["field"] for x in out["missing"]}, {"ptr", "delta"})
        self.assertIn("首稿第 3 行", guard.hint(out))

    def test_exact_physical_and_global_denials(self):
        samples = [sample(), sample("delta=0x40", line=8, scope="n")]
        for text in ["L7 delta 字段该行未打印", "第 7 行未采样 delta", "日志 L7 没有打印 delta。",
                     md("未直接记录 delta"), "日志 L7：读握手（delta 该行未捕获）"]:
            with self.subTest(text=text):
                item, = guard.review(text, samples)["issues"]
                self.assertEqual((item["kind"], item["actual"], item["log_lines"]),
                                 ("sample_present", "0x20", [7]))
        self.assertFalse(guard.review("日志未探测 delta", samples))
        current = "日志未探测 delta/ptr"
        self.assertEqual(guard.review(current, [sample()])["conflicts"], 2)
        self.assertEqual(guard.review(current, samples)["conflicts"], 1)
        self.assertFalse(guard.review("L9 没有记录 ptr", samples))

    def test_early_unknowns_and_scoped_claims(self):
        before = sample("tag=x", line=4, tick=5)
        self.assertEqual(guard.review("日志未记录 tag", [before, sample()])["conflicts"], 1)
        for text in ["L4 未记录 tag", "本次事务日志未记录 tag", "报告中未采样 tag",
                     "L7 没有记录 tags", "L7 中并非未记录 tag", "此前的日志未采样 tag",
                     "L7 未记录 m.tag", "L7 数据未知", "L7 未采样 tag[2]"]:
            self.assertFalse(guard.review(text, [before, sample()]), text)

    def test_mixed_observations_and_denials(self):
        for clause, present in (
            ("ptr=9，未打印 x", False), ("ptr=9，未打印 tag", True),
            ("ptr=9，未打印 tag=9", False), ("ptr=9，没有采样 tag", True),
            ("ptr=9（未打印 tag）", True), ("ptr=9 (tag not logged)", True),
            ("ptr=9，未打印（tag=1，delta=2）", False),
            ("ptr=9, tag was not logged.", True), ("ptr=9, no sample for x", False),
            ("ptr=9, tag=9 not recorded", False), ("ptr=9, did not print tag", True),
        ):
            for text in ("L7 " + clause, md(clause)):
                with self.subTest(text=text):
                    report = guard.review(text, [sample()], "L7 ptr=8")
                    expected = [("ptr", "sample_value")]
                    if present:
                        expected.append(("tag", "sample_present"))
                    self.assertEqual([(i["field"], i["kind"]) for i in report["issues"]], expected)
                    self.assertEqual(report["introduced"], len(expected))
        for text in ("L7 未打印 ptr=9", "L7 ptr=8，未打印 tag=9", "L7 未打印（ptr=9）",
                     "L7 did not log (ptr=9)", "L7 ptr=9 is not correct, tag not logged",
                     "L7 假设 ptr=9，未打印 tag", "L7 ptr=1,024, x not sampled",
                     "L7 未打印 ptr=9）", "L7 未打印（ptr=9"):
            self.assertFalse(guard.review(text, [sample()]), text)

    def test_json_and_wide_values(self):
        v = (1 << 200) - 1
        data = dict(ns=10, event="READ", scope="m", clock="ck", sample="pre", payload=hex(v))
        s = sample()
        s["text"] = json.dumps(data)
        item, = guard.review("L7 payload=12", [s])["issues"]
        self.assertEqual(item["actual"], hex(v))
        self.assertFalse(guard.review("L7 payload=" + hex(v), [s]))
        self.assertFalse(guard.review("L7 payload=" + str(2**256), [s]))
        data["payload"] = "0x1xxx"
        s["text"] = json.dumps(data)
        self.assertFalse(guard.review("L7 payload=0", [s]))

    def test_no_unknown_or_conflicting_records(self):
        good = sample()
        for row in [sample("ptr=x"), sample("ptr=9 ptr=9"), sample("ptr=9 rst_n=0"),
                    sample("ptr=8 level=UVM_ERROR"), sample("ptr=8 domain=other"),
                    sample(phase="none"), sample("ptr=8 stage=post"),
                    dict(good, time="20"), dict(good, line=True), dict(good, text=42),
                    *[dict(good, **{k: True}) for k in
                      ("weak_time_field", "clipped", "unterminated", "truncated", "barrier")]]:
            self.assertFalse(guard.review("L7 ptr=0", [row]), row)
        reset = dict(line=8, time="10", text="ns=10 FLUSH scope=m")
        for peer in [reset, sample(line=8), sample(tick=11), dict(sample(line=8), barrier=True)]:
            self.assertFalse(guard.review("L7 ptr=0", [good, peer]), peer)
        self.assertEqual(guard.review("L7 ptr=0", [good, sample(line=8, phase="post")])["conflicts"], 1)

    def test_ignore_inferences_repair_transitions_and_irrelevant_phases(self):
        for text in [
            "L7 修正后 ptr=9", "L7 预计 ptr=9", "L7 ptr=9（未验证）", "若 L7 ptr=9",
            "日志 L7 ptr=8，修复后 ptr=9", "L7 假设 ptr=9", "L7 并非 ptr=9",
            "L7 ptr=9→8", "L7 ptr=9+4", "L7 ptr=9 - 1", "L7 ptr=9'b11",
            "L7 ptr=9 ns", "L7 ptr=9.1", "L7 ptr=9,123", "L7 ptr=9_",
            "L7 post ptr=9", "L7 沿后 ptr=9", "L7 WRITE pre ptr=9", "L7 a.ptr=9",
            "L7 foo.sv:8 ptr=9", "L7 L8 ptr=9", "L7–8 ptr=9", "L7 与 L8 的 ptr=9",
            "L7 ptr[3]=0", "L7 PTR=9", "L7 ptr==9", "L7 ptr<=9", "L7 scope=m ptr=9",
            "示例：\nL7 ptr=9", "## 修复后\n\nL7 ptr=9", "~~~sv\nL7 ptr=9\n~~~",
            "> L7 ptr=9", "    L7 ptr=9", "L7 \x60ptr=9", md("ptr=9", "7~8"),
            md("ptr=9", header="修正后"), md("修正后 ptr=9"), md("post ptr=9"),
        ]:
            self.assertFalse(guard.review(text, [sample()]), text)

    def test_bounded_reports_and_safe_hints(self):
        old = "L7 ptr=8\n" * 260
        report = guard.review("L7 ptr=9\n" * 260, [sample()], old)
        self.assertTrue(report["limited"])
        self.assertIsNone(report["introduced"])
        self.assertGreater(report["omitted_issues"], 0)
        self.assertLess(len(json.dumps(report)), 1800)
        s = [sample("SECRET=1234 other=abcd")]
        before = deepcopy(s)
        report = guard.review("L7 SECRET=3", s)
        self.assertEqual(s, before)
        self.assertNotIn("SECRET", guard.hint(report))
        self.assertNotIn("1234", guard.hint(report))
        report["issues"][0]["log_lines"] = ["INJECT"]
        self.assertFalse(guard.hint(report))
        self.assertFalse(guard.hint({}))

    def test_compatibility(self):
        ast.parse(Path(guard.__file__).read_text("utf8"), feature_version=(3, 8))

    def test_inference_metadata_and_ambiguous_names(self):
        for text in ("L7 ptr=9（待核）", "L7 ptr=8 或 ptr=9", "L7 ptr=9（未复核）",
                     "L7 ptr=9 是错误说法。", "L7 ptr=9 是错误的。", "L7 ptr=9 这种说法有误。",
                     "L7 前件 ptr=9", "L7 后一拍 ptr=9", "L7 预估 ptr=9", "L7 未知 ptr=9",
                     "以往，日志未采样 ptr", md("ptr=9", header="post"),
                     "## 修订后预测\n\nL7 ptr=9", "L7 ptr=8，预期 ptr=9"):
            self.assertFalse(guard.review(text, [sample()]), text)
        self.assertFalse(guard.review("L7 ptr=9", [sample("ptr=8 CLOCK=q")]))
        self.assertFalse(guard.review("L7 ptr=8，预期 ptr=9", [sample()], "L7 ptr=8"))
