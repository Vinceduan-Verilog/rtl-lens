"""Exercise review through the source index and public capture API."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

import protocol
import test_diagnosis
from test_assertion_inputs32 import RTL
from test_reverse_transaction import read, write, STALL

_SAMPLE = "ns=1 EVENT scope=node clock=clk sample=pre valid=1 ready=1\n"
_CASE = dict(draft="state == DONE && d == STOP |-> offset < 0", module="packet",
             healthy={"state": 5, "d": 9, "offset": 128})


class Joined(unittest.TestCase):
    def ask(self, text=_SAMPLE, reader=None, **args):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.reader = reader or SimpleNamespace()
        log = Path(temp.name, "sample.log")
        log.write_bytes(text.encode("utf8"))
        protocol.attach(self.reader, log)
        out = protocol.invoke(self.reader, "transaction_chain", {"answer_review": args})
        self.assertLessEqual(len(protocol.encode(out).encode()), protocol.MAX_BYTES)
        return out

    def index(self, *sources):
        design = test_diagnosis.Diagnosis()
        design.setUp()
        self.addCleanup(design.doCleanups)
        for i, code in enumerate(sources):
            design.write("unit%d.sv" % i, code)
        return design.build(mode="units")

    def test_constant_width_and_ambiguity(self):
        reader = self.index(RTL)
        out = self.ask(reader=reader, **_CASE)
        self.assertEqual(out["semantics"]["healthy"], "satisfied")
        self.assertIn("pre.DONE=3'h5", out["inputs"]["filled"])
        self.assertNotIn("function automatic", str(out))
        (reader.root / "unit0.sv").write_bytes(b"changed")
        for reader in (reader, self.index(RTL, RTL), self.index(RTL + " " * 262144)):
            out = self.ask(reader=reader, **_CASE)
            self.assertEqual(out["semantics"]["healthy"], "unknown")
            self.assertTrue(out["inputs"]["warnings"])

    def test_bounds_and_assumed_disable(self):
        for args in (dict(module="../rtl", draft="a |-> b"), dict(assume_enabled=1),
                     dict(fields=None), dict(fields=[]), dict(module="x")):
            with self.assertRaises(ValueError):
                self.ask(**args)
        out = self.ask(draft="disable iff (!rst_n) valid |=> ready", assume_enabled=True,
                       healthy={"pre": {"valid": 1}, "next": {"ready": 1}})
        self.assertEqual(out["semantics"]["healthy"], "unknown")
        self.assertEqual(out["semantics"]["conditional_healthy"], "satisfied")
        self.assertEqual(len(out["inputs"]["assumptions"]), 2)
        self.assertEqual(self.ask(draft="L999 缺证据")["unverified_lines"], [999])

    def test_candidates_are_never_measured(self):
        out = self.ask(draft="en |-> out == {16'd0,base} + $signed(params[3][31:16])")
        self.assertEqual(out["examples"]["status"], "candidate")
        self.assertEqual(out["semantics"]["healthy"], "not_supplied")
        self.assertEqual(out["status"], "review_required")
        self.assertFalse(out["submission"]["conflicts"])

    def test_fields(self):
        claim = dict(value=98, hi=6, lo=4, expected=5)
        out = self.ask(fields=[claim], draft="错误位图 = (6 << 7) | 2 = 0x62。")
        self.assertEqual(out["bits"]["checked"], 2)
        self.assertIn("bits", out["submission"]["conflicts"])
        self.assertEqual(self.ask(fields=[dict(claim, expected=6)])["bits"]["matched"], 1)

    def test_parenthesized_conditional_checks_monitor_clock(self):
        raw = _SAMPLE + _SAMPLE.replace("ns=1", "ns=11")
        out = self.ask(raw, assertion=dict(line=1, operator="|=>", period=20,
                                          property_text="valid |=> (x ? y : z)"))
        self.assertEqual(out["assertion"]["period_check"]["status"], "conflict")
        self.assertNotIn("evaluation_time", out["assertion"])

    def test_unsupported_property_still_checks_monitor_clock(self):
        raw = _SAMPLE + _SAMPLE.replace("ns=1", "ns=11")
        out = self.ask(raw, assertion=dict(line=1, operator="|=>", period=20,
                                          property_text="valid |=> fn(y)"))
        check = out["assertion"]["period_check"]
        self.assertEqual(check["status"], "conflict")
        self.assertEqual(check["scope"], "Monitor clock only. SVA clock unverified.")
        self.assertNotIn("evaluation_time", out["assertion"])

    def replay(self, item):
        call = item["call"]
        rows = protocol.invoke(self.reader, call["name"], call["arguments"])["rows"]
        self.assertTrue(set(item["lines"]).issubset(r["line"] for r in rows))

    def test_followup(self):
        raw = "\n".join([write(1, 2), read(2, 2, STALL), read(3, 2)]) + "\n"
        out = self.ask(raw, draft="L1 L3", anchor=3, consume_lines=[3])
        item = out["followup"]["items"][0]
        self.assertEqual(item["stage"], "wait")
        self.assertEqual(item["controls"]["2"]["ready"], "0")
        self.replay(item)
        out = self.ask(raw, draft="L1 L2 数据可见但未消费 L3", anchor=3)
        self.assertNotIn("wait", [i["stage"] for i in out["followup"]["items"]])

    def test_paging(self):
        for text, refs in (("X ns=33 load=1\nX ns=1 load=1\n", [1, 2]),
                           ("X ns=1 load=1\n" * 33, [33]), ("X ns=0.0000001 load=1\n", [1])):
            item = self.ask(text, draft="未写", lines=refs)["followup"]["items"][0]
            self.replay(item)
        out = self.ask("X ns=1 load=1\n" * 550, draft="未写", lines=[39])
        self.assertNotIn("call", out["followup"]["items"][0])
        out = self.ask(draft="未写", channels=[dict(line=1, channel="a"), dict(line=99, channel="b")])
        self.assertEqual(out["followup"]["items"][0]["requested"], [[1, "a"]])

    def test_barrier(self):
        for mid in ("RESET ns=2 rst_n=0", "FLUSH ns=2 flush=1", "ns=2 A B"):
            raw = "X ns=1 load=1\n" + mid + "\n" + _SAMPLE.replace("ns=1", "ns=3")
            out = self.ask(raw, draft="L3", consume_lines=[3])
            self.assertNotIn("neighbor", [i["stage"] for i in out["followup"]["items"]])

    def test_ambiguous_interface_and_late_candidate(self):
        out = self.ask(_SAMPLE.rstrip() + " in_ready=1\n", draft="L1", consume_lines=[1])
        first = out["followup"]["items"][0]
        self.assertIn("default", first["choices"])
        self.replay(first)
        raw = "\n".join([write(1, 2), read(2, 2, STALL), read(3, 2),
                         "ns=3.01 FLAGS scope=node clock=dst phase=post done=1"]) + "\n"
        out = self.ask(raw, draft="L4", anchor=4)
        items = {i["stage"]: i for i in out["followup"]["items"]}
        self.assertEqual(items["candidate_wait"]["lines"], [2])
        self.assertNotIn("consume", out["reverse"])
        self.replay(items["candidate_wait"])
