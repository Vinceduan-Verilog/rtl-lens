"""Exercise joined draft checks via the public MCP API and the actual byte limit."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import protocol
from test_reverse_transaction import STALL, read, write

_CLOCK = (
    "ps=100 BUS scope=p clock=clk sample=pre cycle=10 fire=1 q=0\n"
    "ps=101 STATE scope=p clock=clk sample=post q=1\n"
    "ps=110 BUS scope=p clock=clk sample=pre cycle=11 fire=0 q=1\n"
)
_IMP = "fire |=> q"


class Submission(unittest.TestCase):
    def ask(self, raw=_CLOCK, **params):
        with TemporaryDirectory() as folder:
            reader = SimpleNamespace()
            file = Path(folder, "events.log")
            file.write_bytes(raw.encode("utf8"))
            protocol.attach(reader, file)
            result = protocol.invoke(reader, "transaction_chain", {"answer_review": params})
            self.assertLessEqual(len(protocol.encode(result).encode()), protocol.MAX_BYTES)
            return result

    def test_timing_and_prose_disagree_despite_correct_request(self):
        result = self.ask(
            draft="日志第 1 行触发。故障时在 ps=100 求值。0x12 ≥ 0x31。",
            assertion=dict(line=1, operator="|=>", period=10, property_text=_IMP, claimed_time=110),
            healthy=dict(pre=dict(fire=1), next=dict(q=1)),
        )
        self.assertTrue(result["assertion"]["claimed_time_matches"])
        self.assertEqual(result["semantics"]["healthy"], "satisfied")
        self.assertEqual(result["submission"]["conflicts"], ["prose"])
        self.assertEqual(result["status"], "contradicted")
        self.assertEqual({i["kind"] for i in result["prose"]["issues"]},
                         {"evaluation_time", "arithmetic"})

    def test_healthy_case_separate_from_fault_capture(self):
        result = self.ask(draft="```sv\nassert property (take && live[i] |-> owned[i]);\n```",
                          healthy={"pre": {"take": 1, "live": 2, "owned": 4, "i": 1}})
        self.assertEqual(result["semantics"]["binding"], "draft")
        self.assertEqual(result["semantics"]["healthy"], "violated")
        self.assertEqual(result["submission"]["status"], "revise")
        self.assertEqual(result["status"], "contradicted")
        for enabled, observed in ((0, "vacuous"), (1, "unknown")):
            result = self.ask(draft=_IMP, healthy={"pre": {"fire": enabled}})
            self.assertEqual(result["semantics"]["healthy"], observed)
            self.assertEqual(result["status"], "review_required")
            self.assertEqual(result["submission"]["status"], "review")

    def test_signed_risk_and_correct_extension(self):
        prefix = "en |-> sum == {8'd0, n} + "
        healthy = dict(en=1, n="8'd12", off="8'hfc", sum="16'd8")
        unsafe = prefix + "$signed(off[7:0])"
        out = self.ask(draft=unsafe, healthy=healthy)
        self.assertEqual(out["semantics"]["status"], "counterexample")
        self.assertTrue(out["semantics"]["warnings"])
        self.assertEqual(self.ask(draft=unsafe)["semantics"]["status"], "risk")
        fixed = self.ask(draft=prefix + "{{8{off[7]}}, off[7:0]}", healthy=healthy)
        self.assertEqual(fixed["semantics"]["healthy"], "satisfied")
        self.assertEqual(fixed["status"], "review_required")

    def test_draft_clock_or_expression_replaced(self):
        for other in ("fire |=> !q", "@(negedge clk) fire |=> q", "fire |-> q"):
            result = self.ask(draft=other, assertion=dict(line=1, operator="|=>", property_text=_IMP))
            self.assertEqual(result["semantics"]["binding"], "different_text")
            self.assertIn("Draft differs", result["submission"]["actions"][0])
        out = self.ask(draft="(fire) |=> (q);", assertion=dict(
            line=1, operator="|=>", property_text=_IMP))
        self.assertEqual(out["semantics"]["binding"], "same_expression")

    def test_citations_in_args_do_not_fill_the_draft(self):
        raw = "\n".join((write(1, 2), read(2, 2, STALL), read(3, 2))) + "\n"
        v = self.ask(raw, draft="L3 已接纳。", anchor=3, lines=[1, 2, 3])
        self.assertEqual(v["coverage"]["status"], "gaps")
        self.assertEqual(v["coverage"]["stages"]["wait"]["missing"], [2])
        self.assertEqual(v["coverage"]["stages"]["write"]["missing"], [1])
        self.assertEqual(v["coverage"]["stages"]["consume"]["mentioned"], [3])
        self.assertIn("submission", v)

    def test_unverified_delay_cannot_become_failure_time(self):
        for text, delay, status in [("fire |=> ##1 q", 0, "contradicted"),
                                    ("fire |=> ##[1:2] q", 1, "unknown"),
                                    (_IMP, 1, "contradicted"),
                                    ("a ##1 fire |=> q", 1, "unknown")]:
            out = self.ask(assertion=dict(line=1, operator="|=>", property_text=text,
                                          period=10, delay=delay))
            self.assertEqual(out["assertion"]["status"], status)
            self.assertNotIn("evaluation_time", out["assertion"])
        match = self.ask(assertion=dict(line=1, operator="|=>", property_text="fire |=> ##1 q",
                                        period=10, delay=1))
        self.assertEqual(match["assertion"]["evaluation_time"], "120")

    def test_unknown_temporal_operator_and_wrong_clock(self):
        raw = _CLOCK.replace("clock=clk", "clock=clk edge=posedge")
        for text in ("fire |=> nexttime q", "@(negedge clk) fire |=> q",
                     "@(posedge unrelated) fire |=> q"):
            result = self.ask(raw, assertion=dict(line=1, operator="|=>", property_text=text),
                              draft="故障时在 ps=120 求值。")
            self.assertNotIn("evaluation_time", result["assertion"])
            self.assertEqual(result["status"], "review_required")
        explicit = dict(line=1, operator="|=>", property_text="@(posedge clk) fire |=> q")
        self.assertNotIn("evaluation_time", self.ask(assertion=explicit)["assertion"])
        self.assertEqual(self.ask(raw, assertion=explicit)["assertion"]["evaluation_time"], "110")
        hidden = self.ask(raw, assertion=explicit, draft="The primary SVA is `fire |=> !q`.")
        self.assertEqual(hidden["semantics"]["binding"], "unverified")
        plain = self.ask(raw, assertion=dict(line=1, operator="|=>", period=10),
                         draft="fire |=> nexttime q\nassertion evaluates at 120 ps")
        self.assertEqual(plain["status"], "review_required")
        self.assertEqual(plain["prose"]["checked"], 0)

    def test_bounded_and_ambiguous(self):
        for value in ({}, {"pre": {}}, {"pre": {"x": True}}, {"x": -3}, []):
            with self.assertRaises(ValueError):
                self.ask(healthy=value, draft=_IMP)
        with self.assertRaises(ValueError):
            self.ask(healthy={"q": 1})
        ambiguous = self.ask(draft="```sv\na |-> b\n```\n```sv\nq |=> !b\n```", healthy={"q": 1})
        self.assertEqual(ambiguous["semantics"]["status"], "unknown")
        self.assertEqual(ambiguous["status"], "review_required")
        lots = self.ask(draft=("0xff < 3。0x12 = 1。L1。" * 210)[:4096],
                        healthy={"fire": 1, "q": 0},
                        assertion={"line": 1, "operator": "|->", "property_text": "fire |-> q"})
        self.assertEqual(lots["status"], "contradicted")
        self.assertIn("semantics", lots["submission"]["conflicts"])
