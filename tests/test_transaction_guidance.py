"""Automatic transaction guidance must preserve primary results and scan scope."""

import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import protocol
from navigate import Reader
from transaction_guidance import attach_evidence

HOME = Path(__file__).resolve().parents[1]
DEMO = HOME / "dev" / "ownership"
TEXT = (DEMO / "chain.txt").read_text(encoding="utf8")
KEY = "transaction_evidence"


def size(value):
    return len(protocol.encode(value).encode("utf8"))


class GuidanceTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.log = self.root / "demo.txt"
        self.reader = SimpleNamespace()
        self.bind()

    def bind(self, text=TEXT, mapped=True):
        self.log.write_bytes(text.encode())
        protocol.attach(self.reader, self.log, chain_map=DEMO / "chain.map" if mapped else None)

    def ask(self, name, **options):
        out = protocol.invoke(self.reader, name, options)
        self.assertLessEqual(size(out), protocol.MAX_BYTES)
        return out

    def compare(self, name, **options):
        with patch("transaction_guidance.attach_evidence"):
            baseline = self.ask(name, **options)
        guided = self.ask(name, **options)
        packet = guided.pop(KEY)
        self.assertEqual(guided, baseline)
        self.assertEqual(packet["status"], "found")
        self.assertEqual(packet["next_call"]["name"], "transaction_chain")
        self.assertEqual(packet["requests"]["current"]["accept_line"], 10)
        self.assertTrue(packet["consume_observed"])
        return packet

    def test_static_queries_keep_source_evidence(self):
        db = self.root / "unit.db"
        shutil.copyfile(DEMO / "slots.sv", self.root / "slots.sv")
        subprocess.check_output(
            [
                sys.executable,
                "-IB",
                str(HOME / "lens.py"),
                "index",
                "--db",
                str(db),
                "--root",
                str(self.root),
                "--source",
                "slots.sv",
            ]
        )
        self.reader = Reader(db)
        self.addCleanup(self.reader.db.close)
        self.bind()
        self.compare("debug_start", symptom="busy slot replay mismatch", module="slots")
        self.compare("fault_trace", signal="busy", module="slots")
        self.log.write_bytes(b"replacement")
        self.assertEqual(self.ask("debug_start", symptom="busy")[KEY]["status"], "stale")

    def test_only_unfiltered_tail_and_failed_assertion(self):
        for args in (
            {},
            {"tail": False},
            {"tail": True, "terms": "RETURN"},
            {"tail": True, "start": "15"},
            {"tail": True, "end": "20"},
        ):
            self.assertNotIn(KEY, self.ask("trace_events", **args))
        self.assertNotIn(KEY, self.ask("assertion_check", event="PICK", predicate="slot == 2"))
        self.assertIsNone(getattr(self.reader.capture, "transaction_scan", None))
        self.compare("assertion_check", event="PICK", predicate="!busy")
        self.compare("trace_events", tail=True, limit=3)
        self.assertNotIn(KEY, self.ask("trace_events", from_line=13))
        self.log.write_bytes(b"changed")
        stale = self.ask("trace_events", tail=True)
        self.assertEqual(stale["status"], "stale")
        self.assertNotIn(KEY, stale)

    def test_deferred_unmapped_and_no_match(self):
        self.bind(mapped=False)
        self.assertNotIn(KEY, self.ask("trace_events", tail=True))
        self.bind("note\n" * 210000 + TEXT)
        self.assertEqual(self.ask("trace_events", tail=True)[KEY]["status"], "deferred")
        self.assertIsNone(getattr(self.reader.capture, "transaction_scan", None))
        self.bind("ns=10 RESET\n")
        packet = self.ask("trace_events", tail=True)[KEY]
        self.assertEqual(packet["status"], "no_match")
        self.assertNotIn("steps", packet)
        out = self.ask("transaction_chain", claims={"consume_line": 16})
        self.assertEqual(out["proof"]["claims"]["consume_line"]["status"], "unknown")

    @patch("evidence._MAX_LINES", 5)
    def test_cursor_and_claim_isolation(self):
        claims = {"previous_accept_line": 2, "consume_time": "22"}
        out = self.ask("transaction_chain", claims=claims)
        self.assertEqual(out["status"], "indexing")
        for _ in range(8):
            if out["status"] == "found":
                break
            hop = out["next_call"]
            self.assertEqual(hop["arguments"]["claims"], claims)
            packet = self.ask("trace_events", tail=True)[KEY]
            self.assertEqual(packet["status"], "deferred")
            self.assertNotIn("next_call", packet)
            out = self.ask(hop["name"], **hop["arguments"])
        verdicts = out["proof"]["claims"]
        self.assertEqual(verdicts["previous_accept_line"]["status"], "contradicted")
        self.assertEqual(verdicts["consume_time"]["status"], "supported")
        verdicts.clear()
        fresh = self.ask("transaction_chain", claims={"previous_accept_line": 4})
        self.assertTrue(fresh["chain_cache_hit"])
        self.assertEqual(fresh["proof"]["claims"]["previous_accept_line"]["status"], "supported")
        self.assertEqual(self.ask("transaction_chain")["proof"]["claims"], {})

    def test_filtered_scan_untouched(self):
        self.ask("transaction_trace", slot=1)
        scan = self.reader.capture.transaction_scan
        packet = self.ask("trace_events", tail=True)[KEY]
        self.assertEqual(packet["status"], "deferred")
        self.assertNotIn("next_call", packet)
        self.assertIs(scan, self.reader.capture.transaction_scan)
        self.assertEqual(scan.stream.ledger.slot, 1)

    def test_invalid_claims_rejected_before_scanning(self):
        for claims in (None, [], {"consume_line": False}, {"current_addr": "unknown"}, {"any": 42}):
            with self.subTest(claims=claims), self.assertRaises(ValueError):
                self.ask("transaction_chain", claims=claims)
        self.assertIsNone(getattr(self.reader.capture, "transaction_scan", None))

    def test_current_accept_aliases_do_not_select_or_relabel_other_owners(self):
        claims = {
            "accept_line": 10,
            "accept_time": "18",
            "previous_accept_line": 4,
            "consume_time": "22",
        }
        out = self.ask("transaction_chain", claims=claims)["proof"]["claims"]
        self.assertEqual(set(claims), set(out))
        self.assertTrue(all(v["status"] == "supported" for v in out.values()))
        self.assertEqual(out["accept_line"]["field"], "current_accept_line")
        self.assertEqual(out["accept_time"]["field"], "current_accept_time")
        other = self.ask("transaction_chain", claims={"accept_line": 4})["proof"]["claims"]
        self.assertEqual(other["accept_line"]["status"], "contradicted")
        self.assertEqual(other["accept_line"]["observed"], 10)
        self.bind("ns=10 RESET\n")
        empty = self.ask("transaction_chain", claims=claims)["proof"]["claims"]
        self.assertTrue(all(v["status"] == "unknown" for v in empty.values()))

    def test_invalid_or_duplicate_names_fail_with_actionable_errors(self):
        with self.assertRaisesRegex(ValueError, "Did you mean consume_time"):
            self.ask("transaction_chain", claims={"consum_time": "22"})
        for field in ("accept_line", "accept_time"):
            with self.assertRaisesRegex(ValueError, "Use only current_" + field):
                self.ask("transaction_chain", claims={field: 10, "current_" + field: 4})
        with self.assertRaisesRegex(ValueError, "^Unknown transaction claim. Use current_"):
            self.ask("transaction_chain", claims={"a" * 90000: 1})
        self.assertIsNone(getattr(self.reader.capture, "transaction_scan", None))

    def test_payload_views_exact_and_only_for_mismatches(self):
        self.bind(TEXT.replace("0x7b", "0x123456789abcdef07b"))
        packet = self.ask("trace_events", tail=True, limit=1)[KEY]
        views = packet["payload_views"]
        self.assertEqual(views["unsigned"], [str(0x123456789ABCDEF07B), 66])
        for width in (8, 16, 32, 64):
            value = 0x123456789ABCDEF07B % (1 << width)
            self.assertEqual(views["low_" + str(width)], [str(value) if width == 64 else value, 66])
        self.bind(TEXT.replace("0x42", "0x7b"))
        matched = self.ask("trace_events", tail=True)[KEY]
        self.assertTrue(matched["links"]["matches_return"])
        self.assertNotIn("payload_views", matched)

    def test_adjacent_256_bit_values_stay_distinct_for_json_clients(self):
        top = (1 << 256) - 1
        self.bind(
            TEXT.replace("0x7b", hex(top))
            .replace("0x42", hex(top - 1))
            .replace("index=8", "index=" + str(top))
        )
        packet = self.ask("trace_events", tail=True, limit=1)[KEY]
        views = packet["payload_views"]
        self.assertEqual(views["unsigned"], [str(top), str(top - 1)])
        self.assertEqual(views["low_64"], [str((1 << 64) - 1), str((1 << 64) - 2)])
        out = self.ask("transaction_chain", claims={"current_addr": top})
        self.assertEqual(out["proof"]["claims"]["current_addr"]["expected"], str(top))
        self.assertEqual(out["proof"]["events"]["transform"]["key"], str(top))
        self.assertEqual(out["timeline"][-1]["key"], str(top))

    def test_condensation_preserves_multibyte_rows(self):
        base = {"rows": [{"text": "\u6570\u636e" * 1000}], "next_line": 30}
        for room in (100, 250, 1800):
            maximum = size(base) + room
            result = attach_evidence(
                self.reader.capture, "trace_events", {"tail": True}, base.copy(), maximum
            )
            self.assertLessEqual(size(result), maximum)
            if room > 100:
                self.assertTrue(result.pop(KEY)["condensed"])
            self.assertEqual(base, result)
