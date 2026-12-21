"""The same observed value need not be bad or even belong to the same task."""

import json
import unittest
from copy import deepcopy

import first_anomaly
from test_reverse_transaction import rows


def sample(t, word, *extra):
    return " ".join((f"ns={t} PROBE scope=u.f domain=d sample=pre word={word}", *extra))


def explicit(data, *, expected=4, start=None, samples=None, limited=False):
    spec = dict(field="word", expected=expected)
    if start is not None:
        spec["start"] = start
    args = dict(anchor=data[-1]["line"], first=spec)
    return first_anomaly.review(data, data if samples is None else samples, args, limited=limited)


class FirstAnomaly(unittest.TestCase):
    def test_axi_id_is_part_of_the_owner(self):
        for key in ("rid", "b_id", "awid", "ar_id", "WID"):
            data = rows(sample(1, 21, key + "=1"), sample(2, 21, key + "=2"))
            self.assertEqual(explicit(data, start=1)["status"], "unknown")
            self.assertEqual(first_anomaly.review(data, data, dict(draft="L2 首次异常 word=21")), {})

    def test_repeated_normal_fields(self):
        data = rows(sample(1, 7, "addr=12"), sample(2, 9, "addr=12"))
        for text in ("L2 首次异常 word=9，addr=12 正常不变", "L2 尚未出现首次异常 addr=12",
                     "L2 未观察到首个异常 addr=12"):
            self.assertEqual(first_anomaly.review(data, data, dict(draft=text)), {})

    def test_different_wrong_value_before_recovery(self):
        data = rows(sample(1, 4), sample(2, 5), sample(3, 4), sample(4, 7))
        old = deepcopy(data)
        out = explicit(data, expected="0b100")
        self.assertEqual(out["status"], "contradicted")
        self.assertEqual(out["earlier"], [dict(field="word", value="0x5", line=2, time="2")])
        self.assertEqual(out["earliest_observed_mismatch"], out["earlier"][0])
        self.assertEqual(out["checked"], 4)
        out = explicit(data, start=3)
        self.assertEqual(out["earlier"], [])
        self.assertEqual(out["boundary"], "requested_start")
        self.assertEqual(out["earliest_observed_mismatch"]["line"], 4)
        self.assertTrue(out["partial"])
        self.assertEqual(data, old)
        self.assertEqual(explicit(data, expected=7)["status"], "contradicted")

    def test_sparse_table_row_and_inline_code(self):
        # Configuration, dimensions and derived data may all appear before first use.
        event = (" FRAME scope=u.pipe domain=aclk sample=pre "
                 "cfg2=0xffffffd300000005 rows=45 length=90 stride=0x000000010000002d")
        data = rows("ps=120100" + event + " start=1",
                    "ps=130100 ACCEPT scope=dut.b clock=b sample=post id=2",
                    "ps=170100" + event + " delta=1")
        for row in data:
            row["line"] += 131
        content = ("| L134 | 170100 | FRAME pre：`cfg2=0xffffffd300000005 rows=45 "
                   "length=90 stride=0x000000010000002d` —— **首次异常**，stride 已含 2^32 |")
        for header in ("", "| 日志行 | 时刻(ps) | 事件 |\n|---|---|---|\n"):
            out = first_anomaly.review(data, data, {}, draft=header + content, limited=True)
            self.assertEqual(out["status"], "inspect")
            self.assertEqual(out["anchor"], 134)
            self.assertTrue(out["limited"])
            self.assertTrue(out["partial"])
            self.assertIn(dict(line=132, time="120100", field="stride",
                               value="0x10000002d"), out["earlier"])
            self.assertNotIn("earliest_observed_mismatch", out)
        args = dict(anchor=134, first=dict(field="stride", expected="0x2d", start=132))
        out = first_anomaly.review(data, data, args)
        self.assertEqual(out["status"], "contradicted")
        self.assertEqual(out["earlier"][0]["line"], 132)

    def test_only_literal_cited_claims(self):
        data = rows(sample(1, 21), sample(2, "0x15"))
        for draft in ("L2: first observed mismatch `word=21`",
                      "最早异常在日志第 2 行，**word=0x1_5**。",
                      "| 日志行 | word | 说明 |\n|---|---|---|\n|2|21|第一处错误|",
                      "日志 L2 `word` 为 `0b10101` 是首个异常值"):
            with self.subTest(draft=draft):
                out = first_anomaly.review(data, data, dict(draft=draft))
                self.assertEqual(out["status"], "inspect")
                self.assertEqual(out["earlier"][0]["line"], 1)
        for draft in ("L2 首次进入下一阶段 word=21", "L2 首次异常 word=0x151",
                      "L2 post 首次异常 word=21", "L1-L2 首次异常 word=21",
                      "并非 L2 首次异常 word=21", "L2 可能首次异常 word=21",
                      "foo.sv:L2 首次异常 word=21", "L2: first error word=21+3",
                      "L2 首次异常 path.word=21", "L2 首次异常 word=21 word=21",
                      "L2 首次异常 word=21'h7", "L2 首次异常 word=21…",
                      "> L2 首次异常 word=21", "```sv\nL2 首次异常 word=21\n```"):
            with self.subTest(draft=draft):
                self.assertEqual(first_anomaly.review(data, data, dict(draft=draft)), {})

    def test_auto_ignores_repeated_controls_and_idle_levels(self):
        fields = ("rd_fire=1 rid=16 bvalid=0 bready=1 b_fire=0 written_bytes_o=0 "
                  "slot=2 valid=5 expected_ready=3 busy=4 active=1")
        data = rows(sample(1, 0, fields), sample(2, 0, fields))
        for text in (fields, "written_bytes_o=0", "word=0", "word=0x00"):
            draft = f"| L2 | 2 | BUS pre：`{text}` —— **首次异常** |"
            self.assertEqual(first_anomaly.review(data, data, dict(draft=draft)), {})
        for field in ("bvalid", "written_bytes_o", "word"):
            args = dict(anchor=2, first=dict(field=field, expected=1))
            result = first_anomaly.review(data, data, args)
            self.assertEqual(result["status"], "contradicted")
            self.assertEqual(result["earlier"][0]["line"], 1)

    def test_stops_at_scope_phase_domain_and_task(self):
        old = sample(1, 7, "txn=a edge=posedge")
        new = sample(2, 7, "txn=a edge=posedge")
        for key, value in (("u.f", "u.g"), ("domain=d", "clock=e"), ("pre", "post"),
                           ("posedge", "negedge"), ("txn=a", "txn=b"), ("txn=a", ""),
                           ("txn=a", "txn=x"), ("txn=a", "task_id=0xA")):
            with self.subTest(key=key, value=value):
                data = rows(old.replace(key, value), new)
                self.assertEqual(explicit(data)["earlier"], [])
                self.assertEqual(explicit(data, start=1)["status"], "unknown")
                self.assertEqual(first_anomaly.review(data, data, dict(draft="L2 首次异常 word=7")), {})
        for task in ("task", "job_id", "id", "token", "cfg2", "stage"):
            data = rows(sample(1, 7, task+"=1"), sample(2, 4, task+"=2"), sample(3, 7, task+"=1"))
            self.assertEqual(explicit(data)["earlier"], [])

    def test_barriers_and_gaps(self):
        for gap in ("ns=2 RESET scope=u", "ns=2 FLUSH", "ns=2 PROBE scope=u.f rst_n=x",
                    "unparsed", "ns=4 OTHER", "ps=2 OTHER", sample(2, "X"),
                    sample(2, "0b1z"), sample(2, 4, "active=0"), sample(2, 4, "start=1"),
                    sample(2, 4, "start=1").replace("pre", "post"),
                    sample(2, 7, "active=x start=1")):
            with self.subTest(gap=gap):
                data = rows(sample(1, 7), gap, sample(3, 7))
                self.assertEqual(explicit(data)["earlier"], [])
                self.assertEqual(explicit(data, start=1)["status"], "unknown")
        data = rows(sample(1, 7), "ns=2 RESET scope=u.other", sample(3, 7))
        self.assertEqual(explicit(data)["earlier"][0]["line"], 1)
        self.assertEqual(explicit(data[::2])["earlier"], [])
        self.assertEqual(explicit(data, samples=data[::2])["earlier"], [])
        data = rows(sample(1, 7, "cycle=2"), sample(3, 7, "cycle=4"))
        self.assertEqual(explicit(data)["boundary"], "cycle_gap")
        self.assertEqual(explicit(data)["earlier"], [])

    def test_no_global_first_and_no_unknown_comparisons(self):
        data = rows(sample(1, 7), sample(2, 7))
        data[1]["line"] = 51
        out = explicit(data[1:], limited=True)
        self.assertEqual((out["partial"], out["limited"], out["left"]), (True, True, 51))
        self.assertEqual(out["status"], "inspect")
        self.assertEqual(explicit(data[1:], start=1)["status"], "unknown")
        for prop in ("clipped", "weak_time_field", "unterminated", "truncated"):
            self.assertEqual(explicit([dict(data[0], **{prop: True})])["status"], "unknown")
        for raw in ("ns=2 PROBE scope=u.f domain=d phase=pre other=1", sample(2, "z"),
                    sample(2, 7, "task=unknown"), sample(2, 7, "rst_n=0"),
                    sample(2, 7).replace("scope=u.f", ""), sample(2, 7).replace("domain=d", "")):
            self.assertEqual(explicit(rows(raw))["status"], "unknown")
        self.assertEqual(explicit(rows(sample(2, 7), sample("2.0", 7)))["status"], "unknown")
        self.assertEqual(explicit(data, samples=[])["status"], "unknown")

    def test_validation_and_bounded_output(self):
        good = dict(field="word", expected="0x" + "F"*64)
        first_anomaly.validate(good, 4)
        for bad in (None, {}, dict(good, foo=1), dict(good, field="x.y"), dict(good, start=True),
                    dict(good, start=0), dict(good, start=5), dict(good, expected=-1),
                    dict(good, expected=True), dict(good, expected="0xzz"), dict(good, expected=2**54),
                    dict(good, expected="0x1"+"0"*64), dict(good, expected="1+2")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                first_anomaly.validate(bad, 4)
        with self.assertRaises(ValueError):
            first_anomaly.validate(good)
        values = " ".join(f"q{i}=0x{'f'*64}" for i in range(30))
        data = rows(*(sample(t, 7, values) for t in range(512)))
        out = first_anomaly.review(data, data, dict(draft="L512 first anomaly " + values))
        self.assertLessEqual(len(out["earlier"]), 8)
        self.assertLessEqual(len(json.dumps(out)), 2400)
