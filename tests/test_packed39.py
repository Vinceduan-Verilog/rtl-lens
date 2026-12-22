"""Whole-word checks must not turn incomplete layouts into observed words."""

import json
from pathlib import Path
import random
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

import answer_audit
import answer_consistency
import draft_bits
import evidence
from packed_recompute import hint
import protocol
import table_review
from test_budget38 import audit


PARTS = [
    {"width": 64, "value": 258},
    {"width": 32, "value": 0},
    {"width": 64, "value": "0x37a"},
    {"width": 32, "value": "0x88000011"},
]
WORD = "0x0000000000000102_00000000_000000000000037a_88000011"
BAD = "0x102_37a_88000011"
FORMULA = "{64'd258,32'd0,64'h37a,32'h8800_0011}"
RANGES = "msg[191:128]=258，msg[127:96]=0，msg[95:32]=0x37a，msg[31:0]=0x88000011"


def parts(value, layout=PARTS):
    return {"value": value, "parts": layout}


class PackedRecompute(unittest.TestCase):
    def test_whole_and_msb_first_order(self):
        draft = f"修复后 msg={FORMULA}={BAD}。msg={WORD}={FORMULA}。"
        report = draft_bits.review(draft, [parts(WORD), parts(BAD)])
        self.assertEqual((report["checked"], report["matched"]), (4, 2))
        supplied, text = report["issues"]
        self.assertEqual((text["line"], text["basis"]), (1, "prediction"))
        self.assertEqual((supplied["field_index"], supplied["basis"]), (2, "arithmetic"))
        for item in (supplied, text):
            self.assertEqual(item["kind"], "packed_value")
            self.assertEqual(item["actual"], hex(int(WORD, 16)))
            self.assertEqual(item["claimed"], hex(int(BAD, 16)))
            self.assertEqual(item["width"], 192)
            self.assertEqual(item["mismatched_parts"], [[191, 128], [95, 32]])
            self.assertIn(item["actual"], hint(item))
            self.assertNotIn("log_lines", item)
        self.assertIn("预测", hint(text))

    def test_zero_fields_and_oversized_claim(self):
        high = "0x102_00000000_000000000000037a_88000011"
        self.assertEqual(draft_bits.review(f"{FORMULA}={high}")["matched"], 1)
        # A nonzero reserved region contradicts the pack even if every data part matches.
        altered = hex(int(WORD, 16) | (1 << 96))
        issue, = draft_bits.review(f"{FORMULA}={altered}")["issues"]
        self.assertEqual(issue["mismatched_parts"], [[127, 96]])
        issue, = draft_bits.review("P={1'b1,3'o5}=0x1d")["issues"]
        self.assertEqual(issue["actual"], "0xd")
        self.assertTrue(issue["excess_bits"])
        self.assertEqual(draft_bits.review("P={1'b1,3'o5}=4'hd")["matched"], 1)
        self.assertFalse(draft_bits.review("P={1'b1,3'o5}=8'hd")["checked"])

    def test_explicit_slices_in_any_order(self):
        for fields in (RANGES, ",".join(reversed(RANGES.split("，")))):
            with self.subTest(fields=fields):
                issue, = draft_bits.review(f"修正后 {fields}，msg={BAD}")["issues"]
                self.assertEqual(issue["actual"], hex(int(WORD, 16)))
                self.assertEqual(issue["width"], 192)
                self.assertNotIn("partial", issue)
                self.assertEqual(draft_bits.review(f"msg={WORD}，{fields}")["matched"], 1)

    def test_partial_never_invents_padding(self):
        for key in ("record", "payload"):
            report = draft_bits.review(f"修复后 {key}[191:128]=258，{key}={BAD}")
            issue, = report["issues"]
            self.assertTrue(issue["partial"])
            self.assertEqual((issue["hi"], issue["lo"]), (191, 128))
            self.assertEqual((issue["actual"], issue["claimed"]), ("0x102", "0x0"))
            self.assertNotIn("width", issue)
            self.assertIn("[191:128]", hint(issue))
            self.assertNotIn(hex(int(WORD, 16)), hint(issue))
            partial = draft_bits.review(f"修复后 {key}[191:128]=258，{key}={WORD}")
            self.assertFalse(partial["checked"])
            self.assertEqual(partial["packed_unresolved"], [1])
        report = draft_bits.review("修复后 v[7:4]=0xf，v[1:0]=0，v=0xf7")
        issue, = report["issues"]
        self.assertEqual((issue["hi"], issue["lo"], issue["claimed"]), (1, 0, "0x3"))

    def test_unrelated_names_cannot_create_a_conflict_or_hold(self):
        report = audit("修复后 addr[3:0]=0，payload=0x1")
        self.assertEqual(report["conflicts"], 0)
        self.assertNotIn("decision", answer_audit._hook(report, True, True, remaining=0))
        for value in (WORD, BAD):
            report = audit(f"修复后 length[191:128]=258，record={value}", previous="L1: amount=0x8")
            self.assertEqual(report["conflicts"], 0)
            self.assertEqual(report["revision"]["introduced"], 0)
            self.assertEqual(report["packed_unresolved"], [1])

    def test_observation_before_and_after_repair_keeps_each_citation(self):
        initial = "L1: amount=0x8"
        mixed = initial + "，修复后 amount=0x3"
        report = audit(mixed, previous=initial)
        self.assertFalse(report["revision"]["guard"]["missing_matches"])
        report = audit("L1: 修复后 amount=0x3", previous=mixed)
        self.assertEqual(report["revision"]["guard"]["missing_matches"],
                         [{"line": 1, "field": "amount"}])
        report = audit(mixed + "。L1: 实测 amount=0x4", previous=initial)
        self.assertEqual(report["conflicts"], 1)
        self.assertEqual(report["issues"][0]["claimed"], "0x4")
        self.assertFalse(report["revision"]["guard"]["missing_matches"])

    def test_predictions_do_not_override_observations(self):
        rows = [dict(line=1, time="8", text="ps=8 LOAD sample=pre word=0x1")]

        def issues(text):
            return [i["claimed"] for check in (answer_consistency.check, table_review.check)
                    for i in check(text, rows)["issues"]]

        for prefix in ("修复后", "修改之后", "若根因正确", "修正后", "after the fix", "predicted"):
            for text in (f"L1: {prefix} word=0x3", f"|L1|{prefix} word=0x3|",
                         f"|行|事件|word|\n|---|---|---|\n|1|{prefix}|0x3|"):
                self.assertEqual(issues(text), [])
        for text in (
            "L1: word=0x2，修复后 word=0x3", "修复后 word=0x3；L1: 实际 word=0x2",
            "|L1|word=0x2，修复后 word=0x3|", "L1: 修复前 word=0x2",
            "|行|细节|修复后|\n|---|---|---|\n|1|监测到 word=0x2|word=0x3|",
            "|行|细节|\n|---|---|\n|1|word=0x2，修复后 word=0x3|",
        ):
            self.assertEqual(issues(text), ["0x2"])
        self.assertEqual(draft_bits.review(f"若根因正确，msg 变为 {BAD}")["packed_unresolved"], [1])
        self.assertEqual(draft_bits.review(f"修复后 msg={BAD}，1 | 2 = 0")["issues"][0]["kind"], "bitwise")

    def test_abstain_on_unbound_words_and_ambiguous_prose(self):
        for draft in (
            f"修复后 record={BAD}", f"修正后 a[191:128]=258，b={BAD}",
            f"修复后变化，msg 变为 {BAD}，code=0x1",
            f"修复后 msg[5:0]=7，msg[7:3]=0，msg={BAD}",
        ):
            report = draft_bits.review(draft)
            self.assertEqual(report["packed_unresolved"], [1])
            self.assertFalse(report["checked"])
        for draft in (
            "{8'hx,1'b1}=0", "{2'd5,6'hf}=0", "{2,3}=0", "{0x12,0x34}=0",
            "{8'shff,8'h0}=0", "{8'd9,4'b2}=0", "{4'd0,5'd0}=1+0",
            "{foo,bar}=1", "{4'd1,5'd0}!=1", "{4'd1,5'd0}=0__1",
            "{4'd1,5'd0}=0x1_", "{4'd1,5'd0}=0x1000000000000000000000g",
            "{4'd1,5'd0}=0，结论不确定", "假如 {4'd1,5'd0}=1",
            "反例：{4'd1,5'd0}=1", "A[7:4]=1，b[3:0]=1，A=3",
            "A[7:4]=1，A[3:0]=1，A=3，A=5", "A[7:4]=1，A[4:0]=1，A=3",
            "A[256:1]=1，A[0]=1，A=3", "A[0:7]=1，A[8]=0，A=3",
            "~~~sv\n{8'd1,8'd2}=0\n~~~", "    {8'd1,8'd2}=0",
        ):
            with self.subTest(draft=draft):
                self.assertEqual(draft_bits.review(draft)["checked"], 0)

    def test_bounds_and_types(self):
        one = dict(value=1, width=1)
        for entry in (
            parts(0, []), parts(0, [one]), parts(0, [one] * 17), parts(0, {}),
            parts(0, [one, None]), parts(0, [one, dict(one, name="a")]),
            parts(0, [one, dict(one, width=256)]), parts(1 << 53),
            parts(str(1 << 256)), parts(False), dict(parts(0), hi=9),
            dict(parts(0), lo=0, hi=1, expected=1),
        ):
            with self.subTest(entry=entry), self.assertRaises(ValueError):
                draft_bits.review(fields=[entry])
        for key, values in (("width", [None, 0, -1, "1", 1.0, False, 257]),
                            ("value", [2, -1, "0b?", "0b1_", False, None, 1.0, [], "0"*259])):
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    draft_bits.validate([parts(0, [one, dict(one, **{key: value})])])
        report = draft_bits.review((f"{FORMULA}=0。" * 65), [parts(0)] * 8)
        self.assertEqual(report["checked"], 73)
        self.assertEqual(len(report["issues"]) + report["omitted_issues"], 73)
        self.assertLessEqual(len(json.dumps(report)), 1800)

    def test_random_bitstring_oracle(self):
        rng = random.Random(31913)
        for _ in range(90):
            width = rng.randint(18, 256)
            cuts = [0] + sorted(rng.sample(range(1, width), rng.randint(1, 15))) + [width]
            bits = "".join(rng.choice("01") for _ in range(width))
            layout = [{"width": j-i, "value": str(int(bits[i:j], 2))} for i, j in zip(cuts, cuts[1:])]
            value = int(bits, 2)
            altered = value ^ (1 << rng.randrange(width))
            report = draft_bits.review(fields=[parts(str(value), layout), parts(hex(altered), layout)])
            self.assertEqual((report["checked"], report["matched"]), (2, 1))
            self.assertEqual(report["issues"][0]["actual"], hex(value))
            self.assertEqual(len(report["issues"][0]["mismatched_parts"]), 1)

    def test_safe_hint(self):
        for value in (None, {}, {"kind": "field"}, {"kind": "packed_value", "actual": "1\nINJECT"},
                      dict(kind="packed_value", actual="0x0", width="INJECT"),
                      dict(kind="packed_value", actual="0x1", partial=True, hi=True, lo=0)):
            self.assertEqual(hint(value), "")

    def test_public_capture_and_cli_audit(self):
        with TemporaryDirectory() as folder:
            path = Path(folder, "trace.log")
            path.write_bytes(b"ns=1 RESULT sample=pre word=0x0\n")
            reader = SimpleNamespace()
            protocol.attach(reader, path)
            response = protocol.invoke(reader, "transaction_chain", {
                "answer_review": {"fields": [parts(BAD)]}
            })
            self.assertIn("bits", response["submission"]["conflicts"])
            self.assertEqual(response["bits"]["issues"][0]["actual"], hex(int(WORD, 16)))
            text = f"预测 word={FORMULA}={BAD}"
            report = answer_audit.audit(text, evidence.Source(path))
            self.assertEqual(report["checks"]["bits"]["conflicts"], 1)
            self.assertEqual(report["issues"][0]["basis"], "prediction")
            self.assertEqual(report["issues"][0]["actual"], hex(int(WORD, 16)))


if __name__ == "__main__":
    unittest.main()
