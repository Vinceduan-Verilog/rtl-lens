"""A requested expectation interval and an earlier lead must remain distinct."""

import json
import unittest
from copy import deepcopy

import first_anomaly
from test_first_anomaly34 import sample
from test_reverse_transaction import rows


def review(data, start=None, *, samples=None, anchor=None, limited=False, **options):
    spec = dict(field="word", expected=4, **options)
    if start is not None:
        spec.update(start=start)
    args = dict(anchor=anchor or data[-1]["line"], first=spec)
    return first_anomaly.review(data, data if samples is None else samples, args, limited=limited)


class Expand(unittest.TestCase):
    def test_early_start_outside_explicit_single_line(self):
        data = rows(sample(1, 11, "txn=m"), sample(2, 11, "txn=m start=1"),
                    "ns=3 XFER scope=v domain=src sample=post txn=n", sample(4, 11, "txn=m"))
        initial = deepcopy(data)
        out = review(data, 4)
        self.assertEqual(out["status"], "inspect")
        self.assertEqual(out["earlier"], [dict(field="word", value="0xb", time="2", line=2,
                                               outside_start=True)])
        self.assertEqual(out["expansion"], dict(requested_start=4, checked=1,
                                               boundary="sampled_start", left=2))
        self.assertEqual(out["earliest_observed_mismatch"]["line"], 4)
        self.assertEqual(out["left"], 4)
        self.assertEqual(out["checked"], 1)
        self.assertEqual(out, review(data, 4, expand=True))
        hard = review(data, 4, expand=False)
        self.assertEqual(hard["earlier"], [])
        self.assertNotIn("expansion", hard)
        self.assertEqual(hard["status"], "inspect")
        auto = review(data)
        self.assertEqual(auto["status"], "contradicted")
        self.assertEqual(auto["earliest_observed_mismatch"]["line"], 2)
        self.assertEqual(auto["boundary"], "sampled_start")
        self.assertNotIn("expansion", auto)
        self.assertEqual(data, initial)

    def test_confirmation_and_earlier_leads_do_not_overwrite_each_other(self):
        data = rows(sample(1, 5, "start=1"), sample(2, 11), sample(3, 15))
        out = review(data, 2)
        self.assertEqual(out["status"], "contradicted")
        self.assertEqual(out["earlier"][0]["line"], 2)
        self.assertEqual(out["earlier"][1]["line"], 1)
        self.assertTrue(out["earlier"][1]["outside_start"])
        self.assertEqual(out["earliest_observed_mismatch"]["line"], 2)
        data = rows(sample(1, 5), sample(2, 4), sample(3, 15))
        out = review(data, 2)
        self.assertEqual(out["earlier"], [])
        self.assertNotIn("expansion", out)
        self.assertEqual(out["earliest_observed_mismatch"]["line"], 3)

    def test_starts_and_completed_epochs(self):
        for label in ("start_i=1", "start_o=1", "transaction_start=1", "start=1",
                      "start=1 active=0", "job_start=1"):
            with self.subTest(label=label):
                data = rows(sample(1, 8), sample(2, 8, label), sample(3, 8))
                self.assertEqual(review(data, 3)["earlier"][0]["line"], 2)
        data = rows(sample(1, 8), sample(2, 8).replace("PROBE", "START"), sample(3, 8))
        self.assertEqual(review(data, 3)["earlier"][0]["line"], 2)
        for middle in ("ns=2 TASK_START", sample(2, 8, "job_start=0 task_start=1"),
                       sample(2, 8, "ACTIVE=x"), sample(2, 8, "task_start=z"),
                       sample(2, 8, "done=1"), sample(2, 8, "abort=1"),
                       sample(2, 8, "abort_i=1"), sample(2, 4, "TASK_START=1"),
                       "ns=2 WIRE scope=u.f domain=d sample=pre task=other",
                       sample(2, 8, "txn_end=x"), sample(2, 8).replace("PROBE", "TASK_END")):
            with self.subTest(middle=middle):
                data = rows(sample(1, 8), middle, sample(3, 8))
                self.assertEqual(review(data, 3)["earlier"], [])
                self.assertEqual(review(data)["earlier"], [])

    def test_recheck_all_boundaries_before_start(self):
        point = sample(2, 9, "task=m cycle=2 edge=posedge")
        for middle in ("ns=2 RESET scope=u", "ns=2 FLUSH", "ns=2 BAD scope=u.f",
                       point.replace("task=m", "task=x"), point.replace("task=m", "task=n"),
                       point.replace("word=9", "word=0xZ"),
                       point.replace("cycle=2", "cycle=1"),
                       point.replace("posedge", "negedge start=1"),
                       point.replace("pre", "post start=1"),
                       point.replace("ns=2", "ps=2"), point.replace("ns=2", "ns=4")):
            with self.subTest(middle=middle):
                data = rows(sample(1, 9, "task=m cycle=1 edge=posedge"), middle,
                            sample(3, 9, "task=m cycle=3 edge=posedge"))
                self.assertEqual(review(data, 3)["earlier"], [])
        data = rows(sample(1, 9), sample(2, 9), sample(3, 9))
        for prop in ("clipped", "truncated", "weak_time_field", "unterminated"):
            bad = [data[0], dict(data[1], **{prop: True}), data[2]]
            self.assertEqual(review(bad, 3)["earlier"], [])
        self.assertEqual(review(data, 3, samples=data[::2])["earlier"], [])
        self.assertEqual(review(data[::2], 3)["earlier"], [])
        self.assertEqual(review(data[1:], 1, limited=True)["status"], "unknown")

    def test_same_tick_ambiguity(self):
        for middle in (sample("2.0", 9), sample("2.0", 4)):
            data = rows(sample(1, 9), sample(2, 9), middle, sample(3, 9))
            self.assertEqual(review(data, 4)["earlier"], [])
        for label in ("TASK_START", "task=other", "ACTIVE=x", "abort=z"):
            data = rows(sample(1, 9), sample(2, 9),
                        f"ns=2 {label} scope=u.f domain=d sample=pre")
            self.assertEqual(review(data, 2, anchor=2)["status"], "unknown")
        for unknown in ("cancel_i=x", "DONE=x"):
            data = rows(sample(1, 9), sample(2, 9, unknown))
            self.assertEqual(review(data, 2)["status"], "unknown")

    def test_validation(self):
        data = rows(sample(1, 9), sample(2, 9))
        for bad in (None, "true", 1, 0, [], {}):
            with self.subTest(expand=bad), self.assertRaises(ValueError):
                review(data, 2, expand=bad)

    def test_mcp_followup_scopes_new_candidate(self):
        import test_submission31

        ask = test_submission31.Submission().ask
        raw = "\n".join([sample(1, 31, "start=1"), sample(2, 31), sample(3, 31)]) + "\n"
        spec = dict(field="word", expected=4, start=3)
        draft = "L3 最早已采样异常 word=31。"
        out = ask(raw, draft=draft, anchor=3, first=spec)
        self.assertEqual(out["first"]["status"], "inspect")
        self.assertNotIn("first", out["submission"]["conflicts"])
        self.assertEqual(out["followup"]["items"][0]["lines"], [1])
        self.assertEqual(out["followup"]["items"][0]["call"]["name"], "trace_events")
        hard = ask(raw, draft=draft, anchor=3, first=dict(spec, expand=False))
        self.assertEqual(hard["first"]["earlier"], [])
        confirmed = ask(raw, draft=draft, anchor=3, first=dict(spec, start=1))
        self.assertEqual(confirmed["first"]["status"], "contradicted")
        self.assertIn("first", confirmed["submission"]["conflicts"])

    def test_claim_wording(self):
        data = rows(sample(1, 8, "start=1"), sample(2, 8))
        for claim in ("最早已采样异常", "首次观测到错误", "最早可见的异常",
                      "首个捕获到的不一致", "第一处记录的偏差", "first sampled mismatch"):
            with self.subTest(claim=claim):
                draft = "| 日志行 | 时刻(ns) | 事件 |\n|---|---|---|\n|L2|2|"+claim+"：word=8|"
                out = first_anomaly.review(data, data, {}, draft=draft)
                self.assertEqual(out["earlier"][0]["line"], 1)
                self.assertEqual(out["status"], "inspect")
        for claim in ("未观测到最早异常", "未曾采样到首个异常", "疑似首次错误",
                      "最早已采样异常？", "第一次采样正常", "不是最早已采样异常"):
            self.assertEqual(first_anomaly.review(data, data, {}, draft="L2 "+claim+"：word=8"), {})

    def test_bus_column_binding(self):
        for label in ("rdata", "data", "payload"):
            data = rows(*(sample(t, 8).replace("word=", label+"=") for t in range(1, 3)))
            draft = f"|日志行|{label}|说明|\n|---|---|---|\n|2|8|第一处已观测到的异常|"
            out = first_anomaly.review(data, data, dict(draft=draft))
            self.assertEqual(out["earlier"][0]["line"], 1)
            self.assertEqual(out["earlier"][0]["field"], label)
            for header in ("源码行", "文件行号"):
                source = draft.replace("日志行", header)
                self.assertEqual(first_anomaly.review(data, data, dict(draft=source)), {})

    def test_multiple_claims_and_changed_owner(self):
        data = rows(sample(1, 8, "other=12 txn=1"), sample(2, 9, "other=12 txn=1"),
                    sample(3, 10, "other=13 txn=1"))
        draft = "L3 首次观测异常 word=10 other=13\nL2 首次观测异常 word=9 other=12"
        out = first_anomaly.review(data, data, dict(draft=draft))
        self.assertEqual(out["anchor"], 2)
        self.assertEqual(out["earlier"], [dict(line=1, field="other", value="0xc", time="1")])
        data[0]["text"] = sample(1, 8, "other=12 txn=7")
        self.assertEqual(first_anomaly.review(data, data, dict(draft=draft)), {})

    def test_bounded_history(self):
        data = rows(*(sample(k, "0x" + "f"*64) for k in range(1, 513)))
        for r in data:
            r["line"] += 50000
        out = review(data, 50512, limited=True)
        self.assertEqual(out["expansion"]["left"], 50001)
        self.assertEqual(out["expansion"]["checked"], 511)
        self.assertEqual(out["expansion"]["boundary"], "gap_or_window")
        self.assertTrue(out["limited"])
        self.assertLess(len(json.dumps(out)), 1300)
