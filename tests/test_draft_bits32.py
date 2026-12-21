"""Unsigned draft formulas and supplied register slices, independent of log contents."""

import json
import random
import unittest

from draft_bits import review, validate


class DraftBits(unittest.TestCase):
    def test_chinese_prose_and_text_blocks(self):
        draft = (
            "因此 **（6 << 7） | 2 ＝ 0x62**。\n"
            "错误位图应为 `(6 << 7) | 2 = 0x302`。\n"
            "```text\n"
            "    value = (6 << 7) | 2 = 0x62\n"
            "```\n"
            "| 说明 | 计算 |\n"
            "| -- | -- |\n"
            "| 字段 | `0xf0 >> 4 | 0x10 = 0x1f` |\n"
            "| 掩码 | 0x10 \\| 0x11 = 0x11 |\n"
        )
        out = review(draft)
        self.assertEqual(out["status"], "contradicted")
        self.assertEqual((out["checked"], out["matched"]), (5, 3))
        self.assertEqual(
            [(i["line"], i["kind"], i["actual"], i["claimed"]) for i in out["issues"]],
            [(1, "bitwise", "0x302", "0x62"), (4, "bitwise", "0x302", "0x62")],
        )

    def test_masks_shifts_and_precedence(self):
        for text in (
            "0xFF & ((1 << 3) - 1) = 7", "掩码 0b1100 ^ 0b1010 等于 6",
            "1 | 4 ^ 3 & 1 << 1 = 7", "16 >> 2 >> 1 = 2", "1 << 1 + 2 * 3 = 128",
            "1 << 255 = " + hex(1 << 255), "0x1_01 >> 4 == 0x10", "0b1_1 & 0 = 0",
            "结果：(0x8002 >> 8) & 0xFF 为 128", "0x01 << 0 = 1",
            "result = 0x10 | 2 = 0x12", "计算结果 = 0x10 | 2 = 0x12",
            "((0x62 >> 4) & 0xf) == 6",
        ):
            with self.subTest(text=text):
                self.assertEqual(review(text)["matched"], 1)

    def test_inclusive_slices_and_same_name_only(self):
        draft = (
            "寄存器 0x62 的字段 [6:4] 为 6。0x302[10:7] = 0x6。"
            "寄存器 STATUS = 0x62，STATUS[6:4] = 7；0x62 的 [1] = 1。"
            "STATUS=0x62，status[6:4]=0。A=0x62，B[6:4]=0。"
            "A=0x62，B=0x1，A[6:4]=0。A=0x62。A[6:4]=0。"
            "0x62 bits[7:0] = 98。((1 << 8) | 0x2)[8:1] = 129。"
        )
        out = review(draft)
        self.assertEqual((out["checked"], out["matched"]), (6, 5))
        self.assertEqual(out["issues"][0]["kind"], "register_field")
        self.assertEqual(out["issues"][0]["actual"], "0x6")
        self.assertIn("STATUS = 0x62", out["issues"][0]["quote"])

    def test_explicit_claims(self):
        wide = (1 << 256) - 1
        fields = [
            dict(value=hex(wide), hi=255, lo=0, expected=str(wide)),
            dict(value=bin(wide), hi=255, lo=255, expected=1),
            dict(value="0xFE", hi=0, lo=0, expected="0b0"),
            dict(value=98, hi=6, lo=4, expected=14),
        ]
        out = review(fields=fields)
        self.assertEqual(out["status"], "contradicted")
        self.assertEqual((out["checked"], out["matched"]), (4, 3))
        self.assertEqual(out["issues"], [
            dict(kind="register_field", field_index=4, hi=6, lo=4, actual="0x6", claimed="0xe")
        ])
        self.assertEqual(review(fields=fields[:3])["status"], "consistent_on_checked_claims")
        self.assertEqual(review("1 | 4 = 6", fields)["checked"], 5)

    def test_invalid_fields(self):
        good = dict(value="0x1", hi=1, lo=0, expected=1)
        for fields in (None, 0, False, {}, [], [good] * 9, [None], [1], [{}], [dict(good, x=1)]):
            with self.assertRaises(ValueError):
                validate(fields)
        for key in good:
            bad = (None, True, -1, 2.5, [], {})
            if key in ("lo", "hi"):
                bad += ("0", 256)
            else:
                bad += ("0x?", "0X", "0b2", "8'h4", 1 << 53, str(1 << 256), "0" * 259)
            for value in bad:
                with self.assertRaises(ValueError):
                    review(fields=[dict(good, **{key: value})])
        with self.assertRaises(ValueError):
            review(fields=[dict(good, lo=2)])

    def test_abstain_on_ambiguous_or_unsafe_input(self):
        for text in (
            "假如 1 << 2 = 3", "并非 1 << 2 = 3", "若条件成立，1 << 2 = 3",
            "A=0x1，A=0x2，A[0]=1", "A=0x1 → A[0]=0", "1|2=1，结论是错的",
            "sum0x1 & 4 = 1", "result0x1 << 2 = 8",
            "1 << 2 = 3，不成立", "1 << 2 = 3？", "错误：1 << 2 = 3", "1 << 2 = 3 is false",
            "8 位截断，0xff << 1 = 254", "8'hff << 1 = 0", "0bxx & 0b00 = 1",
            "1 & 2 == 0", "1 || 2 = 0", "0x10 && 1 = 0", "1 << 2 != 4", "1 << 2 >= 5",
            "(1 << 7) | (2 << 1) == 0",
            "1 << 2 = 3 = 2", "1 << 2 = 3ns", "~0x01 & 0xff = 1", "1 >>> 1 = 4",
            "word & 0xff = 4", "1 << (2 - 4) = 1", "1 << 256 = 0", "2 << 255 = 0",
            "0x01[4:6] = 0", "3[256:255]=7", "4[0][1]=1", "0x01[2 +: 3]=3",
            "(1 << 1)3 = 4", "1 << 1e3 = 0", "0x_1 << 2 = 3", "1 << 2 = 0_",
            "1 << __import__('os') = 0", "(6 << 7) | 2 = 0x62 /* wrong */",
            "```sv\n1 << 2 = 3\n```", "```\n1 << 2 = 3\n```", "```text\n1 << 2 = 3",
            "> 1 << 2 = 3", "    1 << 2 = 3", "- 1 << 2 = 3", "`1 << 2 = 3",
        ):
            with self.subTest(text=text):
                self.assertEqual(review(text)["status"], "inconclusive")

    def test_qualified_table_and_unary_minus(self):
        text = "| 错误示例 | 1<<2=3 |\n| 正确结果 | 1<<2=4 |"
        self.assertEqual(review(text)["checked"], 1)
        self.assertEqual(review(text)["matched"], 1)
        self.assertEqual(review("|错误位图|1<<2=3|")["status"], "contradicted")
        self.assertFalse(review("```text\n- (1 << 2) + 4 = 0\n```")["checked"])

    def test_randomized_against_bit_strings(self):
        generator = random.Random(5287)
        for _ in range(100):
            value = generator.getrandbits(256)
            lo = generator.randrange(256)
            hi = generator.randrange(lo, 256)
            bits = f"{value:0256b}"
            expected = int(bits[255-hi:256-lo], 2)
            mask = (1 << (hi - lo + 1)) - 1
            draft = (f"{hex(value)}[{hi}:{lo}]={expected}。"
                     f"(0x{value:x} >> {lo}) & {mask}={expected ^ 1}")
            out = review(draft)
            self.assertEqual((out["checked"], out["matched"]), (2, 1))
            self.assertEqual(out["issues"][0]["actual"], hex(expected))

    def test_bounds(self):
        for draft in ("", None, False, [], "1" * 4097):
            with self.assertRaises(ValueError):
                review(draft)
        for draft in ("(" * 4080 + "1<<1=3", "1<<" + "9" * 4090 + "=0", "1" + "|2" * 2046 + "=0"):
            self.assertEqual(review(draft)["status"], "inconclusive")
        out = review("1|2=1。" * 680 + "0xff[7:0]=0。")
        self.assertEqual(out["checked"], 681)
        self.assertEqual(len(out["issues"]) + out["omitted_issues"], out["checked"])
        self.assertEqual({item["kind"] for item in out["issues"]}, {"bitwise", "register_field"})
        self.assertLessEqual(len(json.dumps(out)), 1800)
