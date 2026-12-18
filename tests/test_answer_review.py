"""Pre-submit evidence review through the public tool, including failure modes."""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import protocol
import test_sampled_cdc as samples


class Review(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "sim.log"
        self.reader = SimpleNamespace()
        self.raw = "\n".join(r["text"] for r in samples.crossing()) + "\nFATAL: tb.sv:7: wrong\n"
        self.attach(self.raw)

    def attach(self, text):
        self.path.write_bytes(text.encode())
        protocol.attach(self.reader, self.path)

    def ask(self, **kwargs):
        out = protocol.invoke(self.reader, "transaction_chain", {"answer_review": kwargs})
        self.assertLessEqual(len(protocol.encode(out).encode()), protocol.MAX_BYTES)
        return out

    def test_disprove_consume_and_count_missing(self):
        v = self.ask(draft="0x1_0000_0008 置 bit40。", lines=[1, 6], consume_lines=[3],
                     values=[{"line": 6, "field": "data", "value": "0x1d"}])
        self.assertEqual(v["status"], "contradicted")
        self.assertEqual(v["numbers"]["status"], "contradicted")
        self.assertEqual(v["consumption"]["status"], "contradicted")
        self.assertEqual(v["chain"]["groups"]["wait"]["missing"], [2, 4, 5])
        self.assertEqual(v["chain"]["groups"]["report"]["missing"], [7])
        self.assertEqual(v["values"][0]["numeric_diff"]["xor_hex"], "0x1")

    def test_mentions_do_not_certify_path(self):
        result = self.ask(lines=list(range(1, 8)), consume_lines=[6],
                          values=[{"line": 6, "field":"data","value":"0x1c"}])
        self.assertEqual(result["chain"]["status"], "all_mentioned")
        self.assertEqual(result["consumption"]["status"], "supported_on_samples")
        self.assertEqual(result["values"][0]["status"], "matched")
        self.assertEqual(result["status"], "review_required")
        self.assertTrue(result["partial"])

    def test_protocol_rejects_invalid(self):
        claim = dict(line=1,field="id",value=1)
        for args in [{},dict(lines=[True]),dict(draft=" "),dict(draft="a"*4097),
                     dict(values=[]),dict(consume_lines=[1,1]),dict(lines=list(range(1,34))),
                     dict(path="no"),dict(values=[dict(claim,value=-1)]),
                     dict(values=[dict(claim,field="a b")]),dict(values=[dict(claim,value=True)])]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.ask(**args)
        with self.assertRaises(ValueError):
            protocol.invoke(self.reader, "transaction_chain", dict(review=True,answer_review=dict(lines=[1])))

    def test_stale_and_provisional(self):
        self.path.write_bytes(b"changed\n")
        result = self.ask(consume_lines=[6])
        self.assertEqual(result["status"], "stale")
        self.assertNotIn("consumption",result)
        self.attach("ns=6 READ domain=a sample=pre valid=1 ready=1 data=4")
        v = self.ask(consume_lines=[1],values=[dict(line=1,field="data",value=2)])
        self.assertEqual(v["unverified_lines"],[1])
        self.assertEqual(v["values"][0]["status"], "unknown")
        self.assertEqual(v["consumption"]["status"], "inconclusive")

    def test_jsonl_bounded_rows(self):
        self.path = self.path.with_suffix(".jsonl")
        row = json.dumps(dict(time=3,event="READ",clock="a",sample="pre",valid=1,ready=1))
        self.attach((row+"\n")*513)
        v=self.ask(lines=[1,513],consume_lines=[513])
        self.assertEqual(v["unverified_lines"],[1])
        self.assertEqual(v["window"]["rows"],512)
        self.assertNotIn("chain",v)
        self.assertEqual(v["consumption"]["status"],"supported_on_samples")

    def test_automatic_advisory(self):
        step = dict(line=3,time=7,event="FIFO",role="consume",fields=dict(valid=0,ready=1))
        v = protocol.invoke(self.reader,"transaction_chain",dict(self_check=[step]))
        self.assertEqual(v["review_evidence"]["consumption"]["status"],"contradicted")
        self.assertIn(6,v["review_evidence"]["chain"]["groups"]["consume"]["missing"])
        self.attach(self.raw + "x\n"*140000)
        v = protocol.invoke(self.reader,"transaction_chain",dict(self_check=[step]))
        self.assertNotIn("review_evidence",v)
