"""End-to-end sampling boundaries on the public ownership and clock demos."""

import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import protocol
from mcp_bench import Stdio

HOME = Path(__file__).resolve().parents[1]
DEMO = HOME / "dev" / "ownership"
MAP = DEMO / "chain.map"
CROSSING = (DEMO / "crossing.txt").read_text(encoding="utf8")
LEGACY = (DEMO / "chain.txt").read_text(encoding="utf8")
TOOL = "transaction_chain"
CLAIMS = {
    "source_post_time": "23.0",
    "capture_post_time": 24,
    "write_pre_time": "27",
    "read_pre_time": 34,
    "update_post_time": "34.00",
    "poll_done_time": 38,
    "poll_error_time": "40",
    "poll_done_data": 0,
    "poll_error_data": "0x04",
}


class TransactionEdgeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.log = self.root / "two domains.log"

    def reader(self, text=CROSSING, mapped=True):
        self.log.write_bytes(text.encode())
        reader = SimpleNamespace()
        protocol.attach(reader, self.log, chain_map=MAP if mapped else None)
        return reader

    def bounded(self, result):
        self.assertLessEqual(len(protocol.encode(result).encode("utf8")), 14500)
        return result

    def query(self, reader, **args):
        return self.bounded(protocol.invoke(reader, TOOL, args))

    def verdict(self, result, status):
        claims = result["proof"]["claims"]
        self.assertEqual(set(claims), set(CLAIMS))
        for key, claim in claims.items():
            self.assertEqual(claim["status"], status, key)
            self.assertEqual(claim["observed"] is None, status == "unknown", key)

    def unconfirmed(self, result):
        self.verdict(result, "unknown")
        phase = result["edge_semantics"]["report"]
        self.assertEqual(phase["phase"], "unconfirmed")
        self.assertNotIn("source_post", phase)
        self.assertEqual((phase["transform_sample"], phase["report_sample"]), ("23", "24"))

    def test_edge_groups_and_clock_claims(self):
        reader = self.reader()
        result = self.query(reader, claims=CLAIMS)
        self.verdict(result, "supported")
        self.assertEqual(result["status"], "found")
        clock = result["clock_crossing"]
        self.assertEqual(
            (clock["status"], clock["anchor"], clock["anchored"]), ("complete", 17, True)
        )
        edges = result["edge_semantics"]
        self.assertEqual(
            edges["same_edges"],
            [
                {"time": "17", "actions": ["pick", "previous_return"]},
                {"time": "20", "actions": ["previous_retire", "replay"]},
                {"time": "22", "actions": ["consume", "retire"]},
            ],
        )
        phase = edges["report"]
        self.assertEqual(
            (phase["source_post"], phase["line"], phase["report_sample"]), ("23", 19, "24")
        )
        self.assertEqual(phase["phase"], "source_post_sampled")
        wrong = {k: 1 for k in CLAIMS}
        cached = self.query(reader, claims=wrong)
        self.assertTrue(cached["chain_cache_hit"])
        self.verdict(cached, "contradicted")
        self.assertEqual(self.query(reader)["proof"]["claims"], {})
        with self.assertRaises(ValueError):
            self.query(reader, claims={"source_post_tme": "23"})

    def test_clock_range_requires_linked_samples(self):
        reader = self.reader()
        for time in ("24", "27", "34", "40.000"):
            result = self.query(reader, time=time)
            self.assertEqual(result["range"], "in_range", time)
            self.assertEqual(result["ownership_range"], "after_last")
            self.assertFalse(result["partial"])
        self.assertEqual(self.query(reader, time="40.000000000000000001")["range"], "after_last")
        for blob in (
            LEGACY,
            CROSSING.replace("anchor=17", "anchor=16"),
            CROSSING.replace("err=0", "err=1"),
        ):
            result = self.query(self.reader(blob), time="34")
            self.assertEqual(result["range"], "after_last")
            self.assertTrue(result["partial"])

    def test_legacy_report_and_missing_post_never_date_the_latch(self):
        result = self.query(self.reader(LEGACY), claims=CLAIMS)
        self.assertEqual(result["clock_crossing"]["status"], "unobserved")
        self.unconfirmed(result)
        for line in (19, 30, 33):
            with self.subTest(line=line):
                rows = CROSSING.splitlines()
                rows.pop(line - 1)
                result = self.query(self.reader("\n".join(rows)), claims=CLAIMS)
                self.assertEqual(result["clock_crossing"]["status"], "partial")
                self.unconfirmed(result)

    def test_anchor_identity_and_same_time_alternatives(self):
        first = CROSSING.splitlines()[17]
        other = first.replace("txn=work8", "txn=work9")
        for blob in (
            CROSSING.replace(" anchor=17", ""),
            CROSSING.replace("anchor=17", "anchor=16"),
            CROSSING.replace("ns=23 CDC_SOURCE", "ns=23.01 CDC_SOURCE"),
            CROSSING.replace(first, first + "\n" + other),
        ):
            result = self.query(self.reader(blob), claims=CLAIMS)
            self.assertFalse(result["clock_crossing"]["anchored"])
            self.unconfirmed(result)

        # An unrelated source sharing the timestamp must not steal this transaction.
        decoy = other.replace("anchor=17", "anchor=16")
        blob = CROSSING.replace(first, decoy + "\n" + first)
        out = self.query(self.reader(blob), claims=CLAIMS)
        self.verdict(out, "supported")
        self.assertEqual(out["clock_crossing"]["txn"], "work8")
        rows = blob.splitlines()
        rows[-1] = rows[-1].replace("work8", "work9")
        self.unconfirmed(self.query(self.reader("\n".join(rows)), claims=CLAIMS))
        bare = self.query(self.reader(mapped=False), claims=CLAIMS)
        self.assertEqual(bare["clock_crossing"]["status"], "unobserved")
        self.verdict(bare, "unknown")

    def test_standalone_is_a_physical_source_not_a_replay(self):
        reader = self.reader()
        for args in (
            {"clock_line": 0},
            {"clock_line": 17},
            {"clock_line": 19},
            {"clock_line": 18, "claims": CLAIMS},
            {"clock_line": 18, "slot": 2},
            {"clock_line": 18, "time": "23"},
        ):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.query(reader, **args)
        attached = self.query(reader)
        alone = self.query(reader, clock_line=18)
        self.assertEqual(alone["timeline"], [])
        self.assertNotIn("proof", alone)
        self.assertFalse(alone["clock_crossing"]["anchored"])
        self.assertEqual(alone["clock_crossing"]["events"], attached["clock_crossing"]["events"])
        self.assertTrue(self.query(reader)["clock_crossing"]["anchored"])
        standalone = "\n".join(CROSSING.splitlines()[17:]).replace(" anchor=17", "") + "\n"
        reader = self.reader(standalone, mapped=False)
        self.assertEqual(self.query(reader)["status"], "no_match")
        self.assertEqual(self.query(reader, clock_line=1)["status"], "complete")

    def test_standalone_and_attached_crossing_reject_unfinished_last_edge(self):
        for text in (CROSSING.rstrip(), CROSSING.rstrip() + "\nn"):
            reader = self.reader(text)
            attached = self.query(reader, claims=CLAIMS)
            alone = self.query(reader, clock_line=18)
            self.assertEqual(alone["status"], "partial")
            self.assertNotIn("proof", alone)
            self.unconfirmed(attached)
            for result in (alone, attached):
                clock = result["clock_crossing"]
                self.assertTrue(result["partial"])
                self.assertEqual(clock["status"], "partial")
                self.assertNotIn("outcome", clock)
                self.assertIn("unterminated", str(clock["gaps"]))
        # A later unrelated partial row cannot revoke a closed crossing.
        later = self.reader(CROSSING.rstrip() + "\nns=44 X")
        self.assertEqual(self.query(later, clock_line=18)["status"], "complete")

    @patch("evidence._MAX_LINES", 18)
    def test_followup_preserves_clock_line_and_claims(self):
        for args in ({"clock_line": 18}, {"claims": CLAIMS}):
            reader = self.reader()
            start = self.query(reader, **args)
            self.assertEqual(start["status"], "indexing")
            step = start["next_call"]
            self.assertEqual(step["name"], TOOL)
            for key, value in args.items():
                self.assertEqual(step["arguments"][key], value)
            result = self.query(reader, **step["arguments"])
            self.assertEqual(result["clock_crossing"]["status"], "complete")
            if "claims" in args:
                self.verdict(result, "supported")
            else:
                self.assertEqual(result["timeline"], [])

    def test_slot_projection_excludes_short_unknown_and_clipped_fields(self):
        blob = CROSSING.replace(
            "ns=17 PICK",
            "ns=17 PICK valid_mask=0b0100 ready=0x8 pending=0b01 raw=0x4 busy_q=9 reserved=0xX",
        ).replace("ns=20 REPLAY", "ns=20 REPLAY owed=0xC")
        edges = self.query(self.reader(blob))["edge_semantics"]
        self.assertEqual(edges["slot"], 2)
        self.assertEqual(
            edges["possible_mask_bits"],
            [
                {"line": 8, "time": "17", "bits": {"valid_mask": 1, "ready": 0}},
                {"line": 13, "time": "20", "bits": {"owed": 1}},
            ],
        )
        # A 320-character excerpt ends in 0x4 while the actual mask is 0x40.
        original = CROSSING.splitlines()[7]
        padded = (original + " pad=").ljust(321 - len(" mask=0x40"), "a") + " mask=0x40"
        blob = CROSSING.replace(original, padded)
        edges = self.query(self.reader(blob))["edge_semantics"]
        for row in edges.get("possible_mask_bits", ()):
            self.assertNotEqual(row["bits"].get("mask"), 1)

    def test_truncated_clock_window_does_not_certify_claims(self):
        for suffix in (
            "ns=41 NOTE\n" * 4100,
            "ns=41 CDC_RESET link=another\n" * 513,
            ("ns=41 CDC_RESET link=another pad=" + "a" * 6000 + "\n") * 90,
        ):
            with self.subTest(length=len(suffix)):
                reader = self.reader(CROSSING + suffix)
                result = self.query(reader, claims=CLAIMS)
                self.unconfirmed(result)
                standalone = self.query(reader, clock_line=18)
                self.assertTrue(standalone["partial"])
                for packet in (result, standalone):
                    clock = packet["clock_crossing"]
                    self.assertEqual(clock["status"], "partial")
                    self.assertTrue(clock["gaps"])
                    self.assertNotIn("outcome", clock)

    def test_utf8_budget_preserves_claims_and_raw_event_page(self):
        blob = "".join(line + " pad=" + "\u96ea" * 270 + "\n" for line in CROSSING.splitlines())
        reader = self.reader(blob)
        result = self.query(reader, claims=CLAIMS)
        self.assertTrue(result["raw_omitted"])
        self.verdict(result, "supported")
        for limit in (1, 64):
            args = {"limit": limit, "tail": True}
            original = reader.capture.query(**args)
            page = self.bounded(protocol.invoke(reader, "trace_events", args))
            self.assertEqual(page["rows"], original["rows"])
            evidence = page["transaction_evidence"]
            self.assertEqual(evidence["next_call"]["name"], TOOL)
            if limit == 1:
                self.assertEqual(evidence["clock_crossing"], result["clock_crossing"])
                self.assertEqual(evidence["edge_semantics"], result["edge_semantics"])
            else:
                self.assertTrue(evidence["condensed"])

    def test_cli_and_stdio_mcp(self):
        cmd = [sys.executable, "-IB", str(HOME / "lens.py")]
        db = ["--db", str(self.root / "edges.db")]
        opts = db + ["--capture", str(DEMO / "crossing.txt"), "--chain-map", str(MAP)]
        subprocess.check_output(cmd + ["index", "--root", str(DEMO), "--source", "slots.sv"] + db)
        with closing(Stdio(cmd + ["serve"] + opts, subprocess.DEVNULL)) as client:
            client.rpc("initialize", {"protocolVersion": "2025-11-25"})
            client.rpc("notifications/initialized", {}, notify=True)
            spec = next(t for t in client.rpc("tools/list", {})["tools"] if t["name"] == TOOL)
            self.assertIn("clock_line", spec["inputSchema"]["properties"])
            for args in ({"claims": CLAIMS}, {"clock_line": 18}):
                query = cmd + ["query"] + opts + ["--scan-all", TOOL, json.dumps(args), "--json"]
                cli = self.bounded(json.loads(subprocess.check_output(query)))
                mcp = self.bounded(client.call(TOOL, **args))
                self.assertEqual(cli["clock_crossing"], mcp["clock_crossing"])
                self.assertEqual(cli["clock_crossing"]["status"], "complete")
                if "claims" in args:
                    self.verdict(cli, "supported")
                    self.verdict(mcp, "supported")
                else:
                    self.assertEqual(mcp["timeline"], [])
                    self.assertFalse(mcp["clock_crossing"]["anchored"])
