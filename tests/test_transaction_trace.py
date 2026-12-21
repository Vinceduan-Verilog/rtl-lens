"""Read-only transaction queries on synthetic captures, through CLI and MCP."""

from contextlib import closing
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import evidence
from evidence import Source
from mcp_bench import Stdio
import ownership
from transaction_trace import load_map, parse_map, trace


HOME = Path(__file__).resolve().parents[1]
DEMO = HOME / "dev" / "ownership"
TEXT = (DEMO / "transactions.txt").read_text(encoding="utf8")
MAP = (DEMO / "fields.map").read_text(encoding="utf8")
FIRST = "ns=1 ACCEPT slot=2 stream=0 id=4\n"
SECOND = "ns=2 REPLAY slot=2 stream=0\n"
THIRD = "ns=3 RETURN id=4\n"


class TransactionTraceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def capture(self, data, name="events.log"):
        path = self.root / name
        path.write_bytes(data if isinstance(data, bytes) else data.encode("utf8"))
        return Source(path)

    def test_native_inline_and_json(self):
        expected = trace(self.capture(TEXT))
        self.assertEqual(expected["status"], "observed")
        self.assertTrue(expected["truncated"])
        self.assertFalse(expected["partial"])
        for key, value in dict(
            pick_risk=2, pick_busy=1, pick_clear=1, overlap=2, replay_early=1, replay_mismatch=1
        ).items():
            self.assertEqual(expected["counts"][key], value)
        w = expected["witness"]
        self.assertEqual((w["matches_previous"], w["matches_return"]), (True, False))
        self.assertEqual(w["next_call"]["arguments"]["start"], "20")
        actions = {r["action"]: r for r in w["timeline"]}
        self.assertEqual(actions["retire_with_survivor"]["time"], "16")
        self.assertEqual(actions["replay"]["data"], "0x7b")
        self.assertEqual(actions["return"]["data"], "0x42")
        self.assertEqual(actions["previous_return"]["id"], 5)
        mapped = Source(DEMO / "mapped.txt")
        self.assertEqual(trace(mapped)["status"], "no_events")
        records = []
        for row in TEXT.splitlines():
            parts = row.split()
            fields = dict(word.split("=") for word in parts if "=" in word)
            fields["event"] = parts[1].lower()
            fields["ns"] = int(fields["ns"])
            records.append(json.dumps(fields))
        for result in (
            trace(mapped, mapping=MAP),
            trace(self.capture("\n".join(records), "a.jsonl")),
        ):
            for k in ("counts", "examples", "witness", "samples", "channels"):
                self.assertEqual(expected[k], result[k])

    def test_same_edge_and_ambiguous_edge(self):
        events = FIRST + SECOND + THIRD.replace("ns=3", "ns=2.00")
        got = trace(self.capture(events))
        self.assertEqual(got["counts"]["replay_same_edge"], 1)
        self.assertEqual(got["counts"]["replay_early"], 0)
        got = trace(self.capture(FIRST * 2 + SECOND + THIRD + "ns=4 RESET\nns=5 PICK slot=3"))
        self.assertEqual(got["issues"], {"ambiguous_accept": 1})
        self.assertEqual(got["channels"]["accept"], 2)
        self.assertEqual(got["counts"]["accept"], 0)
        self.assertEqual(got["counts"]["pick"], 1)
        self.assertTrue(any("RESET" in w for w in got["warnings"]))

    def test_end_of_log_is_not_proof(self):
        out = trace(self.capture(FIRST + SECOND))
        self.assertEqual(out["counts"]["replay_unconfirmed"], 1)
        self.assertEqual(out["counts"]["replay_early"], 0)
        self.assertNotIn("witness", out)
        out = trace(self.capture(FIRST + SECOND + THIRD))
        self.assertEqual(out["counts"]["replay_early"], 1)
        self.assertIsNone(out["witness"]["matches_return"])

    def test_category_filter_pages(self):
        cap = self.capture(TEXT)
        one = trace(cap, category="overlap", slot=2)
        self.assertEqual(one["next_offset"], 1)
        two = trace(cap, category="overlap", offset=one["next_offset"])
        self.assertNotIn("next_offset", two)
        self.assertEqual(
            one["examples"]["overlap"] + two["examples"]["overlap"],
            trace(cap, category="overlap", limit=6)["examples"]["overlap"],
        )
        self.assertEqual(trace(cap, slot=0)["counts"]["overlap"], 0)
        self.assertEqual(trace(cap, slot=0)["channels"], one["channels"])
        for args in (dict(offset=1), dict(category="unknown")):
            with self.assertRaises(ValueError):
                trace(cap, **args)

    def test_gap_never_bridges_or_splits_timestamp(self):
        for gap in (
            b"\xff",
            b"x" * 8193,
            b"ns=2 ps=2 RESET",
            b"ps=3 RESET",
            b"ns=1 RESET",
            b"ns=2 RETURN id=4 id=5",
            b"ns=2 RETURN id=x",
            b"ns=2 RETURN id=4 last=x",
            b"RESET",
            b"ns=2 REPLAY RETIRE slot=2 stream=0",
            b"ns=2 PICK slot=9007199254740992",
        ):
            with self.subTest(gap=gap[:60]):
                out = trace(self.capture((FIRST + SECOND).encode() + gap + b"\n" + THIRD.encode()))
                self.assertTrue(out["partial"])
                self.assertEqual(out["through"], "1")
                self.assertEqual(out["counts"]["replay"], 0)
        for key, value in (("_MAX_LINES", 2), ("_MAX_BYTES", len(FIRST + SECOND))):
            with patch.object(evidence, key, value):
                out = trace(self.capture(FIRST + SECOND + THIRD))
                self.assertTrue(out["partial"])
                self.assertEqual(out["through"], "1")
        for row in ('{"ns":1,"ns":2,"event":"RESET"}', "{"):
            out = trace(self.capture(row + '\n{"ns":4,"event":"RESET"}', "broken.ndjson"))
            self.assertTrue(out["partial"])
            self.assertEqual(out["samples"], 0)

    def test_wrong_response_slot_invalidates_later_verdicts_until_reset(self):
        rows = (
            FIRST
            + """ns=2 RETURN id=4 slot=3 data=10
ns=3 REPLAY slot=2 stream=0 data=10
ns=4 ACCEPT slot=2 stream=1 id=4
ns=5 RETURN id=4 slot=2 data=11
"""
        )
        out = trace(self.capture(rows))
        self.assertEqual(out["counts"]["replay_unconfirmed"], 1)
        self.assertEqual(out["counts"]["replay_early"], 0)
        self.assertEqual(out["counts"]["replay_mismatch"], 0)
        self.assertNotIn("witness", out)
        out = trace(
            self.capture(
                rows + "ns=6 RESET\nns=7 ACCEPT slot=2 stream=0 id=4\n"
                "ns=8 REPLAY slot=2 stream=0\nns=9 RETURN id=4"
            )
        )
        self.assertEqual(out["counts"]["replay_early"], 1)

    def test_previous_retire_visible_after_multibeat_replay(self):
        rows = (
            FIRST
            + """ns=2 RETURN id=4 last=0 data=10
ns=3 RETURN id=4 data=11
ns=4 ACCEPT slot=2 stream=1 id=5
ns=5 RETURN id=5 last=0 data=20
ns=6 REPLAY slot=2 stream=1 last=0 data=20
ns=7 REPLAY slot=2 stream=1 data=11
ns=8 RETIRE slot=2 stream=0
ns=9 RETURN id=5 data=21"""
        )
        out = trace(self.capture(rows))
        self.assertEqual(out["witness"]["beat"], 2)
        for group in ("replay_mismatch", "replay_early"):
            prior = out["examples"][group][0]["previous"]
            self.assertEqual(prior["retire"]["time"], "8")
            self.assertEqual(prior["return"]["time"], "3")
        self.assertNotIn("_previous_beat", json.dumps(out))

    def test_conflicting_labels_do_not_erase_retirements(self):
        for label in (
            "RETIRE event=debug",
            "event=RESET RETIRE",
            "event=RETIRE event=debug",
            "debug reset remains low",
            "still waiting for flush",
        ):
            with self.subTest(label=label):
                text = FIRST + "ns=2 " + label + " stream=0 slot=2\nns=3 PICK slot=2 busy=0\n"
                out = trace(self.capture(text))
                self.assertTrue(out["partial"])
                self.assertEqual(out["counts"]["pick_clear"], 0)
        out = trace(self.capture(FIRST + "ns=2 event=retire RETIRE slot=2 stream=0"))
        self.assertEqual(out["counts"]["retire"], 1)

    def test_prose_is_not_a_canonical_ledger_event(self):
        for note in ("NOTE function return value", "log accept return id=4",
                     "INFO pick item slot=2", "monitor REPLAY RETIRE slot=2 stream=0"):
            with self.subTest(note=note):
                out = trace(self.capture(FIRST + "ns=2 " + note + "\n" + SECOND + THIRD))
                self.assertEqual(out["status"], "observed")
                self.assertEqual(out["ignored_rows"], 1)
                self.assertEqual(out["counts"]["replay_early"], 1)
        for text in ("ns=2 RETURN", "ns=2 NOTE event=RETURN", "ns=2 RETURN PICK id=4"):
            self.assertTrue(trace(self.capture(FIRST + text + "\n" + THIRD))["partial"])

    def test_explicit_mapped_and_split_time_labels(self):
        for text in ("ns=2 NOTE event=RETURN id=4", "@ 2 ns RETURN id=4",
                     "time=2 ns return id=4", "ns=2 id=4 RETURN", "time:2ns RETURN id=4"):
            with self.subTest(text=text):
                out = trace(self.capture(FIRST + text + "\n"))
                self.assertEqual(out["counts"]["return"], 1)
        out = trace(self.capture("ns=2 NOTE function return value id=4\n"),
                    mapping="return return id=id")
        self.assertEqual(out["channels"]["return"], 1)

    def test_stop_before_rejected_edge(self):
        with patch.object(ownership, "_MAX", 2):
            for size in (3, 4):
                rows = "".join(FIRST.replace("ns=1", f"ns={n}") for n in range(1, size + 1))
                out = trace(self.capture(rows))
                self.assertTrue(out["stopped"])
                self.assertTrue(out["partial"])
                self.assertEqual(
                    (out["samples"], out["channels"]["accept"], out["through"]), (2, 2, "2")
                )
        out = trace(self.capture("ns=1 PICK slot=3\n" * 129))
        self.assertEqual(out["samples"], 0)
        self.assertIn("128 events", out["warnings"][0])

    def test_mapping_rules(self):
        for bad in (
            "",
            "# comment",
            "x if=who",
            "X pick slot=a slot=b",
            "X pick slot=__a()",
            "X pick slot=f[3:0]",
            "X pick slot=0 has=2",
            "X pick slot=0 other=3",
            "X accept slot=2",
            "A,A reset",
            "A reset;" * 33,
            " " * 4097,
            "my.map",
        ):
            with self.subTest(bad=bad[:60]), self.assertRaises(ValueError):
                parse_map(bad)
        rows = "ns=2 event=SEL ok=0 slot=X\nns=3 CMD ok=1 slot=2 bits=x\n"
        config = "SEL,CMD pick if=ok slot=slot busy=bits[slot]"
        out = trace(self.capture(rows), mapping=config)
        self.assertEqual(out["unknown"], {"busy": 1})
        self.assertEqual(out["counts"]["pick"], 1)
        self.assertEqual(out["status"], "partial")
        self.assertTrue(
            trace(self.capture(rows.replace("ok=0", "ok=X")), mapping=config)["partial"]
        )
        cfg = self.root / "long.map"
        cfg.write_bytes(b" " * 17000)
        with self.assertRaises(ValueError):
            load_map(self.capture(TEXT), cfg)
        with self.assertRaises(ValueError):
            trace(self.capture("$enddefinitions $end", "a.vcd"))

    def test_stale(self):
        cap = self.capture(TEXT)
        (self.root / "events.log").write_bytes(b"")
        out = trace(cap)
        self.assertEqual(out["status"], "stale")
        self.assertEqual(out["counts"], {})
        self.assertNotIn("witness", out)

    def test_cli_and_mcp(self):
        (self.root / "test.sv").write_text("module demo; endmodule", encoding="utf8")
        cmd = [sys.executable, "-I", "-B", str(HOME / "lens.py")]
        db = ["--db", str(self.root / "test.db")]
        root = ["--root", str(self.root)]
        opt = ["--event-map", str(DEMO / "fields.map")]
        cap = ["--capture", str(DEMO / "mapped.txt")]
        subprocess.check_output(cmd + ["index"] + db + root)
        got = json.loads(
            subprocess.check_output(
                cmd + ["query"] + db + cap + opt + ["transaction_trace", "--json"]
            )
        )
        self.assertEqual(got["mapping"], "configured")
        self.assertEqual(got["witness"]["slot"], 2)
        with closing(Stdio(cmd + ["serve"] + db + cap + opt + root, subprocess.DEVNULL)) as cli:
            cli.rpc("initialize", {"protocolVersion": "2025-11-25"})
            cli.rpc("notifications/initialized", {}, notify=True)
            self.assertEqual(cli.call("overview")["capture"]["event_map"], "configured")
            self.assertEqual(cli.call("transaction_trace")["witness"], got["witness"])
            self.assertEqual(
                cli.call("transaction_trace", mapping="FOO reset")["status"], "no_events"
            )
            rows = cli.call("trace_events", **got["witness"]["next_call"]["arguments"])["rows"]
            self.assertEqual(rows[0]["time"], "20")
            for args in (dict(path="x"), dict(slot=True), dict(limit=7), dict(offset=1)):
                with self.assertRaises(RuntimeError):
                    cli.call("transaction_trace", **args)
