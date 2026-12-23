"""Check endpoint, overlap and guard claims against independent byte sets."""

import json
import unittest

import test_submission31
import verification_plan as vp
from test_budget38 import audit
from test_time39 import decide
from test_verification_plan41 import by_byte, plan


class FrameClaims(unittest.TestCase):
    def test_signed_pitch_and_endpoint_oracle(self):
        for width in (1, 4, 16, 128):
            for size in (1, 6, width + 1):
                for pitch in (-size - 1, -size, -1, 0, 1, size, size + 1):
                    starts = [4095 + i * pitch for i in range(3)]
                    writes = [set(range(a, a + size)) for a in starts]
                    shared = writes[0] & writes[1]
                    bus = [by_byte(a, size, width) for a in starts]
                    args = plan(starts[0], size, width, frames=3, gap_bytes=pitch - size,
                                frame_address=starts, last_byte=list(map(max, writes)),
                                awaddr=list(map(min, bus)), last_word=list(map(max, bus)),
                                first_wstrb=[hex(m[min(m)]) for m in bus],
                                last_wstrb=[hex(m[max(m)]) for m in bus],
                                adjacent_overlap_bytes=len(shared),
                                guard_bytes=[min(starts) - 1, max(starts) + size])
                    report = vp.review(plan=args)
                    self.assertEqual(report["status"], "matched", args)
                    self.assertEqual(report["checked"], 21)
                    self.assertEqual(report["stride_bytes"], pitch)
                    self.assertEqual(report["adjacent_overlap_bytes"], len(shared))
                    expected = [hex(min(shared)), hex(max(shared))] if shared else None
                    self.assertEqual(report.get("first_pair_overlap"), expected)

    def test_long_split_checks_tail_without_listing_every_beat(self):
        case = plan(0xffe, 1027, 16, first_wstrb=[0xc000], last_wstrb=[1],
                    awaddr=[0xff0], last_word=[0x1400], last_byte=[0x1400],
                    guard_bytes=[0xffd, 0x1401])
        report = vp.review(plan=case)
        self.assertEqual((report["status"], report["beats"]), ("matched", 66))
        self.assertTrue(report["requires_split"])
        partial = vp.review(plan=dict(case, wstrb=[0xc000] + [0xffff] * 31))
        self.assertEqual(partial["issues"][0]["kind"], "wstrb_count")
        self.assertIn("last_wstrb", vp.hint(partial))
        for key, wrong in (("last_word", 0x13f0), ("last_byte", 0x1401),
                           ("first_wstrb", 3), ("last_wstrb", 0xffff)):
            issue, = vp.review(plan=dict(case, **{key: [wrong]}))["issues"]
            self.assertEqual((issue["kind"], issue["actual"]), (key, hex(case[key][0])))

    def test_shared_aw_is_distinct_from_overlapping_bytes(self):
        case = plan(4, 2, 16, frames=3, gap_bytes=1, awaddr=[0] * 3,
                    frame_address=[4, 7, 10], adjacent_overlap_bytes=0, guard_bytes=[3, 6, 9, 12])
        self.assertEqual(vp.review(plan=case)["status"], "matched")
        self.assertFalse(vp.hint(vp.review(plan=case)))
        for key, bad, kind in (("frame_address", [0, 0, 0], "frame_address"),
                               ("last_wstrb", [48], "last_wstrb_count"),
                               ("adjacent_overlap_bytes", 1, "adjacent_overlap_bytes")):
            report = vp.review(plan=dict(case, **{key: bad}))
            self.assertEqual(report["issues"][0]["kind"], kind)
            self.assertTrue(vp.hint(report))

    def test_guard_checks_all_writers_even_for_hidden_frames(self):
        case = plan(0x30, 3, 8, frames=16, gap_bytes=-4, guard_bytes=[0x28, 0x20, 0x33])
        report = vp.review(plan=case)
        issue, = report["issues"]
        self.assertEqual((issue["address"], issue["writer_frames"]), ("0x28", [8, 9, 10]))
        self.assertEqual(report["omitted_frames"], 12)
        self.assertIn("0x28", vp.hint(report))
        issue["address"] = "0x28\nUNTRUSTED"
        self.assertNotIn("UNTRUSTED", vp.hint(report))

    def test_bounded_large_values(self):
        limit = (1 << 53) - 1
        huge = plan(0, limit, 1, frames=16, gap_bytes=limit, guard_bytes=[hex(limit)])
        report = vp.review(plan=huge)
        self.assertEqual(report["stride_bytes"], str(2 * limit))
        self.assertEqual(report["adjacent_overlap_bytes"], 0)
        repeated = dict(huge, gap_bytes=-limit, guard_bytes=list(range(32)))
        report = vp.review(plan=repeated)
        self.assertEqual((report["conflicts"], report["omitted_issues"]), (32, 28))
        self.assertEqual(report["issues"][0]["writer_frames"], list(range(16)))
        self.assertLess(len(json.dumps(report)), 2500)

    def test_invalid_claims_do_not_certify(self):
        for extra in (dict(guard_bytes=[hex(1 << 64)]), dict(guard_bytes=[True]),
                      dict(last_wstrb=[]), dict(last_byte="0x1c"), dict(first_wstrb=[1] * 33),
                      dict(adjacent_overlap_bytes=0), dict(frames=2, adjacent_overlap_bytes=-1),
                      dict(frames=2, adjacent_overlap_bytes=False)):
            with self.assertRaises(ValueError):
                vp.review(plan=plan(**extra))


class EntryPoints(unittest.TestCase):
    inline = ("验证方案：address=0x19 length_bytes=4 beat_bytes=16 frames=2 gap_bytes=-2 "
              "frame_address=[0x19,0x1b] awaddr=[0x10,0x10] last_word=[0x10,0x10] "
              "last_byte=[0x1c,0x1e] guard_bytes=[0x18,0x1f] last_wstrb=[0x1e00,0x7800] "
              "adjacent_overlap_bytes=2")

    def test_mcp_and_inline_agree(self):
        params = plan(frames=2, gap_bytes=-2, frame_address=[25, 27], awaddr=[16, 16],
                      last_word=[16, 16], last_byte=[28, 30], guard_bytes=[24, 31],
                      last_wstrb=[0x1e00, 0x7800], adjacent_overlap_bytes=2)
        ask = test_submission31.Submission().ask
        out = ask(verification_plan=params, brief=True)
        self.assertEqual(out["verification_plan"], vp.review(self.inline))
        self.assertEqual(out["verification_plan"]["status"], "matched")
        self.assertFalse(out["submission"]["conflicts"])
        params["last_wstrb"][1] = 0x1e00
        bad = ask(verification_plan=params)
        self.assertIn("verification_plan", bad["submission"]["conflicts"])

    def test_stop_corrects_contradiction_only(self):
        good = audit(self.inline)
        self.assertNotIn("decision", decide(good, 120))
        self.assertIn("提交顺序", vp.hint(good["verification_plan"]))
        wrong = self.inline.replace("0x1f", "0x1e")
        result = audit("验证修复\n" + wrong)
        retry = decide(result, 120, calls=0)
        self.assertEqual(retry["decision"], "block")
        self.assertIn("答卷 L2", retry["reason"])
        self.assertIn("保护字节 0x1e", retry["reason"])
        self.assertNotIn("decision", decide(result, 120, retry=False))
        self.assertNotIn("decision", decide(result, 0))
        self.assertFalse(vp.review("反例\n" + wrong))
        self.assertEqual(vp.review(wrong + " last_word=[0]")["status"], "inconclusive")
