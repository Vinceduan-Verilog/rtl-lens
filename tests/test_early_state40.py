"""Synthetic state traces, including changes that must not establish an error."""

import json
import unittest
from copy import deepcopy

import early_state
from test_reverse_transaction import rows


def probe(tick, fields, phase="pre"):
    return f"ns={tick} OBS scope=m.pipe clock=k sample={phase} {fields}"


WAIT = probe(2, "valid=1 ready=0 cursor=7")
POST = probe("2.01", "cursor=10", "post")
LATER = probe(3, "valid=1 ready=1 cursor=10")


class EarlyState(unittest.TestCase):
    def test_stall_change_launch_and_subsequent_claim(self):
        data = rows(probe(1, "start=1 active=0 cursor=7"), WAIT, POST, LATER)
        original = deepcopy(data)
        result = early_state.review(data, "L4 首次异常 cursor=10")
        self.assertEqual(data, original)
        self.assertEqual((result["status"], result["partial"]), ("inspect", True))
        item, = result["items"]
        self.assertEqual((item["kind"], item["field"]), ("blocked_change", "cursor"))
        self.assertEqual((item["start_line"], item["before_line"], item["post_line"]), (1, 2, 3))
        self.assertEqual((item["before"], item["value"]), ("0x7", "0xa"))
        self.assertEqual(item["timing"], "later_sample")
        self.assertEqual(item["later_line"], 4)
        self.assertEqual(result["missing_lines"], [3])
        self.assertIn("阻塞", early_state.hint(result))

    def test_pre_and_post_at_same_tick_and_fractional_precision(self):
        for stamp, timing in [("2.0", "same_tick"), ("2.000000000000000001", "later_sample")]:
            result = early_state.review(rows(WAIT, probe(stamp, "cursor=12", "post")))
            self.assertEqual(result["items"][0]["timing"], timing)
        result = early_state.review(rows(WAIT + " cycle=8", LATER + " cycle=9"))
        self.assertEqual(result["items"][0]["sample"], "pre")
        self.assertNotIn("post_line", result["items"][0])

    def test_local_expectation_changes_and_recovers(self):
        data = rows(*(probe(i, f"expected_cost={exp} cost={value}")
                      for i, (exp, value) in enumerate([(1, 1), (3, 2), (4, 4), (2, 8)], 1)))
        item, = early_state.review(data, "L4 外部失败")["items"]
        self.assertEqual((item["kind"], item["line"]), ("sampled_difference", 2))
        self.assertEqual((item["value"], item["expected"]), ("0x2", "0x3"))
        self.assertEqual(item["later_line"], 4)
        self.assertFalse(early_state.review(data[:1]))
        for fields in ("expected=12 actual=x", "expected=2 actual=2", "expected=2 observed=2 got=1",
                       "exp=2 expected=3 actual=2", "exp_cost=1 cost_expected=x cost=2",
                       "expected_cost=2 cost=3 got_cost=1", "exp_a=1 a=2 exp_b=3 b=2"):
            self.assertFalse(early_state.review(rows(probe(3, fields))))

    def test_earlier_value_at_start_and_adjacent_post_is_only_a_lead(self):
        data = rows(probe(1, "start=1 cursor=0xA"), probe("1.2", "cursor=10", "post"), LATER)
        item, = early_state.review(data, "L3 首次异常 cursor=10")["items"]
        self.assertEqual((item["line"], item["post_line"], item["later_line"]), (1, 2, 3))
        self.assertEqual(item["kind"], "earlier_value")
        self.assertNotIn("expected", item)
        for text in ("L3 首次异常 cursor=11", "L3 可能首次异常 cursor=10", "L3 首次异常 post cursor=10",
                     "L3 发生握手 cursor=10", "chip.sv:L3 首次异常 cursor=10"):
            self.assertFalse(early_state.review(data, text))
        two = rows(probe(1, "start=1 cursor=10 base=12"), LATER + " base=12")
        self.assertFalse(early_state.review(two, "L2 首次异常 cursor=10 base=12"))

    def test_launch_post_load_and_single_monitor_pair(self):
        start = probe(1, "txn=a start=1 cursor=10")
        post = probe("1.01", "txn=a load=1 cursor=10", "post")
        draft = "| 日志行 | 事件 |\n|---|---|\n|1|启动|\n|2|装载|\n|3|首次异常 cursor=0xa|"
        data = rows(start, post, LATER + " txn=a")
        result = early_state.review(data, draft)
        item, = result["items"]
        self.assertEqual(item["post_value"], "0xa")
        self.assertEqual(result["missing_lines"], [1])
        self.assertIn("回查启动 L1", early_state.hint(result))
        self.assertIn("沿后 L2", early_state.hint(result))
        for change in ("txn=b", "txn=x", "txn=a rst_n=x", "txn=a start=x", "txn=a done=1"):
            data = rows(start, post.replace("txn=a", change), LATER + " txn=a")
            self.assertFalse(early_state.review(data, draft), change)
        for controls in ("grant_valid=1 grant_accept=0", "VALID=1 ACCEPT=0", "m_valid=1 m_accept=0"):
            item, = early_state.review(rows(probe(2, controls + " cursor=4"), POST))["items"]
            self.assertEqual((item["field"], item["kind"]), ("cursor", "blocked_change"))
        for controls in ("one_valid=1 two_accept=0", "grant_valid=1 grant_ready=0 grant_accept=0",
                         "valid=1 grant_accept=0", "grant_valid=1 ready=0", "grant_accept=x grant_valid=1",
                         "grant_valid=1 grant_accept=0 grant_fire=1", "bvalid=1 b_accept=0"):
            self.assertFalse(early_state.review(rows(probe(2, controls + " cursor=4"), POST)), controls)

    def test_jsonl_and_untrusted_edges(self):
        def record(n, **fields):
            text = json.dumps(dict(ns=n, event="PROBE", clock="k", sample="pre", scope="dev", **fields))
            return dict(line=n, time=str(n), text=text)
        data = [record(1, actual=7, expected=8), record(2, actual=5, expected=8)]
        self.assertEqual(early_state.review(data)["items"][0]["line"], 1)
        self.assertFalse(early_state.review([dict(data[0], time="10")]))
        self.assertFalse(early_state.review([data[0], data[0]]))
        self.assertFalse(early_state.review([record(1, actual=7, expected=8, rst_n=None)]))
        self.assertFalse(early_state.review([record(1, actual=[], expected={"x": 5})]))

    def test_fail_closed_for_unknowns_restarts_and_duplicate_times(self):
        for gap in ("ns=2 RESET scope=m", "ns=2.003 START scope=m clock=k sample=pre", "ns=2 FLUSH", "ns=2 GO", "truncated",
                    probe("2.003", "start=1"), probe("2.003", "done=1"),
                    probe("2.003", "rst_n=x"), probe("2.003", "active=0"),
                    probe("2.003", "txn=4"), probe("2.003", "cursor=x"),
                    probe("2.003", "cursor=z", "post"), WAIT, POST):
            with self.subTest(gap=gap):
                self.assertFalse(early_state.review(rows(WAIT, gap, POST)))
        self.assertTrue(early_state.review(rows(WAIT, "ns=2 RESET scope=m.other", POST)))
        self.assertFalse(early_state.review(rows(WAIT, "gap", POST)[::2]))
        for key in ("weak_time_field", "clipped", "truncated", "unterminated"):
            trace = rows(WAIT, POST)
            trace[0][key] = True
            self.assertFalse(early_state.review(trace))

    def test_owner_scope_cycle_and_channel_ambiguity(self):
        for before, after in [
            (WAIT + " cycle=2", POST + " cycle=3"), (WAIT + " cycle=2", LATER + " cycle=4"),
            (WAIT + " txn=a", POST + " txn=b"), (WAIT + " txn=a", POST),
            (WAIT + " tag=unknown", POST), (WAIT + " rid=1", POST + " rid=2"),
            (WAIT + " edge=posedge", POST + " edge=negedge"), (WAIT, POST.replace("k=k", "k=j")),
            (WAIT, POST.replace("m.pipe", "n.pipe")), (WAIT, POST.replace("ns=", "ps=")),
            (WAIT, POST.replace("2.01", "1")), (WAIT + " count=4", POST + " count=5"),
            (WAIT + " fire=1", POST), (WAIT + " fire=x", POST),
            (WAIT + " wr_valid=1 wr_ready=1", POST), (WAIT.replace("ready=0", "ready=1"), POST),
            (WAIT.replace("valid=1", "valid=0"), POST), (WAIT.replace("ready=0", "ready=x"), POST),
            (WAIT.replace("pre", "post"), POST), (WAIT.replace("cursor=7", "cursor=x"), POST),
            (WAIT, POST.replace("cursor=10", "cursor=7")), (WAIT, POST.replace("cursor", "next_cursor")),
        ]:
            with self.subTest(before=before, after=after):
                self.assertFalse(early_state.review(rows(before, after)))

    def test_references_are_not_explanations(self):
        trace = rows(WAIT, POST, LATER)
        header = "| 日志行 | 描述 |\n|---|---|\n"
        for text in ("L1-L3", "L2 是正常启动。", "L2 cursor=10，L3 才是首次异常。",
                     "L2 error=0", "L2 未见异常", "L2 无错误", "L2 并未出错",
                     header + "|2|状态采样|\n|3|出现异常|", "L2 未出现异常", "L2 未发生状态变化"):
            self.assertTrue(early_state.hint(early_state.review(trace, text)), text)
        for text in ("L2 阻塞期间状态改变", header + "|2|反压下异常推进|", "L2 cursor 提前推进"):
            self.assertFalse(early_state.hint(early_state.review(trace, text)), text)

    def test_do_not_backtrack_from_future_changes_or_ambiguous_assignments(self):
        data = rows(probe(1, "cursor=7"), WAIT, POST)
        self.assertFalse(early_state.review(data, "L1 首次异常 cursor=7"))
        self.assertFalse(early_state.review(data[:2], "L2 首次异常 cursor=7\nL2 首次异常 cursor=9"))

    def test_fixed_vocabulary_feedback_and_bounded_result(self):
        data = rows(*(probe(i, f"expected=1 actual=2 txn={i}") for i in range(1, 513)))
        result = early_state.review(iter(data))
        self.assertEqual(len(result["items"]), 3)
        self.assertEqual(result["omitted"], 509)
        self.assertLess(len(json.dumps(result)), 2200)
        for item in result["items"]:
            item.update(field="SENTINEL", start_line=True, post_line=-5, later_line="SENTINEL")
        text = early_state.hint(result)
        for unsafe in ("SENTINEL", "True", "-5"):
            self.assertNotIn(unsafe, text)
        self.assertFalse(early_state.hint({}))
