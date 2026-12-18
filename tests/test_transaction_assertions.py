"""Independent ledger invariants including delayed confirmation across cold scans."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from evidence import Source
from snapshot_codec import dumps, loads
from transaction_assertions import report
from transaction_scan import Scan


class AssertionTests(unittest.TestCase):
    def scan(self, text, lines=10000, slot=None):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        log = Path(root.name) / "sample.log"
        log.write_bytes(text.encode("ascii"))
        source = Source(log)
        scan = Scan("log", {}, "canonical", slot, (None, 0, 1))
        with patch("evidence._MAX_LINES", lines):
            while scan.resumable:
                self.assertTrue(scan.advance(source, 1))
                restored = loads(dumps(scan))
                self.assertEqual(report(scan, True), report(restored, True))
                scan = restored
        return scan

    def test_handoff_with_same_id_stream_and_slot(self):
        data = """ns=1 RESET
ns=2 PICK slot=6
ns=3 ACCEPT slot=6 stream=1 id=2
ns=4 PICK slot=6 busy=1
ns=4 ACCEPT slot=6 stream=1 id=2
ns=4 REPLAY slot=6 stream=1 data=1
ns=4 RETURN id=2 data=1
ns=4 RETIRE slot=6 stream=1
ns=5 RETURN id=2 data=2
ns=6 REPLAY slot=6 stream=1 data=2
ns=7 RETIRE slot=6 stream=1"""
        result = report(self.scan(data, 1), True)
        self.assertEqual(result["status"], "observed")
        self.assertEqual(result["cover"]["pick_released"], 1)
        self.assertEqual(result["cover"]["accept_released"], 1)
        self.assertEqual(result["cover"]["replay_same_edge"], 1)
        for row in result["rules"].values():
            self.assertEqual(row, {"triggers": 2, "unknown": 0, "violations": 0})

    def test_reversed_confirmation_and_retirement(self):
        data = """ns=1 ACCEPT slot=6 stream=1 id=2
ns=2 PICK slot=6 busy=0
ns=3 ACCEPT slot=6 stream=2 id=3
ns=4 REPLAY slot=6 stream=1 data=3
ns=5 RETIRE slot=6 stream=1
ns=6 REPLAY slot=6 stream=2 data=4
ns=7 RETIRE slot=6 stream=2
ns=8 RETURN id=3 data=5
ns=9 RETURN id=2 data=6"""
        result = report(self.scan(data, 2), True)
        self.assertEqual(result["status"], "violated")
        rules = result["rules"]
        self.assertEqual(rules["pick_free"]["first_failure"]["accept_line"], 1)
        self.assertEqual(rules["accept_free"]["first_failure"]["line"], 3)
        for key in ("replay_after_return", "replay_data", "retire_after_return"):
            self.assertEqual(rules[key]["violations"], 2)
            self.assertEqual(
                rules[key]["first_failure"]["line"], 5 if key.startswith("retire") else 4
            )
            self.assertEqual(rules[key]["first_failure"]["return_line"], 9)

    def test_other_debt_and_single_beat_early(self):
        data = """ns=1 ACCEPT slot=6 stream=1 id=2
ns=2 ACCEPT slot=6 stream=2 id=2
ns=3 RETURN id=2 data=4 last=0
ns=4 REPLAY slot=6 stream=1 data=4 last=0
ns=5 REPLAY slot=6 stream=1 data=5
ns=6 RETURN id=2 data=5
ns=7 RETURN id=2 data=3
ns=8 REPLAY slot=6 stream=2 data=3"""
        result = report(self.scan(data, 1), True)
        self.assertEqual(result["cover"]["other_slot_debt_excluded"], 1)
        row = result["rules"]["replay_after_return"]
        self.assertEqual(row["triggers"], 3)
        self.assertEqual(row["violations"], 1)
        self.assertEqual(row["first_failure"]["beat"], 2)
        self.assertEqual(result["rules"]["replay_data"]["violations"], 0)
        self.assertEqual(report(self.scan(data, slot=1))["status"], "inconclusive")

    def test_missing_evidence(self):
        data = """ns=1 ACCEPT slot=6 stream=1 id=2
ns=2 REPLAY slot=6 stream=1 data=X
ns=3 RETIRE slot=6 stream=1"""
        for suffix in ("", "\nns=4 RESET", "\nns=4 RETURN id=2 slot=7", "\nns=4 RETURN id=X"):
            result = report(self.scan(data + suffix), True)
            self.assertEqual(result["status"], "inconclusive")
            for key in ("replay_after_return", "replay_data", "retire_after_return"):
                # A malformed next row prevents committing the last buffered edge.
                count = int(not (key == "retire_after_return" and suffix.endswith("id=X")))
                self.assertEqual(
                    result["rules"][key], {"triggers": count, "unknown": count, "violations": 0}
                )
            self.assertEqual(result["unconfirmed_replays"], 1)
        for invalid in ("noise", "ns=1 ACCEPT slot=0 id=2", "ns=1 REPLAY slot=1 stream=0"):
            self.assertEqual(report(self.scan(invalid))["status"], "inconclusive")

    def test_unmatched_and_reset(self):
        data = """ns=1 REPLAY slot=1 stream=1
ns=2 ACCEPT slot=6 stream=1 id=2
ns=3 REPLAY slot=6 stream=1
ns=4 RETURN id=2
ns=5 RESET
ns=6 ACCEPT slot=6 stream=1 id=2
ns=7 REPLAY slot=6 stream=1 last=0
ns=8 RETIRE slot=6 stream=1
ns=9 RETURN id=2 last=0"""
        result = report(self.scan(data, 2), True)
        replay = result["rules"]["replay_after_return"]
        self.assertEqual(replay["unknown"], 2)
        self.assertEqual(replay["violations"], 1)
        self.assertEqual(replay["first_failure"]["line"], 7)
        self.assertEqual(result["rules"]["retire_after_replay"]["violations"], 1)

    def test_first_failure_outside_retained_page(self):
        rows = [
            "ns=1 ACCEPT slot=9 stream=5 id=3",
            "ns=2 REPLAY slot=9 stream=5",
        ]
        for n in range(1024):
            t = 3 + 4 * n
            rows.extend(
                [
                    f"ns={t} ACCEPT slot=8 stream=4 id=7",
                    f"ns={t + 1} REPLAY slot=8 stream=4",
                    f"ns={t + 2} RETURN id=7",
                    f"ns={t + 3} RETIRE slot=8 stream=4",
                ]
            )
        rows.append("ns=5000 RETURN id=3")
        scan = self.scan("\n".join(rows))
        page = scan.stream.ledger.examples["replay_early"]
        self.assertEqual(len(page), 1024)
        self.assertTrue(all(item["slot"] == 8 for item in page))
        replay = report(scan, True)["rules"]["replay_after_return"]
        self.assertEqual(replay["violations"], 1025)
        self.assertEqual(replay["first_failure"]["line"], 2)

    def test_snapshot_rejects_impossible_counters(self):
        scan = self.scan("ns=1 ACCEPT slot=6 stream=1 id=2")
        rows = dumps(scan).splitlines(keepends=True)
        header = json.loads(rows[0])
        header[-1][0]["accept_free"] = 2
        rows[0] = json.dumps(header).encode() + b"\n"
        with self.assertRaises(ValueError):
            loads(b"".join(rows))
