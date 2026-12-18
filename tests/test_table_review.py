"""Synthetic Markdown drafts checked independently of log discovery and RTL."""

import json
import random
import unittest
from copy import deepcopy

from table_review import check


def sample(line, time, fields):
    return dict(line=line, time=str(time), text=f"ns={time} FETCH {fields}")


ROWS = [
    sample(134, 7, "phase=pre addr=0x1000000000000001 data=4 slot=7"),
    sample(135, 7, "phase=post addr=0x1000000000000001 data=5 slot=7"),
    sample(136, 9, "phase=pre addr=0x1000000000000002 data=6 slot=7"),
]


def table(header, *lines):
    return "\n".join([header, "|".join("---" for _ in header.split("|")), *lines])


class TableReview(unittest.TestCase):
    def test_exact_fields_time_and_location(self):
        draft = (
            "检查结果\r\n"
            "| 日志行 | 时刻 (ps) | 事件 | 性质 |\r\n"
            "|:---|---:|---|---|\r\n"
            "| `L134` | 7000 | FETCH `slot=7`、`data=4` | 记录 |\r\n"
            "| 第 135 行 | **9000** | `FETCH data=6 addr=0x1000_0000_0000_0000` | 记录 |\r\n"
        )
        rows = deepcopy(ROWS)
        out = check(draft, rows)
        self.assertEqual(rows, ROWS)
        self.assertEqual(out["status"], "contradicted")
        self.assertEqual((out["tables"], out["rows"], out["resolved_rows"]), (1, 2, 2))
        self.assertEqual((out["checked"], out["matched"], out["unchecked"]), (6, 3, 0))
        time, data, addr = out["issues"]
        self.assertEqual((time["line"], time["column"]), (5, draft.splitlines()[4].index("**") + 1))
        self.assertEqual((time["claimed"], time["actual"]), ("9000ps", ["7ns"]))
        self.assertEqual((data["field"], data["actual"], data["log_lines"]), ("data", "5", [135]))
        self.assertEqual((addr["actual"], addr["xor_hex"]), ("0x1000000000000001", "0x1"))
        self.assertEqual(addr["column"], draft.splitlines()[4].index("`FETCH") + 1)

    def test_exact_field_binding(self):
        a = table("行号|字段名|期望值|实际值", "134|data|7|4", "136|slot|9|6")
        b = table("日志物理行号|实际(addr)|`data`|DATA|地址",
                  "135|1152921504606846977|0b0101|1|7")
        out = check(a + "\n\n" + b, ROWS)
        self.assertEqual((out["tables"], out["rows"]), (2, 3))
        self.assertEqual((out["matched"], out["unchecked"]), (3, 4))
        item, = out["issues"]
        self.assertEqual((item["field"], item["actual"], item["claimed"]), ("slot", "7", "6"))

    def test_pre_post_and_composite_references(self):
        for refs in ("L134→L135", "`L134`、`L135`", "134–135", "第134至135行", "134, 135"):
            with self.subTest(refs=refs):
                out = check(table("日志行|时间（ns）|data|slot", refs + "|7|0|7"), ROWS)
                self.assertEqual(out["status"], "consistent_on_checked_claims")
                self.assertEqual((out["matched"], out["unchecked"]), (2, 1))
        out = check(table("物理行|时间|data", "L134-L136|0.009 us|4"), ROWS)
        item, = out["issues"]
        self.assertEqual((item["log_lines"], item["actual"]), ([136], "6"))
        self.assertEqual(out["matched"], 1)

    def test_stage_references_never_join_observations(self):
        out = check(table("证据|阶段|data", "L134→L135|沿后|4", "L134|post|5",
                          "L134、L135|pre|4"), ROWS)
        self.assertEqual((out["matched"], out["unchecked"]), (1, 1))
        item, = out["issues"]
        self.assertEqual((item["log_lines"], item["actual"]), ([135], "5"))
        rows = [ROWS[0], sample(135, 7, "data=6")]
        unknown = check(table("行|阶段|data", "134,135|pre|2"), rows)
        self.assertEqual(unknown["checked"], 0)

    def test_short_field_names_are_not_units_or_prefixes(self):
        rows = [sample(3, 9, "t=18 s=3 actual_area=10 _area=20 count=6")]
        good = table("行|t|s|actual_area|事件", "3|18|3|10|FETCH：count=6")
        self.assertEqual(check(good, rows)["matched"], 4)
        bad = table("行|t|s|actual_area|事件", "3|9|9|20|FETCH: count=0")
        self.assertEqual(len(check(bad, rows)["issues"]), 4)

    def test_never_rebase_partial_or_ambiguous_citations(self):
        for refs in ("134-137", "L134/L1", "134-1399999999999999", "136~134", "134?",
                     "rtl.sv:134", "`13``4`", "13 4", "1", "", "134.00", "0"):
            with self.subTest(refs=refs):
                out = check(table("日志行号|时刻(ns)|事件", refs + "|999|slot=3"), ROWS)
                self.assertEqual(out["status"], "inconclusive")
                self.assertEqual((out["resolved_rows"], out["unchecked"]), (0, 2))
        for header in ("序号", "周期", "源代码行号", "拍号", "编号"):
            out = check(table(header + "|data", "134|6"), ROWS)
            self.assertEqual(out["checked"], 0)
        out = check(table("行|行号|data", "134|136|6"), ROWS)
        self.assertEqual(out["checked"], 0)

    def test_abstain_on_expectations_negations_and_operations(self):
        for header, body in (
            ("预期", "data=0"), ("推断", "slot=0"), ("expected", "data=0"),
            ("事件|性质", "data=1|猜测"), ("事件|性质", "slot=0|假设"),
            ("事件|data", "假设接收|8"), ("阶段|data", "post|8"), ("post", "data=8"),
            ("事件", "若 data=0 则 slot=1"), ("事件", "data!=7"),
            ("事件", "data==8"), ("事件", "不是 `data=0`"), ("事件", "data=1 + 2"),
            ("事件", "pre data=4 → post data=5"), ("事件", "data=8 data=9"),
            ("data|data", "10|11"), ("事件", "data=0x3z"), ("事件", "data=-1"),
            ("事件", "data=1'b0"), ("事件", "DATA=1"), ("事件", "ata=1"),
            ("data", "0x1__0"), ("data", "`0x1``0`"), ("data", str(1 << 256)),
            ("数值", "3"), ("延迟(ns)", "5"), ("data", "4 → 5"),
        ):
            with self.subTest(body=body):
                out = check(table("日志行号|" + header, "134|" + body), ROWS)
                self.assertEqual(out["status"], "inconclusive")
                self.assertGreaterEqual(out["unchecked"], 1)

    def test_units_and_precision(self):
        raw = [sample(3, "12345678901234567890123456789.000000000000000001", "data=4")]
        exact = "12345678901234567890123456789000.000000000000001"
        out = check(table("行号|时间 / ps", "3|" + exact, "3|" + exact[:-1] + "2"), raw)
        self.assertEqual((out["checked"], out["matched"]), (2, 1))
        item, = out["issues"]
        self.assertEqual(item["actual"], [raw[0]["time"] + "ns"])
        out = check(table("行号|时间", "134|0.007μs", "134|7000000fs", "134|7.0"), ROWS)
        self.assertEqual(out["matched"], 3)
        out = check(table("行号|时刻(ps)", "134|7 ns", "134|7±1", "134|1e3"), ROWS)
        self.assertEqual((out["checked"], out["unchecked"]), (0, 3))
        unknown = [dict(line=3, time="1", text="time=1 data=0")]
        self.assertEqual(check(table("行号|时间", "3|7ns"), unknown)["checked"], 0)

    def test_spaced_timestamp_keeps_the_actual_field(self):
        for prefix in ("@ 7 ns", "time = 7 ns", "Time: 7ns", "time_ns=7", "timestamp=7ns"):
            with self.subTest(prefix=prefix):
                raw = [dict(line=9, time="7", text=prefix + " LOOKUP tag=2")]
                out = check(table("行号|时间(ps)|事件", "9|7000|LOOKUP tag=3"), raw)
                self.assertEqual(out["matched"], 1)
                item, = out["issues"]
                self.assertEqual((item["field"], item["actual"]), ("tag", "2"))

    def test_markdown_pipes_and_broken_rows(self):
        out = check(table("行号|备注|data", "134|`x|y`|4", r"136|x\|y|6", "135|x|y|0"), ROWS)
        self.assertEqual(out["status"], "consistent_on_checked_claims")
        self.assertEqual((out["matched"], out["rows"], out["resolved_rows"]), (2, 3, 2))
        for draft in ("L134|7ns|data=8", "行号|data\n134|8", "日志第 134 行 data=0"):
            self.assertEqual(check(draft, ROWS)["tables"], 0)

    def test_unknown_samples_are_never_contradictions(self):
        draft = table("行号|data", "134|6")
        for rows in ([], ROWS[:1] * 2, [dict(ROWS[0], clipped=True)],
                     [dict(ROWS[0], weak_time_field="t")], [dict(ROWS[0], unterminated=True)],
                     [sample(134, 7, "xdata=9")], [sample(134, 7, "data=2 data=1")],
                     [sample(134, 7, "data=X")], [sample(134, 7, "data=" + str(1 << 256))],
                     [dict(ROWS[0], text='{"ns":7,"data":1,"data":0}')]):
            with self.subTest(rows=rows):
                out = check(draft, rows)
                self.assertEqual((out["status"], out["unchecked"]), ("inconclusive", 1))

    def test_random_single_bit_changes_keep_full_precision(self):
        rng = random.Random(912)
        for i in range(256):
            n = rng.getrandbits(256)
            text = json.dumps(dict(time_ns=1, counter=n))
            raw = [dict(line=91, time="1", text=text)]
            convert = (hex, str, bin)[i % 3]
            draft = table("line|counter", "91|" + convert(n), "91|" + convert(n ^ (1 << i)))
            out = check(draft, raw)
            self.assertEqual(out["matched"], 1)
            item, = out["issues"]
            self.assertEqual((item["actual"], item["xor_hex"]), (str(n), hex(1 << i)))

    def test_bounds_and_truncation(self):
        for text in ("", " ", None, 7, "a" * 4097):
            with self.assertRaises(ValueError):
                check(text, ROWS)
        draft = table("行号|data", *(["134|8"] * 680))
        out = check(draft, ROWS)
        self.assertEqual(out["checked"], 680)
        self.assertGreater(out["omitted_issues"], 0)
        self.assertEqual(out["omitted_issues"] + len(out["issues"]), 680)
        self.assertTrue(out["issues"])
        self.assertLessEqual(len(json.dumps(out).encode()), 3000)
