"""Only configured captures may offer a transaction-first entry point."""

import json
import sqlite3
import unittest
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import protocol
from control_reader import control_reader
from navigate import Reader

DEMO = Path(__file__).resolve().parents[1] / "dev" / "ownership"


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.calls = []

        def call(name, args, query):
            return {"state": "ready"} if name == "index_status" else {"items": ["unchanged"]}

        self.project = SimpleNamespace(call=call, active=lambda: False)
        protocol.attach(self.project, DEMO / "crossing.txt", chain_map=DEMO / "chain.map")

    def ask(self, name, **args):
        out = protocol.invoke(self.project, name, args)
        self.assertLessEqual(len(protocol.encode(out).encode("utf8")), protocol.MAX_BYTES)
        return out

    def test_status_gives_review_without_scanning(self):
        out = self.ask("index_status")
        self.assertNotIn("transaction_evidence", out)
        self.assertIsNone(getattr(self.project.capture, "transaction_scan", None))
        hop = out["capture"]["next_call"]
        self.assertEqual(hop, {"name": "transaction_chain", "arguments": {"review": True}})
        result = self.ask(hop["name"], **hop["arguments"])
        self.assertEqual(result["completeness"]["through_software"], "sampled")
        self.assertIn("assertions", result)

    def test_scope_and_unmapped_data(self):
        for kwargs in (dict(module="a"), dict(top="a"), dict(file="top.sv")):
            self.assertNotIn("transaction_evidence", self.ask("overview", **kwargs))
        self.assertIsNone(getattr(self.project.capture, "transaction_scan", None))
        out = self.ask("overview")
        self.assertEqual(out["items"], ["unchanged"])
        self.assertEqual(out["capture"]["next_call"], out["transaction_evidence"]["next_call"])
        self.assertTrue(out["transaction_evidence"]["path"]["selected"])
        self.assertIn("assertions", out["transaction_evidence"])
        protocol.attach(self.project, DEMO / "crossing.txt")
        self.assertNotIn("capture", self.ask("index_status"))
        self.assertNotIn("transaction_evidence", self.ask("overview"))
        self.assertNotIn("next_call", self.ask("overview")["capture"])

    def test_open_scan_keeps_its_cursor(self):
        # Restrict just the first segment, not the subsequent CDC window.
        with patch("evidence._MAX_LINES", 4):
            partial = self.ask("transaction_chain", review=True)
            self.assertIn("next_call", partial)
            for name in ("index_status", "overview"):
                self.assertNotIn("next_call", self.ask(name)["capture"])
        partial = self.ask("transaction_chain", **partial["next_call"]["arguments"])
        self.assertEqual(partial["completeness"]["through_software"], "sampled")

    def test_only_unfiltered_mapped_tail_reserves_room(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp) / "capture.txt"
            p.write_text("ns=1 EVT pad=" + "x" * 200 + "\n", encoding="utf8")
            p.write_bytes(p.read_bytes() * 64)
            protocol.attach(self.project, p)
            full = self.ask("trace_events", tail=True, limit=64)
            protocol.attach(self.project, p, chain_map=DEMO / "chain.map")
            page = self.ask("trace_events", tail=True, limit=64)
            self.assertTrue(page["truncated"])
            self.assertGreater(len(page["rows"]), 0)
            self.assertLess(len(page["rows"]), len(full["rows"]))
            self.assertEqual(page["rows"], full["rows"][-len(page["rows"]) :])
            for kwargs in ({"terms": "EVT"}, {"start": "1"}, {"end": "1"}):
                raw = self.ask("trace_events", tail=True, limit=64, **kwargs)
                self.assertEqual(raw["rows"], full["rows"])
                self.assertNotIn("transaction_evidence", raw)

    def test_ready_and_unavailable_managed_reader(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        instance = SimpleNamespace(db=db, check_ready=lambda: None)

        @contextmanager
        def factory():
            self.calls.append("begin")
            try:
                yield instance
            finally:
                self.calls.append("end")

        self.project.reader = factory
        with control_reader(self.project) as source:
            self.assertIs(source.capture, self.project.capture)
            self.assertTrue(db.in_transaction)
        self.assertEqual(self.calls, ["begin", "end"])
        self.assertFalse(db.in_transaction)
        with patch("terminal_control.terminal_control", side_effect=sqlite3.OperationalError()):
            out = self.ask("transaction_chain", review=True)
            self.assertTrue(out["selected"])
        self.assertFalse(db.in_transaction)
        self.project.active = lambda: True
        with control_reader(self.project) as source:
            self.assertIsNone(source)
        self.assertEqual(self.calls, ["begin", "end"] * 2)

    def test_existing_read_transaction_is_preserved(self):
        reader = Reader.__new__(Reader)
        reader.db = sqlite3.connect(":memory:")
        self.addCleanup(reader.db.close)
        reader.db.execute("BEGIN")
        with control_reader(reader) as source:
            self.assertIsNone(source)
        self.assertTrue(reader.db.in_transaction)

    def test_oversized_snippet_returns_valid_retry(self):
        args = dict(file="a.sv", line=10, also=list(range(20, 30)), context=30)
        params = dict(name="snippet", arguments=args)
        out = protocol.handle({"method": "tools/call", "params": params}, self.project)
        self.assertTrue(out["isError"])
        retry = json.loads(out["content"][1]["text"])["retry"]
        protocol.validate(retry["name"], retry["arguments"])
        self.assertEqual(retry["arguments"]["also"], [20, 21, 22, 23, 24])
        self.assertEqual(retry["arguments"]["context"], 24)
        self.assertEqual(len(args["also"]), 10)
