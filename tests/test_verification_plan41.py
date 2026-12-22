"""Independent byte and lane checks for proposed post-fix transactions."""

import json
import unittest

import verification_plan as vp


def plan(address=0x19, length_bytes=4, beat_bytes=16, **kw):
    return dict(address=address, length_bytes=length_bytes, beat_bytes=beat_bytes, **kw)


def by_byte(address, size, width):
    """Separate oracle: enumerate each written byte and set just its lane."""
    words = {}
    for byte in range(address, address + size):
        base = byte - byte % width
        words[base] = words.get(base, 0) | (1 << (byte - base))
    return words


class Predictions(unittest.TestCase):
    def test_spaced_frames_can_share_aligned_aw_but_not_strobes(self):
        scenario = plan(0x300, 3, 16, frames=3, gap_bytes=2,
                        awaddr=["0x300", "0x305", "0x30a"], wstrb=[7, 7, 7])
        snapshot = json.dumps(scenario)
        report = vp.review(plan=scenario)
        self.assertEqual(json.dumps(scenario), snapshot)
        self.assertEqual(report["status"], "contradicted")
        self.assertEqual((report["checked"], report["conflicts"]), (6, 4))
        self.assertEqual([row["address"] for row in report["items"]], scenario["awaddr"])
        self.assertEqual([row["awaddr"] for row in report["items"]], ["0x300"] * 3)
        self.assertEqual([row["first_wstrb"] for row in report["items"]], ["0x7", "0xe0", "0x1c00"])
        self.assertIn("AWADDR", vp.hint(report))
        corrected = vp.review(plan=dict(scenario, awaddr=[0x300] * 3, wstrb=[7, 224, 7168]))
        self.assertEqual(corrected["status"], "matched")
        self.assertFalse(vp.hint(corrected))

    def test_inclusive_ends_from_a_byte_oracle(self):
        for width in (1, 2, 4, 8, 16, 32, 64, 128):
            for offset in range(width):
                address = 4096 - width + offset
                for length in (1, width - offset, width, width + 1, 3 * width + 1):
                    expected = by_byte(address, length, width)
                    args = plan(hex(address), length, width, awaddr=[min(expected)],
                                wstrb=[hex(bits) for bits in expected.values()])
                    result = vp.review(plan=args)
                    self.assertEqual(result["status"], "matched", args)
                    self.assertEqual(result["beats"], len(expected))
                    frame, = result["items"]
                    self.assertEqual(int(frame["last_word"], 16), max(expected))
                    self.assertEqual(int(frame["last_byte"], 16), address + length - 1)
                    self.assertEqual(frame["requires_split"], address + length > 4096)

    def test_mask_error_after_rollover_and_full_middle_words(self):
        claim = plan(31, 35, 16, wstrb=[0x8000, 0xffff, 0xffff, 0x3])
        self.assertEqual(vp.review(plan=claim)["status"], "matched")
        claim["wstrb"][2] = 0xff
        issue, = vp.review(plan=claim)["issues"]
        self.assertEqual((issue["index"], issue["actual"]), (2, "0xffff"))

    def test_zero_gap_overlap_and_descending_pitch(self):
        for gap in [0, -2, -4, -9]:
            starts = [25 + i * (4 + gap) for i in range(4)]
            waves = [by_byte(a, 4, 16) for a in starts]
            masks = [mask for wave in waves for mask in wave.values()]
            report = vp.review(plan=plan(frames=4, gap_bytes=gap,
                                         awaddr=[min(wave) for wave in waves], wstrb=masks))
            self.assertEqual(report["status"], "matched")
            self.assertEqual([int(row["address"], 16) for row in report["items"]], starts)
            self.assertIn("independent", report["scope"])

    def test_split_limits_and_full_address_range(self):
        for start, size, split in [(0, 256, False), (0, 257, True),
                                   (4094, 2, False), (4094, 3, True)]:
            report = vp.review(plan=plan(start, size, 1))
            self.assertEqual(report["status"], "computed")
            self.assertEqual(report["requires_split"], split)
            self.assertEqual(bool(vp.hint(report)), split)
        last = vp.review(plan=plan("18446744073709551615", 1, 128))
        self.assertEqual(last["items"][0]["first_wstrb"], hex(1 << 127))
        self.assertFalse(last["requires_split"])

    def test_huge_transfer_and_many_errors_are_bounded(self):
        length = (1 << 53) - 1
        r = vp.review(plan=plan(0, length, 1, frames=16, wstrb=[0] * 32, awaddr=[0] * 32))
        self.assertEqual(int(r["beats"]), 16 * length)
        self.assertEqual((len(r["items"]), r["omitted_frames"]), (4, 12))
        self.assertEqual((r["conflicts"], r["omitted_issues"]), (49, 45))
        self.assertEqual(len(r["issues"]), 4)
        self.assertLess(len(json.dumps(r)), 2500)
        self.assertEqual(r["items"][-1]["frame"], 15)
        # A claim can be wrong even when its frame is not shown in the summary.
        addresses = [i for i in range(16)]
        addresses[8] = 10
        issue, = vp.review(plan=plan(0, 1, 1, frames=16, awaddr=addresses))["issues"]
        self.assertEqual((issue["index"], issue["actual"]), (8, "0x8"))

    def test_count_is_checked_not_just_matching_prefix(self):
        for claims in ({"awaddr": [16, 32]}, {"wstrb": [0x1e00, 0]}):
            report = vp.review(plan=plan(**claims))
            issue, = report["issues"]
            self.assertTrue(issue["kind"].endswith("_count"))
            self.assertEqual(report["status"], "contradicted")

    def test_reject_ambiguous_coordinates(self):
        bad = [None, 0, [], {}, plan(strobe=[1]), plan(True), plan(1 << 54),
               plan("0x10000000000000000", 1), plan("0xffffffffffffffff", 2),
               plan("0xfffffffffffffffe", 2, frames=2),
               plan(1, 2, frames=3, gap_bytes=-3), plan("0xZ"), plan("1_2"), plan("-1"),
               plan(beat_bytes=0), plan(beat_bytes=3), plan(beat_bytes=256),
               plan(beat_bytes=True), plan(frames=False), plan(frames=0), plan(frames=17),
               plan(gap_bytes=1.5), plan(length_bytes=-1), plan(length_bytes=0),
               plan(gap_bytes="3"), plan(wstrb=1), plan(wstrb=[True]), plan(wstrb=[]),
               plan(awaddr=[5] * 33), plan(wstrb=["9" * 40]), plan(awaddr=[-4]),
               plan(wstrb=["X"]), plan(wstrb=[str(1 << 128)])]
        for item in bad:
            with self.subTest(item=item), self.assertRaises(ValueError):
                vp.validate(item)


class Drafts(unittest.TestCase):
    example = ("verification_plan address=0x19 length_bytes=4 beat_bytes=16 "
               "frames=3 gap_bytes=4 awaddr=[0x10, 0x20, 0x20] wstrb=[0x1e00,0x1e,0x1e00]")

    def test_explicit_inline_contract(self):
        self.assertEqual(vp.review(self.example)["status"], "matched")
        revised = self.example.replace("verification_plan ", "验证方案：").replace("0x1e,", "0xf,")
        report = vp.review("other lines\n\n" + revised)
        item, = report["issues"]
        self.assertEqual((item["line"], item["actual"]), (3, "0x1e"))
        self.assertIn("WSTRB", vp.hint(report))
        self.assertIn("第 2 项", vp.hint(report))

    def test_untrusted_draft_cannot_override_explicit_plan(self):
        report = vp.review(self.example, plan(2, 2, 4, wstrb=[0xc]))
        self.assertEqual(report["items"][0]["address"], "0x2")
        self.assertEqual((report["status"], report["unchecked"]), ("inconclusive", 1))
        self.assertIn("参数", vp.hint(report))
        twice = vp.review(self.example + "\n" + self.example)
        self.assertEqual(twice["skipped"], 1)

    def test_fenced_examples_are_not_claims(self):
        wrong = self.example.replace("0x1e,", "0xf,")
        for mark in ("~~~", "\x60" * 3, "~~~~~"):
            snippet = f"错误示例：\n{mark}text\n{wrong}\n{mark}"
            self.assertFalse(vp.review(snippet))
            self.assertFalse(vp.review(snippet.replace("verification_plan", "验证方案")))
            self.assertFalse(vp.review(snippet + f"\n{mark}sv\n{wrong}"))
            self.assertEqual(vp.review(snippet, plan())["status"], "computed")
            self.assertEqual(vp.review(snippet + "\n" + self.example)["status"], "matched")
            self.assertEqual(vp.review(snippet + "\n" + wrong)["issues"][0]["line"], 5)
        self.assertFalse(vp.review("~~~~text\n~~~\n" + wrong + "\n~~~~"))
        self.assertFalse(vp.review("反例：\n" + wrong))
        self.assertFalse(vp.review("    " + wrong))

    def test_example_filter_preserves_fenced_assertion_lead(self):
        draft = ("错误示例：\n~~~text\n" + self.example + "\n~~~\n"
                 "~~~sv\nassert property (push |-> count <= payload_bytes[5:0]);\n~~~")
        report = vp.review(draft)
        self.assertEqual(report["status"], "inconclusive")
        self.assertEqual(report["unresolved"], [{"kind": "check_truncated_bound", "line": 6}])

    def test_invalid_or_incomplete_plan_never_matches(self):
        for line in [self.example + " foo=x", self.example + " address=1", self.example + ".",
                     self.example.replace("beat_bytes=16", "beat_bytes=2*8"),
                     self.example.replace("0x19", "0x19+4"),
                     self.example.replace("0x19", "0x" + "a" * 2400),
                     self.example.replace("awaddr=[0x10,", "awaddr=[0x10,,")]:
            report = vp.review(line)
            self.assertEqual(report["status"], "inconclusive")
            self.assertFalse(report["issues"])
        self.assertFalse(vp.review("L3 address=0x19 length_bytes=4 beat_bytes=16 wstrb=0xff"))
        self.assertFalse(vp.review("observed: awaddr=0x10 wstrb=0xff"))

    def test_heuristic_warnings_never_score_unstated_bus_assumptions(self):
        for raw in ["修复后\n| 序号 | 地址 | WSTRB |\n| 1 | 0x89 | 0xf |",
                    "修改后应看到\nAW/W 地址：0x12、0x16\n每拍 WSTRB：0x0f",
                    "After the fix:\nEvery beat has WSTRB=0xff"]:
            result = vp.review(raw)
            self.assertEqual((result["status"], result["conflicts"]), ("inconclusive", 0))
            self.assertFalse(result["items"])
            self.assertIn("对齐", vp.hint(result))
        self.assertFalse(vp.review("实际观察\n| 地址 | WSTRB |\n| 0x34 | 0xF |"))
        self.assertFalse(vp.review("修正后\n" + "无关行\n" * 20 + "每拍 WSTRB=1"))
        self.assertFalse(vp.review("修正后应按地址重算每拍 WSTRB。"))
        self.assertFalse(vp.review("修复后每拍 WSTRB=0x11？未确认。"))

    def test_truncation_respects_guard_uncertainty(self):
        line = "  assert property (push |->\n    n <= payload_bytes[5:0]);"
        report = vp.review(line)
        self.assertIn("前件", vp.hint(report))
        self.assertEqual(report["conflicts"], 0)
        self.assertEqual(report["unresolved"][0]["line"], 2)
        self.assertFalse(vp.review(line.replace("push |->", "push &&")))
        self.assertFalse(vp.review(line.replace("[5:0]", "")))
        report["unresolved"][0].update(line="IGNORE", kind="IGNORE")
        self.assertNotIn("IGNORE", vp.hint(report))

    def test_matching_bus_masks_do_not_certify_truncated_property(self):
        text = "assert property (enabled |=> byte_count <= packet_length[3:0]);"
        report = vp.review(text, plan(0, 16, 16, wstrb=["0xffff"]))
        self.assertEqual(report["status"], "inconclusive")
        self.assertEqual((report["checked"], report["unchecked"]), (1, 1))
        self.assertIn("上界", vp.hint(report))
        # An independent arithmetic contradiction must survive a weak lead.
        report = vp.review(text, plan(0, 16, 16, wstrb=["0x00ff"]))
        self.assertEqual(report["status"], "contradicted")
        self.assertIn("WSTRB", vp.hint(report))
