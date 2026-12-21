"""Exercise the public draft-review operation on incomplete and high-width samples."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import protocol

_BASE = "ns=1 TAKE scope=top.q domain=clk sample=pre valid=1 ready=1 data=14"
_LIMIT = (1 << 53) - 1
_CLAIM = {"line": 1, "field": "data", "value": 99}


class ReviewLimits(unittest.TestCase):
    def test_public_budget_reduction_explicitly_preserves_clock_conflict(self):
        from answer_review import _bounded

        data = {"status": "review_required", "assertion": {
            "status": "unknown", "period_check": {"status": "conflict"}, "text": "s" * 1024,
        }}
        reduced = _bounded(data, 512)
        self.assertIn("assertion", reduced["reduced"])
        self.assertEqual(reduced["assertion"]["period_check"]["status"], "conflict")
        tiny = _bounded(reduced, 128)
        self.assertTrue(tiny["partial"])
        self.assertIn("assertion", tiny["reduced"])

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def ask(self, text, ext="log", **args):
        path = self.root / ("sample." + ext)
        path.write_bytes(text.encode())
        reader = SimpleNamespace()
        protocol.attach(reader, path)
        out = protocol.invoke(reader, "transaction_chain", {"answer_review": args})
        self.assertLessEqual(len(protocol.encode(out).encode()), protocol.MAX_BYTES)
        return out

    def unverified(self, text, ext="log"):
        out = self.ask(text, ext, lines=[1], consume_lines=[1], values=[_CLAIM])
        self.assertEqual(out["status"], "review_required")
        self.assertEqual(out["unverified_lines"], [1])
        self.assertEqual(out["consumption"]["status"], "inconclusive")
        self.assertEqual(out["values"][0]["status"], "unknown")
        self.assertNotIn("numeric_diff", out["values"][0])
        return out

    def test_weak_missing_and_conflicting_times(self):
        for tag in ("t=1", "ts=1", "", "ns=1 time=2"):
            with self.subTest(tag=tag):
                self.unverified(_BASE.replace("ns=1", tag) + "\n")

    def test_unterminated_final_edge_is_provisional(self):
        out = self.unverified(_BASE + "\nns=1.00 data=99")
        self.assertTrue(out["window"]["limited"])
        self.assertTrue(out["window"]["provisional_tail"])
        other = self.ask(_BASE + "\nns=1.01 data=99", consume_lines=[1], values=[_CLAIM])
        self.assertEqual(other["consumption"]["status"], "supported_on_samples")
        self.assertEqual(other["values"][0]["status"], "contradicted")
        self.assertEqual(other["values"][0]["numeric_diff"]["observed"]["decimal"], "14")

    def test_mixed_units_and_skipped_records(self):
        for extra in ("ps=2 data=99", "x" * 8193):
            out = self.unverified(_BASE + "\n" + extra + "\n")
            self.assertTrue(out["window"]["limited"])
        item = dict(ns=1, event="TAKE", clock="a", sample="pre", valid=1, ready=1, data=14)
        self.unverified(json.dumps(item) + '\n{"ns":2,"data":0,"data":1}\n', "jsonl")

    def test_missing_physical_line_is_never_rebased(self):
        text = _BASE + "\n" + (_BASE.replace("data=14", "data=99") + "\n") * 512
        out = self.unverified(text)
        self.assertEqual(out["window"]["rows"], 512)
        with patch("evidence._MAX_BYTES", len(_BASE) + 1):
            out = self.unverified("ns=0 probe=0\n" + _BASE + "\n")
            self.assertTrue(out["window"]["limited"])
            self.assertEqual(out["window"]["rows"], 0)

    def test_bind_wide_values_to_unclipped_physical_rows(self):
        wide = (1 << 256) - 1
        first = _BASE.replace("data=14", "pad=" + "q" * 1500 + " data=" + hex(wide))
        second = _BASE.replace("top.q", "peer.q")
        values = [
            dict(_CLAIM, value=bin(wide)),
            dict(_CLAIM, line=2, value=str(wide)),
            dict(_CLAIM, line=2, field="DATA"),
        ]
        out = self.ask(first + "\n" + second + "\n", values=values)
        same, other, absent = out["values"]
        self.assertEqual(same["status"], "matched")
        self.assertEqual(other["numeric_diff"]["observed"]["decimal"], "14")
        self.assertEqual(other["numeric_diff"]["xor_hex"], hex(wide ^ 14))
        self.assertEqual(absent["status"], "unknown")

    def test_unbound_values_never_generate_a_diff(self):
        for replacement in ("data=X", "data=14 data=99", "xdata=14", "data=" + hex(1 << 256)):
            text = _BASE.replace("data=14", replacement) + "\n"
            out = self.ask(text, values=[_CLAIM])
            self.assertEqual(out["values"][0]["status"], "unknown")
            self.assertNotIn("numeric_diff", out["values"][0])
        for bad in (_LIMIT + 1, str(1 << 256), "0b" + "0" * 257, "0xZZ"):
            with self.assertRaises(ValueError):
                self.ask(_BASE + "\n", values=[dict(_CLAIM, value=bad)])

    def test_all_claim_budgets_together(self):
        names = ["v" + str(i) * 63 for i in range(8)]
        a, b = ("0x" + digit * 64 for digit in ("a", "5"))
        values = [dict(line=1, field=k, value=b) for k in names]
        fields = " ".join(k + "=" + a for k in names)
        prefix = _BASE.replace("top.q", "q" * 128).replace("clk", "k" * 64)
        rows = [prefix + " " + fields]
        rows.extend(prefix.replace("ns=1", "ns=" + str(i)) for i in range(2, 7))
        rows += [
            "ns=7 WRITE scope=box.q domain=src sample=pre wp=4 data=17 valid=1 ready=1",
            "ns=8 READ scope=box.q domain=dst sample=pre rp=4 data=17 valid=1 ready=0",
            "ns=9 READ scope=box.q domain=dst sample=pre rp=4 data=17 valid=1 ready=1",
            "ns=10 UVM_ERROR",
            "ns=11 UVM_FATAL",
        ]
        out = self.ask(
            "\n".join(rows) + "\n",
            lines=list(range(_LIMIT - 32, _LIMIT)),
            consume_lines=list(range(1, 7)) + list(range(_LIMIT - 60, _LIMIT - 34)),
            draft=("0x11=25。" * 512)[:4096],
            values=values,
        )
        self.assertEqual(out["status"], "contradicted")
        self.assertEqual(len(out["unverified_lines"]), 58)
        self.assertEqual(len(out["values"]), 8)
        self.assertTrue(all(x["numeric_diff"]["xor_hex"] == "0x" + "f" * 64 for x in out["values"]))
        self.assertGreater(out["numbers"]["omitted_issues"], 0)
        self.assertGreater(out["consumption"]["omitted"], 0)
        self.assertEqual(out["chain"]["groups"]["consume"]["missing"], [9])
