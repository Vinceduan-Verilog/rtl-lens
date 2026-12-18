"""Cross-check the public review surface with small, unrelated fixtures."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import protocol


def sample(ts, fields="", phase="pre", clock="d", scope="node"):
    return f"ps={ts} BUS scope={scope} clock={clock} sample={phase} {fields}"


class TimingReview(unittest.TestCase):
    def ask(self, *events, **params):
        with TemporaryDirectory() as folder:
            reader = SimpleNamespace()
            file = Path(folder, "events.log")
            file.write_text("\n".join(events) + "\n", encoding="utf-8")
            protocol.attach(reader, file)
            result = protocol.invoke(reader, "transaction_chain", {"answer_review": params})
            self.assertLessEqual(len(protocol.encode(result).encode()), protocol.MAX_BYTES)
            return result

    def timing(self, *events, **params):
        spec = dict({"line": 1, "operator": "|=>"}, **params)
        return self.ask(*events, assertion=spec)["assertion"]

    def test_not_next_printed_line(self):
        events = (
            sample(10, "sum=8"), sample("10.1", "sum=8", "post"),
            sample(12, "sum=9", clock="p"), sample(14, "sum=9", scope="other"),
            sample(14, "sum=8"), sample(18, "sum=9"),
        )
        unknown = self.timing(*events)
        self.assertEqual(unknown["offset_cycles"], 1)
        self.assertNotIn("evaluation_time", unknown)
        late = self.timing(*events, period=4, claimed_time="10.1", field="sum", expected=9)
        self.assertEqual(late["status"], "contradicted")
        self.assertEqual(late["sample_lines"], [5])
        self.assertEqual(late["conditional_failure_time"], "14")
        self.assertEqual(late["comparison"], "mismatch")
        equal = self.timing(*events, period=4, delay=1, field="sum", expected="0x09")
        self.assertEqual(equal["comparison"], "equal")
        self.assertNotIn("conditional_failure_time", equal)

    def test_enable_after_nba(self):
        args = dict(operator="|->", period=5, claimed_time=40)
        same = self.timing(sample(40), **args)
        self.assertTrue(same["claimed_time_matches"])
        out = self.timing(sample(40), enable_after=1, **args)
        self.assertEqual((out["trigger_time"], out["evaluation_time"]), ("45", "45"))
        self.assertFalse(out["claimed_time_matches"])
        self.assertNotIn("conditional_failure_time", out)

    def test_no_guess_from_sparse_or_conflicting_samples(self):
        for tail in [
            [sample(77, "q=0")], [sample(12, "q=0", "post")],
            [sample(12, "q=1"), sample(12, "q=0")],
            [sample(12, "q=0 edge=negedge")], [sample(12, "q=x")],
        ]:
            with self.subTest(tail=tail):
                result = self.timing(sample(10), *tail, period=2, field="q", expected=1)
                self.assertEqual(result["comparison"], "unknown")

    def test_reset_and_report_are_not_evidence(self):
        for row in [
            sample(1, "rst_n=0"), sample(1, "flush=1"), sample(1, "severity=ERROR"),
            sample(1, "phase=post"), sample(1).replace("BUS", "FATAL"),
            sample(1, "domain=other"), sample(1, "rst=x"), sample(1, phase="post"),
        ]:
            with self.subTest(row=row):
                self.assertEqual(self.timing(row, period=2)["status"], "unknown")
        interrupted = self.timing(
            sample(1), sample(2, "rst_n=0"), sample(3, "q=0"), period=2,
            field="q", expected=1, claimed_time=1,
        )
        self.assertEqual(interrupted["status"], "unknown")
        self.assertNotIn("claimed_time_matches", interrupted)

    def test_explicit_cycles_do_not_count_printed_lines(self):
        rows = [sample(10, "cycle=30"), sample(11, "cycle=31", clock="s"),
                sample(19, "cycle=31 q=0"), sample(20, "cycle=33 q=0")]
        out = self.timing(*rows, expected=1, field="q")
        self.assertEqual(out["conditional_failure_time"], "19")
        self.assertIn("cycle", out["basis"])
        self.assertNotIn("evaluation_time", self.timing(*rows, period=3))
        self.assertNotIn("evaluation_time", self.timing(*rows, sample(21, "cycle=31")))
        self.assertNotIn("evaluation_time", self.timing(*rows, delay=1))
        self.assertNotIn("evaluation_time", self.timing(sample(1, "stage=post"), period=4))

    def test_combined_budget_retains_verdict(self):
        names = ["n" + str(i) * 63 for i in range(8)]
        huge = "0x" + "f" * 64
        line = sample(1, "valid=1 ready=1 data=0 " + " ".join(k + "=0" for k in names))
        result = self.ask(
            line, draft="|日志行|时刻(ps)|data|\n|---|---|---|\n" +
            (f"|1|2|{huge}|\n" * 18) + "\n" + "0x11=25。" * 250,
            channels=[dict(line=1, channel="x" + str(i) * 30) for i in range(10)],
            lines=list(range(2, 34)), anchor=1, consume_lines=list(range(40, 62)),
            values=[dict(line=1, field=k, value=huge) for k in names],
            assertion=dict(line=1, operator="|=>", period=5, claimed_time=1),
        )
        self.assertEqual(result["status"], "contradicted")
        self.assertEqual(result["table"]["status"], "contradicted")
        self.assertEqual(result["numbers"]["status"], "contradicted")
        self.assertFalse(result["assertion"]["claimed_time_matches"])
        self.assertEqual(len(result["values"]), 8)

    def test_fractional_period_without_float_roundoff(self):
        r = self.timing(sample("10000000000000.000000000000000001"),
                        period="0.000000000000000002", enable_after=1, delay=3)
        self.assertEqual(r["evaluation_time"], "10000000000000.000000000000000011")

    def test_invalid_schema(self):
        for params in [
            {"anchor": False}, {"channels": []},
            {"channels": [{"line": 1, "channel": "a.b"}]},
            {"channels": [{"line": 1, "channel": c} for c in ("b", "B")]},
            {"channels": [{"line": 1, "channel": "b"}], "consume_lines": list(range(1, 33))},
            {"assertion": {}}, {"assertion": False},
        ]:
            with self.subTest(params=params), self.assertRaises(ValueError):
                self.ask(sample(1), **params)
        for patch in [
            {"line": True}, {"operator": "->"}, {"period": "1ns"}, {"period": 0},
            {"period": 1.5}, {"claimed_time": -1}, {"expected": 0}, {"field": "x"},
            {"expected": True, "field": "x"}, {"delay": True}, {"enable_after": 2},
        ]:
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                self.timing(sample(1), **patch)

    def test_review_together(self):
        result = self.ask(
            "ps=1 WRITE scope=node.rx domain=s sample=pre wp=0 valid=1 ready=1 data=33",
            "ps=2 READ scope=node.rx domain=d sample=pre rp=0 valid=1 ready=0 data=33",
            "ps=3 READ scope=node.rx domain=d sample=pre rp=0 valid=1 ready=1 data=33",
            "ps=3 STATE scope=node domain=d sample=post done=1",
            sample(4, "bvalid=1 bready=1 awvalid=1 awready=0 addr=0x100009"),
            "ps=6 WRITE scope=node.rx domain=s sample=pre wp=1 valid=1 ready=1 data=5",
            "ps=7 READ scope=node.rx domain=d sample=pre rp=1 valid=1 ready=1 data=5",
            anchor=3, lines=[3, 4],
            channels=[dict(line=5, channel=c) for c in ("b", "aw")],
            draft="|日志行|时刻(ps)|addr|\n|---|---|---|\n|5|4|0x10009|",
            assertion=dict(line=5, operator="|=>", period=3, claimed_time=4),
        )
        self.assertEqual(result["reverse"]["write"]["line"], 1)
        self.assertIn(2, result["reverse"]["missing_lines"])
        self.assertEqual(result["consumption"]["counts"],
                         {"supported_on_samples": 1, "contradicted": 1})
        self.assertEqual(result["table"]["status"], "contradicted")
        self.assertEqual(result["assertion"]["evaluation_time"], "7")
        self.assertEqual(result["status"], "contradicted")

    def test_untrusted_page_is_inconclusive(self):
        result = self.ask(
            sample(1, "valid=1 ready=1"), "ns=2 X", anchor=1,
            channels=[dict(line=1, channel="default")],
            assertion=dict(line=1, operator="|->", field="ready", expected=0),
            draft="|行号|ready|\n|---|---|\n|1|0|",
        )
        self.assertEqual(result["assertion"]["status"], "unknown")
        self.assertEqual(result["consumption"]["status"], "inconclusive")
        self.assertEqual(result["reverse"]["status"], "partial")
        self.assertEqual(result["table"]["checked"], 0)
        self.assertEqual(result["status"], "review_required")
