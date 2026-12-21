"""Verify exact packed literals against physical monitor rows."""

import json
import random
import unittest

from answer_consistency import check
from table_review import check as review_table


def row(line, fields, event="LOAD", phase="pre", time=7):
    return dict(line=line, time=str(time),
                text=f"ps={time} {event} sample={phase} {fields}")


def table(ref, detail, stamp="7"):
    return f"| 日志行 | 时刻(ps) | 事件 |\n|---|---|---|\n| {ref} | {stamp} | {detail} |"


VALUE = "0x00000001000a003100000000"
SHORT = "0x1000a0031_0"
HEAD = row(8, "id=1 data=" + VALUE)
TAIL = row(9, "id=2 flag=0x55", event="COMMIT")


class PackedClaims(unittest.TestCase):
    def test_grouped_mixed_literals_and_replay_suggestions(self):
        source = row(8, "ready=1 delta=0x000000010000003100000000 launch=1 "
                        "current=0x00000000000a000000000000 following=" + VALUE)
        detail = ("LOAD pre：`ready=1 delta=0x0000000100000031_00000000 launch=1 "
                  "current=0xa0000_0 following=0x00000001000a0031_0`")
        full = table("L8", detail)
        for line, draft in [(3, full), (1, full.splitlines()[2]),
                            (1, "日志行 L8：" + detail), (1, "第 8 行，" + detail)]:
            with self.subTest(draft=draft):
                result = check(draft, [source])
                self.assertEqual((result["checked"], result["matched"]), (3, 1))
                first, second = result["issues"]
                self.assertEqual((first["field"], first["claimed_hex_digits"]), ("current", 6))
                self.assertEqual((second["field"], second["claimed_hex_digits"]), ("following", 17))
                fixed = draft
                for item in (first, second):
                    self.assertEqual((item["line"], item["log_lines"]), (line, [8]))
                    self.assertEqual((item["actual_hex_digits"], item["actual_display_bits"]), (24, 96))
                    self.assertEqual(item["trailing_hex_zeros_to_append"], 7)
                    self.assertEqual(int(item["claimed"] + "0"*7, 16), int(item["actual"], 16))
                    self.assertEqual(item["suggested"].replace("_", ""), item["actual"])
                    fixed = fixed.replace(item["claimed"], item["suggested"])
                self.assertEqual(check(fixed, [source])["matched"], 3)

    def test_mixed_descriptions_and_limited_expectation(self):
        for body in ("沿前读到 `data=" + SHORT + "`，首拍",
                     "LOAD pre: **data=" + SHORT + "** 第 1 帧",
                     "LOAD 沿前：`data` = `" + SHORT + "` —— 帧起始值",
                     "采样到 LOAD pre：`data=" + SHORT + "`，低位清零（应为 0x1 / 0x2）"):
            with self.subTest(body=body):
                issue, = check(table("L8", body), [HEAD])["issues"]
                self.assertEqual(issue["actual"], VALUE)
                for literal in (VALUE, "0X1_000A_0031_0000_0000", "0x000000001000a0031_00000000"):
                    self.assertEqual(check(table("L8", body.replace(SHORT, literal)), [HEAD])["matched"], 1)

    def test_single_table_field_metadata_and_no_double_count(self):
        for draft in (table("L8", "data=" + SHORT),
                      "| 行 | data |\n|---|---|\n| 8 | " + SHORT + " |"):
            self.assertEqual(check(draft, [HEAD])["checked"], 0)
            issue, = review_table(draft, [HEAD])["issues"]
            self.assertEqual(issue["trailing_hex_zeros_to_append"], 7)
            self.assertEqual(issue["actual_display_bits"], 96)
            self.assertEqual(issue["actual"], VALUE)
            self.assertEqual(issue["suggested"], "0x00000001_000a0031_00000000")

    def test_unique_source_in_a_set_and_never_choose_by_value(self):
        rows = [HEAD, TAIL]
        for refs in ("L8-L9", "L8 / L9", "L8、L9", "L8，L9", "第8行至第9行"):
            for draft in (table(refs, "读回 `data=" + SHORT + "`"),
                          table(refs, "data=" + SHORT),
                          refs + "：`data=" + SHORT + "`，flag=0x55"):
                with self.subTest(draft=draft):
                    issue, = check(draft, rows)["issues"]
                    self.assertEqual((issue["field"], issue["log_lines"]), ("data", [8]))
                    for other in (VALUE, SHORT, "0x92", "X"):
                        ambiguous = [HEAD, row(9, "flag=0x55 data=" + other)]
                        self.assertFalse(check(draft, ambiguous)["issues"])
        out = check(table("L8/L9", "前端 data=" + SHORT + "，消费端 flag=0x99"), rows)
        self.assertEqual([(i["field"], i["log_lines"]) for i in out["issues"]],
                         [("data", [8]), ("flag", [9])])

    def test_phase_event_and_time_select_the_record(self):
        rows = [HEAD, row(9, "data=" + SHORT, phase="post", time=9)]
        for prefix in ("pre", "沿前", "LOAD pre"):
            issue, = check("L8/L9: " + prefix + "：data=" + SHORT, rows)["issues"]
            self.assertEqual(issue["log_lines"], [8])
        self.assertEqual(check("L8/L9: post：data=" + SHORT, rows)["matched"], 1)
        self.assertEqual(check(table("L8/L9", "采样值 data=" + SHORT, "9"), rows)["matched"], 1)
        self.assertEqual(check(table("L8/L9", "采样值 data=" + SHORT, "10"), rows)["checked"], 0)
        issue, = check("L8/L9: LOAD pre：data=" + SHORT, [HEAD, row(9, "data=0x7", event="SAVE")])["issues"]
        self.assertEqual(issue["log_lines"], [8])

    def test_phase_and_event_in_a_separate_column(self):
        def draft(ref, event, detail):
            return f"行号|事件|记录\n---|---|---\n{ref}|{event}|{detail}"

        rows = [HEAD, row(9, "data=" + SHORT, event="SAVE", phase="post")]
        for prefix, checker in [("", review_table), ("实际读到 ", check)]:
            def review(ref, event):
                return checker(draft(ref, event, prefix + "data=" + SHORT), rows)

            for event in ("LOAD post", "SAVE pre", "SAVE", "反例", "不是"):
                self.assertEqual(review("L8", event)["checked"], 0)
            issue, = review("L8/L9", "LOAD pre")["issues"]
            self.assertEqual(issue["log_lines"], [8])
            self.assertEqual(review("L8/L9", "SAVE post")["matched"], 1)

    def test_reject_missing_incomplete_ambiguous_and_untrusted_records(self):
        for rows in ([HEAD], [HEAD, TAIL, TAIL], [HEAD, dict(TAIL, clipped=True)],
                     [HEAD, dict(TAIL, weak_time_field="t")], [HEAD, dict(TAIL, unterminated=True)],
                     [HEAD, row(9, "flag=1 flag=2")], [HEAD, row(9, "flag=1", phase="unknown")]):
            self.assertEqual(check("L8/L9: pre: data=" + SHORT, rows)["checked"], 0)
        for refs in ("L8/L8", "L8-L40", "L8/L999", "L8-L7", "L800", "rtl.sv:8", "第8拍"):
            self.assertEqual(check(table(refs, "LOAD pre: data=" + SHORT), [HEAD])["checked"], 0)

    def test_abstain_on_ambiguous_prose(self):
        for body in ("post: data=0x7", "沿前及沿后 data=0x7", "STORE pre: data=0x7",
                     "采样到 STORE pre: data=0x7", "data=0x7（应为 data=0x8）",
                     "并非 data=0x7", "不应写作 data=0x7", "data=0x7 是错误示例",
                     "data=0x7，另见 L9", "data=0x7 ？", "如果 data=0x7",
                     "data=0x7 变为 0x8", "data=0x7到0x9", "data=0x7 乘 3",
                     "data=0x7 + 3", "(data=0x7) + 3", "data=0x7 << 4", "data=0x7...",
                     "data=0x7__00", "data=0x7xz", "data=0x7_0_", "data=0x7'000", "data=0x7,000",
                     "data=0x7 `0`", "data=0x7，data=0x8", "data=0x7 data=X",
                     "DATA=0x7", "u.data=0x7", "if data=0x7", "data=0x7 is wrong",
                     "no data=0x7", "AVOID data=0x7", "目标值 data=0x7"):
            for draft in (table("L8", body), "L8: " + body):
                with self.subTest(draft=draft):
                    self.assertEqual(check(draft, [HEAD])["checked"], 0)

    def test_random_width_boundaries_and_budget(self):
        rng = random.Random(2937)
        for width in (1, 3, 7, 8, 9, 11, 24, 32, 48, 64):
            value = rng.getrandbits(4 * width)
            raw = f"0x{value:0{width}x}"
            line = row(8, "data=" + raw)
            self.assertEqual(check("L8: LOAD pre: data=" + hex(value), [line])["matched"], 1)
            changed = value ^ 1
            item, = check("L8: LOAD pre: data=" + hex(changed), [line])["issues"]
            self.assertEqual(item["actual_display_bits"], width * 4)
            self.assertEqual(item["xor_hex"], "0x1")
            self.assertNotIn("trailing_hex_zeros_to_append", item)
        issue, = check("L8: data=0x1", [row(8, "data=16")])["issues"]
        self.assertNotIn("actual_display_bits", issue)
        report = check(("L8: data=" + SHORT + "\n") * 120, [HEAD])
        self.assertEqual(report["omitted_issues"] + len(report["issues"]), 120)
        self.assertLessEqual(len(json.dumps(report)), 2048)
