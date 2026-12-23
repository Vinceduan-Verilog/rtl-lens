"""Synthetic, single-record Markdown citations with a timestamp in the same cell."""

import unittest
from unittest.mock import patch

import answer_consistency
import revision_delta
import table_review


def sample(n, tick, enabled, clock="ck"):
    text = f"ps={tick} READ scope=u clock={clock} sample=pre start=1 enabled={enabled} word=0x4"
    return dict(line=n, time=str(tick), text=text)


ROWS = [sample(7, 1000, 0), sample(8, 1000, 1, "other"), sample(9, 1200, 1)]


def table(header, *rows):
    rule = "|".join("---" for cell in header.split("|"))
    return "\n".join([header, rule, *rows])


class CombinedCitations(unittest.TestCase):
    def test_same_timestamp_different_physical_records(self):
        draft = (
            "| 日志行@时刻(ps) | 门控 | 事件 |\n"
            "|---|---|---|\n"
            "| L7@1000 | start=1, **enabled=1** | READ pre |\n"
            "| L8@1000 | start=1, enabled=1 | READ pre |"
        )
        report = table_review.check(draft, ROWS)
        self.assertEqual((report["resolved_rows"], report["matched"]), (2, 5))
        issue, = report["issues"]
        self.assertEqual((issue["line"], issue["log_lines"], issue["field"]), (3, [7], "enabled"))
        self.assertEqual((issue["claimed"], issue["actual"]), ("1", "0"))
        fixed = draft.replace("**enabled=1**", "enabled=0")
        self.assertEqual(table_review.check(fixed, ROWS)["matched"], 6)
        delta = revision_delta.review(draft, ROWS, fixed)
        self.assertEqual((delta["introduced"], delta["conflicts"]), (1, 1))
        self.assertEqual(delta["missing"], [dict(line=3, log_line=7, field="enabled")])
        self.assertFalse(revision_delta.review(fixed, ROWS, draft))

    def test_conversion_source_column_and_wrong_time_do_not_rebase(self):
        draft = table("enabled|L@time (ns)", "0|L7@1.000", "1|**L7@1.2**")
        report = table_review.check(draft, ROWS)
        self.assertEqual(report["matched"], 2)
        stamp, value = report["issues"]
        expected_col = draft.splitlines()[3].index("1.2") + 1
        self.assertEqual((stamp["line"], stamp["column"]), (4, expected_col))
        self.assertEqual((stamp["claimed"], stamp["actual"]), ("1.2ns", ["1000ps"]))
        self.assertEqual((stamp["log_lines"], value["log_lines"]), ([7], [7]))
        self.assertEqual(value["actual"], "0")

    def test_mixed_formats_preserve_standard_tables_and_embedded_checks(self):
        compact = table("L @ time (ns)|事件", "\x60L7 @ 1 ns\x60|READ enabled=0 word=0x4")
        standard = table("日志行|时刻(ps)|事件", "L7|1000|READ enabled=0 word=0x4")
        together = standard + "\n\n" + compact
        report = table_review.check(together, ROWS)
        self.assertEqual((report["tables"], report["matched"]), (2, 6))
        self.assertFalse(revision_delta.review(standard, ROWS, compact))
        self.assertFalse(revision_delta.review(compact, ROWS, standard))
        self.assertEqual(answer_consistency.check(together, ROWS)["checked"], 0)
        prose = table("日志行@时刻（ps）|说明", "L7@1000|实测 word=0x5。")
        issue, = answer_consistency.check(prose, ROWS)["issues"]
        self.assertEqual((issue["field"], issue["log_lines"], issue["actual"]), ("word", [7], "0x4"))

    def test_event_suffix_requires_original_event_on_the_cited_record(self):
        header = "日志行@时刻(ps)|门控|说明"
        good = table(header, "L7@1000 READ|enabled=0|实测 word=0x4。")
        bad = table(header, "L7@1100 READ|enabled=1|实测 word=0x5。")
        self.assertEqual(table_review.check(good, ROWS)["matched"], 2)
        self.assertEqual(answer_consistency.check(good, ROWS)["matched"], 1)
        self.assertFalse(revision_delta.review(good, ROWS))
        issues = table_review.check(bad, ROWS)["issues"]
        self.assertEqual([item["kind"] for item in issues], ["time", "field"])
        self.assertEqual(issues[1]["field"], "enabled")
        self.assertEqual(answer_consistency.check(bad, ROWS)["issues"][0]["field"], "word")
        self.assertEqual(revision_delta.review(bad, ROWS, good)["introduced"], 2)
        other = dict(ROWS[1], text=ROWS[1]["text"].replace("READ", "WRITE"))
        lower = dict(ROWS[0], text=ROWS[0]["text"].replace("READ", "read"))
        inputs = [(bad.replace(" READ", suffix), [ROWS[0], other]) for suffix in (
            " WRITE", " OTHER", " read", " Read", " READ failed", " 说明", " READ/WRITE",
        )]
        inputs += [(bad, rows) for rows in ([lower], [other], ROWS + ROWS[:1])]
        for draft, rows in inputs:
            with self.subTest(draft=draft, rows=rows):
                self.assertEqual(table_review.check(draft, rows)["checked"], 0)
                self.assertEqual(answer_consistency.check(draft, rows)["checked"], 0)
                self.assertFalse(revision_delta.review(draft, rows))

    def test_no_ranges_lists_weak_headers_or_fallback_pairing(self):
        header = "L@time (ps)"
        cases = [(header, value) for value in (
            "L7", "7@1000", "@1000", "L7@1000 ns", "L7@1e3", "L7@1000?", "L7/@1000",
            "L7/L8@1000", "L7→L9@1000", "L7@1000,L8@1000", "L7@1000<br>L8@1000",
            "L7@1000/1200", "L7@1000@1000", "L7@1000→L9@1200", "L7-8@1000",
        )]
        cases += [(other, "L7@1000") for other in (
            "L@time", "L@time (cycle)", "时钟@时刻(ps)", "源代码行@时刻(ps)", "日志行", "记录",
        )]
        cases += [(header + "|" + label, "L7@1000|" + value) for label, value in (
            (header, "L8@1000"), ("日志行", "L7"), ("时间(ps)", "1000"),
            ("说明", "参考 L8"), ("事件", "L8@1000"), ("备注", "@1200"),
        )]
        for labels, citation in cases:
            with self.subTest(labels=labels, citation=citation):
                draft = table(labels + "|门控", citation + "|enabled=1")
                self.assertEqual(table_review.check(draft, ROWS)["checked"], 0)
                self.assertFalse(revision_delta.review(draft, ROWS))
                self.assertEqual(answer_consistency.check(draft, ROWS)["checked"], 0)

    def test_no_cross_row_matching_or_untrusted_samples(self):
        header = "日志行@时刻(ps)|enabled"
        draft = table(header, "|L7@1000||", "||1|", "L9@1200|1")
        result = table_review.check(draft, ROWS)
        self.assertEqual((result["checked"], result["matched"]), (3, 3))
        self.assertFalse(revision_delta.review(draft, ROWS))
        for rows in (ROWS[1:], ROWS + ROWS[:1], [dict(ROWS[0], clipped=True)],
                     [dict(ROWS[0], weak_time_field="t")], [dict(ROWS[0], unterminated=True)]):
            bad = table(header, "L7@1000|1")
            self.assertEqual(table_review.check(bad, rows)["checked"], 0)
            self.assertFalse(revision_delta.review(bad, rows))

    def test_forecasts_and_expected_values_are_not_observations(self):
        for header, row in (
            ("期望|实测", "enabled=1|enabled=0"), ("预测", "enabled=1"),
            ("forecast", "enabled=1"), ("expected", "enabled=1"),
            ("事件|enabled", "修复后|1"), ("说明|enabled", "预测|1"),
            ("事件", "若 enabled=1"), ("事件|enabled", "若启用|1"), ("阶段|enabled", "post|1"),
        ):
            with self.subTest(header=header):
                draft = table("日志行@时刻(ps)|" + header, "L7@1000|" + row)
                self.assertFalse(table_review.check(draft, ROWS)["issues"])
                self.assertFalse(revision_delta.review(draft, ROWS))
        for lead in ("## 修复后预测\n\n", "预期：\n", "## Predictions\n\n"):
            draft = lead + table("日志行@时刻(ps)|enabled|说明", "L7@1001|1|实测 word=0x5。")
            self.assertFalse(table_review.check(draft, ROWS)["issues"])
            self.assertFalse(revision_delta.review(draft, ROWS))
            self.assertFalse(answer_consistency.check(draft, ROWS)["issues"])

    def test_local_expectation_preserves_actual_gate(self):
        for detail in ("word=0x4（应为 0x5）", "word=0x4，期望 word=0x5", "word=0x4, expected 0x5"):
            draft = table("日志行@时刻(ps)|门控|说明", "L7@1000|start=1, enabled=1|" + detail)
            actual, = table_review.check(draft, ROWS)["issues"]
            revised, = revision_delta.review(draft, ROWS)["issues"]
            self.assertEqual((actual["field"], revised["field"]), ("enabled", "enabled"))
            self.assertFalse(answer_consistency.check(draft, ROWS)["issues"])

    def test_bounded_repeated_lookups(self):
        draft = table("L@time(ps)|enabled", *(["L7@1000 READ|0", "L9@1200 READ|1"] * 130))
        with patch.object(table_review, "_record", wraps=table_review._record) as parse:
            report = table_review.check(draft, ROWS)
        self.assertEqual(parse.call_count, 2)
        self.assertEqual(report["matched"], 520)
        invalid = table("L@time(ps)|enabled", "L7@" + "1" * 4000 + "|1")
        self.assertEqual(table_review.check(invalid, ROWS)["checked"], 0)
