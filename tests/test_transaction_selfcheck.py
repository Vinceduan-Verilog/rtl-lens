"""Proposed raw transfers, independent of a particular ownership protocol."""

import json
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import protocol
from transaction_selfcheck import SELF_CHECK_SCHEMA

ROWS = (
    "ns=10 ISSUE clock=a id=7 data=8 mask=0x80\n"
    "ns=20 TAKE clk=a tag=7 word=0x08 valid=1 ready=1\n"
    "ns=30 DONE domain=a id=7 data=0b1000 ok=1\n"
)
STEPS = [
    {
        "line": 1,
        "event": "ISSUE",
        "time": "10.00",
        "clock": "a",
        "role": "source",
        "fields": {"id": 7, "data": 8, "mask[id]": 1},
    },
    {
        "line": 2,
        "event": "TAKE",
        "time": 20,
        "clock": "a",
        "role": "consume",
        "fields": {"valid": 1, "ready": 1},
        "link": {"id": "tag"},
        "value": {"data": "word"},
    },
    {
        "line": 3,
        "event": "DONE",
        "time": "30",
        "clock": "a",
        "role": "terminal",
        "fields": {"ok": True},
        "link": {"tag": "id"},
        "value": {"word": "data"},
    },
]


class SelfCheckTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.reader = SimpleNamespace()

    def attach(self, text=ROWS, suffix="log", **maps):
        self.path = self.root / ("events." + suffix)
        self.path.write_bytes(text.encode())
        paths = {}
        for name, spec in maps.items():
            paths[name] = self.root / name
            paths[name].write_bytes(spec.encode())
        protocol.attach(self.reader, self.path, **paths)

    def ask(self, steps=STEPS, **args):
        result = protocol.invoke(self.reader, "transaction_chain", {"self_check": steps, **args})
        self.assertLessEqual(len(protocol.encode(result).encode()), protocol.MAX_BYTES)
        return result

    def test_protocol_and_normalization(self):
        self.attach()
        tools = protocol.handle({"method": "tools/list"}, self.reader)["tools"]
        schema = next(t["inputSchema"] for t in tools if t["name"] == "transaction_chain")
        self.assertEqual(schema["properties"]["self_check"], SELF_CHECK_SCHEMA)
        out = self.ask()
        self.assertEqual(out["status"], "consistent_on_samples")
        self.assertFalse(out["partial"])
        self.assertEqual(out["issues"], [])
        self.assertEqual([e["time"] for e in out["timeline"]], ["10", "20", "30"])
        self.assertIn("completeness", out["scope"])
        self.assertIsNone(getattr(self.reader.capture, "transaction_scan", None))
        with self.assertRaises(ValueError):
            self.ask(review=True)

    def test_bad_proposals(self):
        self.attach()
        for steps in ([], None, {}, STEPS * 11, [False], [{}]):
            with self.subTest(steps=steps), self.assertRaises(ValueError):
                self.ask(steps)
        for change in (
            {"time": "5ns"},
            {"time": True},
            {"time": ""},
            {"line": True},
            {"role": "ghost"},
            {"event": "A B"},
            {"unknown": 2},
            {"clock": 3},
            {"link": {"a": "b"}},
            {"fields": {"sig": "X"}},
            {"fields": {"0": 1}},
            {"fields": {"a": []}},
            {"fields": {"a[9] + b": 4}},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.ask([{**STEPS[0], **change}])
        self.attach("#1\n", "vcd")
        with self.assertRaises(ValueError):
            self.ask()

    def test_json_and_unknowns(self):
        rows = [
            {"ns": 10, "event": "ISSUE", "clock": "a", "id": 7, "data": 8, "mask": 128},
            {"ns": 20, "event": "TAKE", "clk": "a", "tag": 7, "word": 8, "valid": True, "ready": 1},
            {"ns": 30, "event": "DONE", "domain": "a", "id": 7, "data": "0x8", "ok": 1},
        ]
        for value in (8, "0x8", None, "X", "Z", {}, []):
            rows[1]["word"] = value
            self.attach("\n".join(map(json.dumps, rows)), "jsonl")
            out = self.ask()
            expected = "consistent_on_samples" if value in (8, "0x8") else "inconclusive"
            self.assertEqual(out["status"], expected)
        for old, new in (
            ("tag=7", "tag=x"),
            ("tag=7", "tag=z01"),
            ("ready=1", ""),
            ("id=7", "id=7 id=7"),
            ("mask=0x80", "mask=0xz"),
            ("domain=a", "domain=a clock=b"),
            ("TAKE", "OTHER TAKE"),
        ):
            self.attach(ROWS.replace(old, new))
            out = self.ask()
            self.assertEqual(out["status"], "inconclusive", new)
            self.assertTrue(out["partial"])

    def test_contradictions_are_specific(self):
        for old, new, marker in (
            ("tag=7", "tag=5", "link id->tag"),
            ("word=0x08", "word=9", "value data->word"),
            ("ok=1", "ok=0", "ok differs"),
            ("mask=0x80", "mask=0x00", "mask[id] differs"),
            ("ns=10", "ns=11", "Time differs"),
            ("TAKE", "HOLD", "Event differs"),
            ("clk=a", "clk=b", "Clock differs"),
        ):
            self.attach(ROWS.replace(old, new))
            out = self.ask()
            self.assertEqual(out["status"], "contradicted")
            self.assertIn(marker, str(out["issues"]))
        self.attach()
        reordered = [STEPS[0], STEPS[2], STEPS[1]]
        self.assertEqual(self.ask(reordered)["status"], "contradicted")

    def test_role_coverage_and_handoff(self):
        self.attach()
        self.assertIn("terminal", self.ask(STEPS[:2])["missing"])
        self.assertIn("consume", self.ask([STEPS[0], STEPS[2]])["missing"])
        for name in ("link", "value"):
            steps = deepcopy(STEPS)
            del steps[1][name]
            out = self.ask(steps)
            self.assertEqual(out["status"], "inconclusive")
            self.assertIn("Add " + name, str(out["issues"]))
        steps = deepcopy(STEPS)
        steps[1]["link"] = steps[1]["value"]
        self.assertIn("independent identity", str(self.ask(steps)["issues"]))
        steps[1]["link"] = {"clock": "clk"}
        self.assertIn("metadata", str(self.ask(steps)["issues"]))

    def test_fire_and_mapped_enables(self):
        steps = deepcopy(STEPS)
        steps[1]["fields"] = {"fire": 1}
        for maps in ({}, {"chain_map": "TAKE consume slot=tag stream=0 data=word if=fire"}):
            self.attach(ROWS.replace("ready=1", "ready=0 fire=1"), **maps)
            out = self.ask(steps)
            self.assertEqual(out["status"], "contradicted")
            self.assertIn("ready", str(out["issues"]))
        self.attach(ROWS.replace("valid=1 ready=1", "fire=1"))
        self.assertEqual(self.ask(steps)["status"], "consistent_on_samples")
        self.attach(event_map="ISSUE pick slot=id if=mask[0]")
        self.assertIn("event-map", str(self.ask()["issues"]))

    def test_repeated_roles_and_mapped_order(self):
        text = ROWS.replace("ns=30", "ns=25 ALU clock=a tag=7 word=8\nns=30")
        self.attach(text)
        for role in ("source", "terminal", "step"):
            middle = {
                "role": role,
                "time": 25,
                "event": "ALU",
                "line": 3,
                "fields": {"tag": 7},
                "link": {"tag": "tag"},
                "value": {"word": "word"},
            }
            steps = STEPS[:2] + [middle, dict(STEPS[-1], line=4)]
            status = "consistent_on_samples" if role == "step" else "inconclusive"
            self.assertEqual(self.ask(steps)["status"], status)
        self.attach(
            text,
            chain_map="TAKE consume slot=tag stream=0 data=word; ALU report key=tag; DONE transform data=data",
        )
        self.assertIn("Mapped order", str(self.ask(steps)["issues"]))

    def test_same_time_phases_and_clock_change(self):
        steps = deepcopy(STEPS)
        steps[2]["time"] = 20
        text = ROWS.replace("ns=30", "ns=20")
        self.attach(text)
        self.assertIn("NBA", str(self.ask(steps)["issues"]))
        for a, b, status in (
            ("post", "pre", "contradicted"),
            ("pre", "post", "consistent_on_samples"),
            ("pre", "pre", "inconclusive"),
        ):
            self.attach(
                text.replace("TAKE", "TAKE sample=" + a).replace("DONE", "DONE sample=" + b)
            )
            self.assertEqual(self.ask(steps)["status"], status)
        steps[1]["sample"] = "post"
        self.assertEqual(self.ask(steps)["status"], "contradicted")
        self.attach(ROWS.replace("TAKE", "TAKE sample=post"))
        self.assertIn("pre-edge handshake", str(self.ask()["issues"]))
        steps = deepcopy(STEPS)
        steps[2]["clock"] = "b"
        self.attach(ROWS.replace("domain=a", "domain=b"))
        out = self.ask(steps)
        self.assertEqual(out["status"], "inconclusive")
        self.assertIn("synchronization", str(out["issues"]))

    def test_mapping_and_barriers(self):
        stages = "TAKE consume slot=tag stream=0 data=word if=valid; DONE report key=id"
        self.attach(chain_map=stages)
        self.assertEqual(self.ask()["status"], "consistent_on_samples")
        self.attach(chain_map=stages + "; ALU transform data=result")
        self.assertIn("mapped_transform", self.ask()["missing"])
        self.attach(ROWS.replace("ok=1", "ok=1 bank=2"), chain_map=stages + " slot=bank")
        self.assertIn("Mapped slot differs", str(self.ask()["issues"]))
        self.attach(ROWS.replace("valid=1", "valid=0"), chain_map=stages)
        self.assertIn("disabled", str(self.ask()["issues"]))
        steps = deepcopy(STEPS)
        steps[-1]["line"] = 4
        self.attach(
            ROWS.replace("ns=30", "ns=21 INIT active=1\nns=30"), event_map="INIT reset if=active"
        )
        self.assertIn("boundary", str(self.ask(steps)["issues"]))
        for label in ("RESET", "event=flush"):
            self.attach(ROWS.replace("ns=30", "ns=21 " + label + "\nns=30"))
            self.assertIn("boundary", str(self.ask(steps)["issues"]))
        self.attach(
            ROWS.replace("ns=30", "ns=21 INIT active=0\nns=30"), event_map="INIT reset if=active"
        )
        self.assertEqual(self.ask(steps)["status"], "consistent_on_samples")

    def test_existing_scan_is_read_only_and_can_reach_late_rows(self):
        self.attach("ns=1 LOG\n" * 9 + ROWS)
        steps = [dict(s, line=s["line"] + 9) for s in STEPS]
        with patch("evidence._MAX_LINES", 3):
            self.assertTrue(self.ask(steps)["window"]["truncated"])
            protocol.invoke(self.reader, "transaction_trace", {"segments": 3})
            scan = self.reader.capture.transaction_scan
            before = scan.progress(self.reader.capture, True)
            out = self.ask(steps)
            self.assertEqual(out["status"], "consistent_on_samples")
            self.assertEqual(out["window"]["first"], 10)
            self.assertEqual(scan.progress(self.reader.capture, True), before)
            protocol.invoke(self.reader, "transaction_trace", {"segments": 5})
            self.assertEqual(self.ask(steps)["status"], "consistent_on_samples")

    def test_untrusted_values_never_escape_validation(self):
        self.attach()
        for value in (None, [], {}, {"k": {}}, "\ud800", "w" * 950000):
            for name in ("clock", "sample", "event", "role", "time", "line", "fields"):
                with self.assertRaises(ValueError):
                    self.ask([{**STEPS[0], name: value}])
        first = dict(STEPS[0], fields={"mask[id]": 1})
        for value in ([], {}, None, "0xXX", "\ud800"):
            row = {"time": 10, "clock": "a", "event": "ISSUE", "mask": value, "id": 7}
            self.attach(json.dumps(row), "jsonl")
            self.assertIn("unknown field mask[id]", str(self.ask([first])["issues"]))

    def test_capture_and_budget_boundaries(self):
        for damaged in ("\n", "ns=14 bad=" + "a" * 8200 + "\n", "us=14 STOP\n"):
            self.attach(ROWS.replace("ns=20", damaged + "ns=20"))
            out = self.ask()
            self.assertTrue(out["partial"])
            self.assertIn("Missing row", str(out["issues"]))
        self.attach()
        with patch("evidence._MAX_LINES", 1):
            self.assertTrue(self.ask()["window"]["truncated"])
            self.assertEqual(self.ask()["status"], "inconclusive")
        self.path.write_bytes(b"changed\n")
        out = self.ask()
        self.assertEqual((out["status"], out["timeline"]), ("stale", []))
        self.attach(ROWS * 12)
        steps = [
            dict(STEPS[0], line=i + 1, fields={"f" + str(k): 0 for k in range(16)})
            for i in range(32)
        ]
        out = self.ask(steps)
        self.assertTrue(out["truncated"])
        self.assertGreater(out["omitted_issues"], 0)
        self.assertEqual(len(out["timeline"]), 32)
