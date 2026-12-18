"""A larger raw tail must not erase earlier evidence from a mapped scan."""

import sqlite3
import unittest
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import protocol
from transaction_guidance import attach_evidence

DEMO = Path(__file__).resolve().parents[1] / "dev" / "ownership"
KEY = "transaction_evidence"


def capture_text():
    # First a same-edge handoff, then a survivor that becomes the next retiring owner.
    rows = [
        "ns=1 ACCEPT slot=7 id=9 stream=3",
        "ns=2 PICK slot=7 busy=1",
        "ns=3 ACCEPT slot=7 id=9 stream=3",
        "ns=3 RETIRE slot=7 stream=3",
        "ns=4 RESET",
        "ns=8 ACCEPT slot=2 stream=3 id=6",
        "ns=9 RETURN slot=2 id=6 data=0x5",
        "ns=10 REPLAY slot=2 stream=3 data=0x5",
        "ns=12 RETIRE slot=2 stream=3",
    ]
    rows.extend((DEMO / "crossing.txt").read_text(encoding="utf8").splitlines())
    rows.sort(key=lambda row: int(row.split()[0][3:]))
    anchor = next(i for i, row in enumerate(rows, 1) if " DECODE " in row)
    text = "\n".join(rows).replace("anchor=17", f"anchor={anchor}")
    # Ensure no first, replay or consumption line is inside either raw page.
    return text + "\n" + ("ns=41 NOTE pad=" + "\u96ea" * 48 + "\n") * 80


def size(value):
    return len(protocol.encode(value).encode("utf8"))


class GuidanceBudget(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "capture.txt"
        self.bind(capture_text())

    def bind(self, text):
        self.path.write_bytes(text.encode("utf8"))
        self.reader = SimpleNamespace()
        protocol.attach(self.reader, self.path, chain_map=DEMO / "chain.map")

    def ask(self, name, **args):
        result = protocol.invoke(self.reader, name, args)
        self.assertLessEqual(size(result), protocol.MAX_BYTES)
        return result

    def test_condensed_tails_keep_firsts_selected_path_and_counts(self):
        for limit in (30, 64):
            args = {"tail": True, "limit": limit}
            original = self.reader.capture.query(**args)
            out = self.ask("trace_events", **args)
            self.assertEqual(out["rows"], original["rows"])
            self.assertEqual(out["rows"][-1]["line"], out["matched"])
            self.assertTrue(all("NOTE" in row["text"] for row in out["rows"]))
            self.assertTrue(out["truncated"])
            packet = out[KEY]
            self.assertTrue(packet["condensed"])
            hop = packet["next_call"]
            self.assertEqual(hop["arguments"], {"review": True})
            review = self.ask(hop["name"], **hop["arguments"])
            path = packet["path"]
            for name in ("scan_examples_only", "selected", "domains", "clock_samples"):
                self.assertEqual(path[name], review[name])
            risk, overlap = path["scan_examples_only"]
            self.assertIn("first_pick_risk time=2", risk)
            self.assertIn("overlap_at_accept=False", risk)
            self.assertIn("first_overlap time=11", overlap)
            self.assertIn("old_retire=12", overlap)
            self.assertIn("overlap_at_accept=True", overlap)
            selected = "\n".join(path["selected"])
            self.assertIn("prior retirement", selected)
            self.assertIn("retire_with_survivor", selected)
            self.assertIn("consume", selected)
            self.assertTrue(packet["consume_observed"])
            self.assertEqual(packet["assertions"], review["assertions"])
            # Absolute line lookup is still usable after automatic guidance.
            raw = self.ask("trace_events", from_line=2, limit=1)
            self.assertNotIn(KEY, raw)
            self.assertEqual(raw["rows"][0]["line"], 2)

    def test_sparse_overview_and_smaller_budgets_preserve_primary_result(self):
        base = {"items": [{"text": "\u96ea" * 80}], "next_offset": 4}
        for room in (110, 190, 500, 900, 1800, 2500, 3400, 4600, 5600, 10000):
            maximum = size(base) + room
            out = attach_evidence(self.reader.capture, "overview", {}, base.copy(), maximum)
            self.assertLessEqual(size(out), maximum)
            packet = out.pop(KEY, None)
            self.assertEqual(out, base)
            if room < 190:
                self.assertIsNone(packet)
                continue
            self.assertEqual(packet["next_call"]["arguments"], {"review": True})
            if room >= 900:
                self.assertEqual(len(packet["path"]["scan_examples_only"]), 2)
            if room >= 4600:
                self.assertIn("clock_samples", packet["path"])
                self.assertIn("rules", packet["assertions"])
        for key in ("module", "file", "top", "offset"):
            out = attach_evidence(self.reader.capture, "overview", {key: 1}, base.copy(), 5000)
            self.assertEqual(out, base)

    def test_missing_samples_and_no_match_are_not_promoted(self):
        self.bind(capture_text().replace("TAKE valid=1", "TAKE valid=0"))
        packet = self.ask("trace_events", tail=True, limit=64)[KEY]
        self.assertFalse(packet["consume_observed"])
        self.assertFalse(any(" consume " in item for item in packet["path"]["selected"]))
        self.assertNotIn("clock_samples", packet["path"])
        self.assertIn("clock_gaps", packet["path"])
        self.bind(capture_text().split("ns=20 REPLAY")[0])
        packet = self.ask("trace_events", tail=True)[KEY]
        self.assertEqual(packet["status"], "no_match")
        self.assertNotIn("path", packet)
        self.assertGreater(packet["assertions"]["rules"]["accept_free"]["violations"], 0)
        self.assertEqual(packet["next_call"]["arguments"], {"check": True})

    @patch("control_reader.control_reader", side_effect=lambda reader: nullcontext(reader))
    @patch("terminal_control.terminal_control")
    def test_bounded_terminal_evidence_and_interrupted_lookup(self, control, source):
        def lookup(reader, result, budget):
            self.assertTrue(result["clock_crossing"]["anchored"])
            return {"partial": True, "rtl": {"example": "\u96ea" * ((budget - 64) // 3)}}

        control.side_effect = lookup
        out = self.ask("trace_events", tail=True, limit=64)
        self.assertIn("terminal_control", out[KEY])
        self.assertIn("assertions", out[KEY])
        self.assertIn("clock_samples", out[KEY]["path"])
        self.assertLessEqual(control.call_args.kwargs["budget"], 3000)
        review = self.ask("transaction_chain", review=True)
        self.assertIn("terminal_control", review)
        self.assertEqual(control.call_args.kwargs["budget"], 4000)
        # Wide claim values should reduce the optional RTL budget first.
        claims = {
            role + "_" + field: (1 << 256) - 1
            for role in ("previous", "current", "released", "remaining")
            for field in ("addr", "slot", "stream", "id")
        }
        detailed = self.ask("transaction_chain", claims=claims)
        self.assertLess(control.call_args.kwargs["budget"], 4000)
        self.assertIn("terminal_control", detailed)
        self.assertEqual(set(detailed["proof"]["claims"]), set(claims))
        self.assertIn("first_overlap", detailed["ownership_lifecycle"])
        self.assertTrue(detailed["clock_crossing"]["anchored"])
        control.side_effect = sqlite3.OperationalError("interrupted")
        retry = self.ask("transaction_chain", review=True)
        self.assertNotIn("terminal_control", retry)
        self.assertEqual(retry["selected"], review["selected"])
        self.assertEqual(retry["clock_samples"], review["clock_samples"])
        source.reset_mock()
        self.bind(capture_text().replace("anchor=", "anchor=1 unused="))
        self.ask("trace_events", tail=True)
        source.assert_not_called()
