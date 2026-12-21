"""Synthetic prose and citations for the incremental answer checks."""

import json
import random
import unittest

from answer_consistency import check
from table_review import check as review_table

PACKED = "0x000000010001222200000000"
SHORT = "0x100012222_0"


def row(n, stamp, packed=PACKED, unit="ns"):
    return dict(line=n, time=str(stamp), text=f"{unit}={stamp} WRITE phase=post payload={packed}")


ROWS = [row(3, 9), row(4, 9), row(5, 15)]


def table(ref, time, detail="观察", label="时间(ns)"):
    return f"| 日志行 | {label} | 事件 |\n|---|---|---|\n| {ref} | {time} | {detail} |"


class AnswerConsistency(unittest.TestCase):
    def test_chinese_clauses(self):
        text = (
            "证据\r\n"
            "当前总数为 `32 + 2 = 66` 字节，累计了两项。\n"
            "打包的十六进制结果为 **（6 << 7） | 2 ＝ 0x62**。\n"
            "相同位置的下标为 32+2=34；高字段合并后得到 (6<<7)|2 = 0x302。"
        )
        out = check(text)
        self.assertEqual((out["checked"], out["matched"]), (4, 2))
        self.assertEqual([(i["kind"], i["line"], i["actual"], i["claimed"]) for i in out["issues"]],
                         [("arithmetic", 2, "34", "66"), ("bitwise", 3, "0x302", "0x62")])

    def test_no_duplicate_standalone_results(self):
        for draft in ("32+2=66", "计算结果：1+2×3=9", "合计 0xa + 3=1", "1 << 7 = 16",
                      "位图 = 1 << 2 = 8", "0x8 中 bit3 已清零", "busy_mask=0x8，bit 3=0",
                      "寄存器 0x8 的字段 [3:2] = 0", "0x8=9"):
            with self.subTest(draft=draft):
                self.assertEqual(check(draft)["checked"], 0)
        for detail in ("payload=" + SHORT, "WRITE payload=" + SHORT, "实际：payload=" + SHORT):
            draft = table("L3", 9, detail)
            self.assertEqual(review_table(draft, ROWS)["status"], "contradicted")
            self.assertEqual(check(draft, ROWS)["checked"], 0)

    def test_formula_before_threshold_only(self):
        for lead in ("寄存器=0x0500_0000：", "watermark=0x10: ", "本次计数为 ", ""):
            with self.subTest(lead=lead):
                detail = lead + "32+2=66 ≥ limit"
                bad = check(table("L3", 9, detail), ROWS)
                issue, = bad["issues"]
                self.assertEqual((issue["kind"], issue["line"], issue["actual"]), ("arithmetic", 3, "34"))
                good = check(table("L3", 9, detail.replace("66", "34")), ROWS)
                self.assertEqual(good["matched"], 1)
        self.assertEqual(check("实际和为 0x2A+1=0x2B")["matched"], 1)
        for text in ("本次计数为 32+2==66 >= limit", "32+2=66 ≥ limit + 3", "32+2=66 ≥ amount?"):
            self.assertEqual(check(text)["checked"], 0)

    def test_decline_unsupported_expressions(self):
        for claim in ("0xff + 1 = 0（截断）", "0xff+1=0 个周期？", "1<<256 = 0", "2 << 255 = 0",
                      "8'hff + 1=0", "0x_1+1=3", "1+2=3=4", "1+2=4ns", "1+2=4 if enabled",
                      "1<<2==5 if enabled", "1_0_ + 2=1", "val+2=3", "4.5+2=5", "1e4+2=9",
                      "1**2=6", "1+1=4//误", "- 1+2=4", "1+2=4 这是错的", "1 + 2 ≈ 9",
                      "1 & 1 << 3 == 2", "0x0-1=0xff", "1+(3)4=1", "1 << -1 = 0",
                      "1<<__import__('sys')=9", "0xff+1=0，按 8 位回绕", "1 << 2 = 3，作为示例"):
            with self.subTest(claim=claim):
                self.assertEqual(check("计算后的值为 " + claim)["checked"], 0)

    def test_context_and_markdown(self):
        for qualifier in ("可能", "若", "假设", "预计", "未确认", "并非", "如果", "不是", "反例",
                          "错误示例", "只要", "错误：", "如", "要是", "推断", "打个比方，假如", "if ", "example "):
            with self.subTest(qualifier=qualifier):
                self.assertEqual(check(qualifier + "计算后的值为 1<<2=3")["checked"], 0)
        for wrapper in ("> {}", "    {}", "```sv\n{}\n```", "~~~\n{}\n~~~", "示例：\n{}",
                        "假设：\n{}\n", "### 错误示例\n{}", "`{}", "{}，结论不对", "{}？"):
            with self.subTest(wrapper=wrapper):
                self.assertEqual(check(wrapper.format("当前值为 32+2=66"))["checked"], 0)

    def test_bitmap_post_state_and_whole_zero(self):
        text = ("忙位图从 0x9 → 0x8，bit 3 已被清零。"
                "busy=0x8，位图已经清零。"
                "沿后 busy_mask=0x8，bit 0 置位。"
                "位图更新后为 0x0，位图已清零。"
                "当前位图为 0x8，bit 3 已置位。")
        out = check(text)
        self.assertEqual((out["checked"], out["matched"]), (5, 2))
        self.assertEqual([(i.get("bit"), i["actual"], i["claimed"]) for i in out["issues"]],
                         [(3, 1, 0), (None, "0x8", 0), (0, 0, 1)])
        for detail in (table("L3", 9, "busy=0x8，bit3已清零"), "日志 L3: busy=0x8，bit3已清零"):
            issue, = check(detail)["issues"]
            self.assertEqual((issue["kind"], issue["actual"], issue["claimed"]), ("bitmap", 1, 0))
        for text in ("若位图从 0x9 → 0x8，bit 3 已清零", "写入 0x8 清零 bit 3",
                     "原值 0x8，下一拍 bit 3 清零", "用掩码 0x8，bit 3 清零", "busy=0x8，done=0，bit3已清零",
                     "忙位图从 0x9 → 0x8，bit 3 尚未清零", "当前位图 0x8，bit3 已清零？",
                     "沿后 0x4，bit 256 已置位", "当前 0x8，bit 3 可能清零", "当前 0x8，bit 3=0'b1"):
            with self.subTest(text=text):
                self.assertEqual(check(text)["checked"], 0)

    def test_anchored_time_range(self):
        for refs, time, label in (("L3-L5", "9-17", "时间(ns)"), ("3至5", "9000~17000", "时刻(ps)"),
                                  ("L3→L5", "9 ns → 17 ns", "时间"), ("3–5", "9～17ns", "时刻")):
            with self.subTest(refs=refs):
                draft = table(refs, time, label=label)
                out = check(draft, ROWS)
                issue, = out["issues"]
                self.assertEqual((issue["line"], issue["column"]), (3, draft.splitlines()[2].index(time) + 1))
                self.assertEqual((issue["kind"], issue["log_lines"], issue["actual"]), ("range_end", [5], "15ns"))
                self.assertEqual(check(draft.replace("17", "15"), ROWS)["matched"], 1)
        precise = "12345678901234567890123456789.000000000000000001"
        out = check(table("3-4", "9-" + precise), [row(3, 9), row(4, precise[:-1] + "2")])
        self.assertEqual(out["status"], "contradicted")

    def test_range_gaps_ambiguous_and_untrusted_rows(self):
        draft = table("3-5", "9-17")
        for rows in ([], ROWS[:2], ROWS[::2], ROWS + ROWS[-1:], ROWS[:2] + [row(5, 15, unit="ps")],
                     [row(3, 9), row(4, 8), row(5, 12)], ROWS[:2] + [dict(ROWS[2], weak_time_field="t")],
                     ROWS[:2] + [dict(ROWS[2], clipped=True)], ROWS[:2] + [dict(ROWS[2], unterminated=True)]):
            self.assertEqual(check(draft, rows)["checked"], 0)
        for ref, time in (("3", "9-17"), ("3/5/4", "9-17"), ("3-6", "9-17"), ("5-3", "9-17"),
                          ("3-5", "9-17ns?"), ("3-5", "9-17ps"), ("3-5", "9-17-20"),
                          ("3-5", "8-17"), ("3-5", "9-约17"), ("3-5", "9~17 或 19")):
            with self.subTest(ref=ref, time=time):
                self.assertEqual(check(table(ref, time), ROWS)["checked"], 0)
        self.assertEqual(check(table("3-5", "9-17", "假设"), ROWS)["checked"], 0)

    def test_noncontiguous_ordered_physical_citations(self):
        rows = [row(n, 5000 + 200 * n, unit="ps") for n in (1, 2, 5, 7, 9)]
        for separator in ("…", "–", "...", "→"):
            draft = table("1/2/5/7/9", f"5200{separator}6600", label="时间(ps)")
            out = check(draft, rows)
            issue, = out["issues"]
            self.assertEqual((issue["log_lines"], issue["actual"], issue["claimed"]),
                             ([9], "6800ps", "6600ps"))
            self.assertEqual(check(draft.replace("6600", "6800"), rows)["matched"], 1)
            self.assertEqual(check(draft.replace("时间(ps)", "时间"), rows)["checked"], 0)
            self.assertEqual(check(draft, rows[:2] + rows[3:])["checked"], 0)

    def test_independent_claims_preserve_table_structure(self):
        draft = (
            "| 行号 | 时间(ns) | 事件 |\n"
            "|---|---|---|\n"
            "| L3 | 9 | 示例：累计 4 + 5 = 99 |\n"
            "| L3 | 9 | E data=0x1：32+2=66 ≥ size 进位，base += **错误 pitch** |\n"
            "| 3/4/5 | 9…19 | 记录为 0x12，应为 0x52 |\n"
            "| 3/4/5 | 9–17 | 假设时间有误，应为 0x52 |\n"
            "| L4 | 9 | E data=0x1：32+2=66 ≥ size 进位，结论错误 |\n"
            "| 3/4/5 | 9–15 | 记录为 0x12，应为 0x52 |\n"
        )
        out = check(draft, ROWS)
        self.assertEqual((out["checked"], out["matched"]), (3, 1))
        self.assertEqual({(i["kind"], i["line"]) for i in out["issues"]},
                         {("arithmetic", 4), ("range_end", 5)})
        # Optional outer separators must never be interpreted as bitwise OR.
        compact = "行号|时间(ns)|事件\n---|---|---\n3|9|32+2=34 ≥ size"
        self.assertEqual(check(compact, ROWS)["matched"], 1)

    def test_multi_field_event_prefix(self):
        event = ("READ offset=7 next_addr=0x000000BB_00000000：16+4=24 ≥ total_bytes 进帧，"
                 "address += **错误 stride**")
        for draft in (table("L3", 9, event), f"| L3 | 9 | {event} |"):
            issue, = check(draft, ROWS)["issues"]
            self.assertEqual((issue["kind"], issue["actual"], issue["claimed"]), ("arithmetic", "20", "24"))
            self.assertEqual(check(draft.replace("=24", "=20"), ROWS)["matched"], 1)
            self.assertEqual(check(draft.replace("READ", "反例：READ"), ROWS)["checked"], 0)

    def test_literal_grouping_in_packed_fields(self):
        claims = ["日志 L3 采样到 `payload=" + SHORT + "`", "L3: WRITE payload=" + SHORT,
                  "第 3 行，沿后 payload=" + SHORT, table("L3", "9", "打包结果为 payload=" + SHORT)]
        for draft in claims:
            with self.subTest(draft=draft):
                out = check(draft, ROWS)
                issue, = out["issues"]
                self.assertEqual((issue["kind"], issue["field"], issue["log_lines"]), ("field", "payload", [3]))
                self.assertEqual((issue["actual"], issue["claimed"]), (PACKED, SHORT))
                self.assertEqual(issue["xor_hex"], hex(int(PACKED, 16) ^ int(SHORT, 16)))
                good = draft.replace(SHORT, "0x1_0001_2222_0000_0000")
                self.assertEqual(check(good, ROWS)["matched"], 1)
        for text in ("L3 期望 payload=0x1", "第 3 行，假设 payload=0x1", "L3: 沿前 payload=0x1",
                     "L3: payload=0x1 -> 0x2", "L3: payload=0x1，payload=0x2", "L3: PAYLOAD=0x1",
                     "L3: payload=0x1…0", "L3: payload=0x1...0", "L3: payload=0x1 + 2",
                     "L3: payload=0x1__2", "L3：payload=0x0，L4：payload=0x1", "L3payload=0x1",
                     "L3-L5: payload=0x1", "L4、L3: payload=0x1", "L4 中 L3，payload=0x1"):
            with self.subTest(text=text):
                self.assertEqual(check(text, ROWS)["checked"], 0)
        for rows in ([], [row(3, 9, "X")], ROWS + ROWS[:1], [dict(ROWS[0], clipped=True)]):
            self.assertEqual(check(claims[0], rows)["checked"], 0)

    def test_wide_values_and_budget(self):
        rng = random.Random(5289)
        for i in range(0, 256, 7):
            word = rng.getrandbits(256)
            text = f"L3: payload={hex(word ^ (1 << i))}"
            issue, = check(text, [row(3, 9, str(word))])["issues"]
            self.assertEqual(issue["xor_hex"], hex(1 << i))
        for draft in ("", " ", None, False, "a" * 4097):
            with self.assertRaises(ValueError):
                check(draft)
        for draft in ("当前值为 " + "(" * 600 + "1<<1=3", "当前值为 1<<" + "9" * 4000 + "=0"):
            self.assertEqual(check(draft)["checked"], 0)
        out = check("这里 1+2=9。" * 400 + "沿后 0x8，bit3已清零。")
        self.assertEqual({item["kind"] for item in out["issues"]}, {"arithmetic", "bitmap"})
        self.assertEqual(len(out["issues"]) + out["omitted_issues"], 401)
        self.assertLessEqual(len(json.dumps(out)), 2048)
