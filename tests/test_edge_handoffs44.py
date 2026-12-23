"""Synthetic clocked monitors only. A suggestion never identifies a transaction."""
import unittest

import event_landmarks
import test_edge_handoffs37
import test_submission31
from test_reverse_transaction import rows


def sample(tick, gates, scope="port", event="MON", phase="pre"):
    return f"ps={tick} {event} scope={scope} clock=clk edge=posedge sample={phase} {gates}"


class EdgeCorrections(unittest.TestCase):
    def review(self, draft, *rows):
        result = test_edge_handoffs37.LocalEdges().run_audit(draft, *rows)
        return result.get("handoffs", {}).get("corrections", [])

    def test_wait_and_accept_are_individual_samples(self):
        for text, gates, channel in [
            ("内部接纳", "stage_fire=", "stage"),
            ("AW 握手", "wvalid=1 wready=1 awvalid=1 awready=", "aw"),
            ("已出队", "q_empty=0 q_pop=", "q"),
            ("已消费", "valid=1 ready=", "default"),
        ]:
            rows = [sample(t, gates + str(int(t == 18))) for t in (12, 16, 18)]
            with self.subTest(text=text):
                issue, = self.review("L1 " + text, *rows)
                self.assertEqual((issue["kind"], issue["channel"], issue["candidate_line"],
                                  issue["candidate_time"]), ("blocked", channel, 3, "18"))
                self.assertFalse(self.review("L3 " + text, *rows))
                self.assertFalse(self.review("L1 尚未" + text, *rows))

    def test_no_skip_past_uncertain_or_changed_item(self):
        start = sample(10, "valid=1 ready=0 data=5 id=8")
        end = sample(30, "valid=1 ready=1 data=5 id=8")
        for middle in ["gap", sample(20, "rst_n=0"), sample(20, "valid=1 ready=X"),
                       sample(20, "valid=1 ready=0 id=9"), sample(20, "valid=1 ready=0 data=6"),
                       sample(20, "valid=1 ready=1 data=5 id=8"), start]:
            result = self.review("L1 已消费", start, middle, end)
            self.assertNotIn(3, [i.get("candidate_line") for i in result], middle)

    def test_same_time_never_supplies_a_missing_gate(self):
        bus = sample(15, "awvalid=1 awready=1", "axi")
        local = sample(15, "issue_fire=1", "engine")
        queue = sample(15, "pop=1 empty=0", "buffer")
        for text, expected in [("内部消费", 2), ("已出队", 3)]:
            issue, = self.review("L1 " + text, bus, local, queue)
            self.assertEqual((issue["kind"], issue["candidate_line"]), ("different_source", expected))
        for peer in [queue.replace("empty=0", ""), queue.replace("clk", "slower"),
                     queue.replace("posedge", "negedge"), queue.replace("15", "16"),
                     queue.replace("pre", "post"), queue.replace("pop=1", "pop=0")]:
            self.assertFalse(self.review("L1 已出队", bus, peer))
        self.assertFalse(self.review("L1 已出队", bus, queue, queue.replace("buffer", "other")))
        self.assertFalse(self.review("L1 AW 握手，L2 内部消费。", bus, local))

    def test_post_is_not_an_acceptance_gate_in_either_client(self):
        rows = [sample(9, "pop=1 empty=0"), sample(9, "pop=0 empty=1", phase="post")]
        draft = "L2 已出队。"
        issue, = self.review(draft, *rows)
        self.assertEqual((issue["kind"], issue["candidate_line"]), ("post_sample", 1))
        response = test_submission31.Submission().ask("\n".join(rows) + "\n", draft=draft)
        self.assertEqual(response["handoffs"]["corrections"], [issue])
        self.assertNotIn("candidate_line", self.review(draft, rows[0].replace("9", "8"), rows[1])[0])

    def test_fifo_r_is_not_an_independent_bus_transfer(self):
        local = sample(4, "issue_fire=1", "engine")
        wait = sample(6, "rvalid=1 rready=1 empty=1", "buf", "FIFO")
        accept = sample(8, "rvalid=1 rready=1 empty=0", "buf", "FIFO")
        issue, = self.review("L2 已出队", local, wait, accept)
        self.assertEqual((issue["kind"], issue["candidate_line"]), ("blocked", 3))
        audit = test_edge_handoffs37.LocalEdges().run_audit("L3 已出队", local, wait, accept)
        self.assertNotIn("handoffs", audit)
        for text in ["L2 出队请求", "L2 出队条件", "L2 是否出队？", "L2 尚未出队",
                     "L2 若出队", "L2 出队前", "L2 可能出队", "L2 出队失败"]:
            self.assertFalse(self.review(text, local, wait, accept))

    def test_mixed_fifo_and_independent_bus_gates(self):
        for name in ("aw", "ar", "b"):
            def mixed(t, empty, ready, extra=""):
                fields = (f"rvalid=1 rready=1 empty={empty} {name}valid=1 "
                          f"{name}ready={ready}{extra}")
                return sample(t, fields, event="FIFO")

            wait, read = mixed(1, 1, 0), mixed(2, 0, 1)
            gates = event_landmarks.locate(rows(wait, read))["pre_gate_samples"]
            self.assertEqual(gates, {name: [2]})
            for action, channel in [("已出队", "r"), (name.upper() + " 握手", name)]:
                correction, = self.review("L1 " + action, wait, read)
                self.assertEqual((correction["candidate_line"], correction["channel"]), (2, channel))
            self.assertFalse(self.review("L2 已出队", wait, read))
            for uncertain in (mixed(1, "x", 1), mixed(1, 1, 1, " valid=1 ready=1"),
                              mixed(1, 1, 1, " wvalid=1 wready=1")):
                self.assertFalse(self.review("L1 已出队", uncertain, read))
                gates = event_landmarks.locate(rows(uncertain, read))["pre_gate_samples"]
                self.assertEqual(gates, {name: [1, 2]})

    def test_all_three_leads_need_consistent_identity_and_clock_history(self):
        wait = sample(9, "valid=1 ready=0")
        pre = sample(12, "valid=1 ready=1")
        post = sample(12, "valid=1 ready=0", phase="post")
        bus = sample(12, "awvalid=1 awready=1", "chip.tx")
        local = sample(12, "issue_fire=1", "chip.engine")
        for draft, a, b, line in [("L1 已接纳", wait, pre, 2), ("L2 已接纳", pre, post, 1),
                                  ("L1 内部接纳", bus, local, 2)]:
            good = self.review(draft, a + " epoch=3 cycle=8",
                               b + (" epoch=3 cycle=9" if a == wait else " epoch=3 cycle=8"))
            self.assertEqual(good[0]["candidate_line"], line)
            for one, two in [("epoch=3", "epoch=4"), ("generation=1", "generation=2"),
                             ("inst=first", "inst=second"), ("instance_id=x", "instance_id=x"),
                             ("id=x", "id=x"), ("slot=z", "slot=z"), ("txn=1", ""),
                             ("cancel=1", "cancel=1"), ("cancel=x", ""), ("", "abort=1"),
                             ("cycle=x", "cycle=x"), ("cycle=2", "cycle=4")]:
                with self.subTest(draft=draft, one=one, two=two):
                    result = self.review(draft, a + " " + one, b + " " + two)
                    self.assertFalse(any("candidate_line" in x for x in result))
        for peer in ("other.engine", "chip.other.engine"):
            self.assertFalse(self.review("L1 内部接纳", bus, local.replace("chip.engine", peer)))
        for draft, a, b in [("L1 已消费", wait, pre), ("L2 已消费", pre, post)]:
            result = self.review(draft, a, b.replace("scope=port", "scope=neighbor"))
            self.assertNotIn("candidate_line", result[0])

    def test_reuse_after_withdrawal_or_cancellation(self):
        wait = sample(9, "valid=1 ready=0 epoch=1 data=7")
        read = sample(14, "valid=1 ready=1 epoch=1 data=7")
        for gap in (sample(11, "valid=0 ready=1 epoch=1 data=7"),
                    sample(11, "valid=1 ready=0 epoch=2 data=7"),
                    sample(11, "epoch=2", phase="post"),
                    sample(11, "valid=1 ready=0 epoch=1 data=7 cancel=1"),
                    sample(11, "valid=1 ready=0 epoch=1 data=x"),
                    sample(11, "cancel=1", event="CANCEL"), "ps=11 ABORT"):
            issue, = self.review("L1 已消费", wait, gap, read)
            self.assertEqual(issue["kind"], "blocked")
            self.assertNotIn("candidate_line", issue, gap)
        ok, = self.review("L1 已消费", wait, wait.replace("ps=9", "ps=11"), read)
        self.assertEqual(ok["candidate_line"], 3)

    def test_later_sample_cannot_drop_the_blocking_gate(self):
        for start, end in (("valid=1 ready=0", "fire=1"),
                           ("valid=1 ready=0", "pop=1 empty=0"),
                           ("rvalid=1 rready=1 empty=1", "rvalid=1 rready=1"),
                           ("valid=1 ready=0 data=x", "valid=1 ready=1 data=x")):
            issue, = self.review("L1 已消费", sample(4, start), sample(7, end))
            self.assertEqual(issue["kind"], "blocked")
            self.assertNotIn("candidate_line", issue)

    def test_negative_conditional_and_disputed_statements_are_not_claims(self):
        wait = sample(10, "valid=1 ready=0")
        read = sample(12, "valid=1 ready=1")
        for draft in ("L1 没消费", "L1 无接纳", "L1 取消握手", "L1 拒绝接纳", "L1 消费=0",
                      "L1 预期握手", "L1 应当消费", "L1 消费端", "L1 是握手机会", "// L1 已消费",
                      "L1 never accepted", "L1 handshake failed", "L1 已消费。\nL1 未消费。",
                      "L1 wasn't accepted", "L1 防止重复消费", "L1 消费侧", "L1 别当作握手"):
            self.assertFalse(self.review(draft, wait, read), draft)
        for draft in ("L1 accepted", "L1 已消费 fire=1", "L1 内部消费 issue_fire=1"):
            self.assertTrue(self.review(draft, wait, read))

    def test_summary_is_not_an_event_on_the_first_listed_line(self):
        wait = sample(10, "valid=1 ready=0")
        read = sample(12, "valid=1 ready=1")
        for draft in ("L1/2/5/8 已核对，两处消费沿均有证据", "L1 / 2 发生握手",
                      "L1、2 已消费", "日志第1行、2、5 已消费", "L1／L2 接纳",
                      "L1 消费沿", "L1 消费时刻", "L1 接纳的时刻", "L1 握手 边沿",
                      "L1 handshake time", "L1 handshake edge"):
            self.assertFalse(self.review(draft, wait, read), draft)
        for draft in ("L1 已消费。", "L1 完成握手", "L1 接纳成功", "L1，10 ps 已消费"):
            self.assertEqual(self.review(draft, wait, read)[0]["candidate_line"], 2)

    def test_bus_only_ids_restore_proximity_but_not_an_identity_match(self):
        local = sample(1, "issue_fire=1", "chip.src")
        bus = sample(2, "awvalid=1 awready=1", "chip.bus")
        audit = test_edge_handoffs37.LocalEdges().run_audit
        for name in ("awid", "ar_id", "rid", "wid", "bid"):
            tagged = bus + f" {name}=0x3"
            pair = audit("L2 内部消费", local, tagged)["handoffs"]
            self.assertEqual(pair["check_lines"], [1, 2], name)
            simultaneous = tagged.replace("ps=2", "ps=1")
            self.assertFalse(self.review("L2 内部消费", local, simultaneous))
            issue, = self.review("L2 内部消费", local + f" {name}=3", simultaneous)
            self.assertEqual(issue["kind"], "different_source")
        for a, b in [("", "awid=x"), ("", "awid=unknown"), ("", "awid=word"),
                     ("", "id=3"), ("", "epoch=2"), ("", "inst=src"),
                     ("awid=1", "awid=2"), ("aw_id=1", "awid=2")]:
            result = audit("L2 内部消费", local + " " + a, bus + " " + b)
            self.assertNotIn("handoffs", result, (a, b))

    def test_fifo_flags_are_directional_and_axi_controls_are_independent(self):
        r, w = "rvalid=1 rready=1 ", "wvalid=1 wready=1 "
        for fields, expected in [(r + "full=1", ["r"]), (w + "empty=1", ["w"]),
                                 (r + w + "full=7 aw_pop=1 aw_empty=0", ["r", "w"]),
                                 (r + "empty=1 rresp=0", ["r"]),
                                 (w + "full=1 wstrb=15", ["w"]),
                                 (r + "empty=1", []), (w + "full=1", []),
                                 (r + "empty=1 rp=3", []), (w + "wp=3 full=7", [])]:
            with self.subTest(fields=fields):
                data = rows(sample(1, fields), sample(2, fields))
                gates = event_landmarks.locate(data).get("pre_gate_samples", {})
                self.assertEqual(gates, {key: [1, 2] for key in expected})
                for key in expected:
                    wait = fields.replace(key + "ready=1", key + "ready=0")
                    issue, = self.review("L1 " + key + " 握手", sample(1, wait), sample(2, fields))
                    self.assertEqual(issue["candidate_line"], 2)
