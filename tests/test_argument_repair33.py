"""An MCP correction must preserve all requested evidence and consume just one tool call."""

from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import argument_repair
import evidence
from mcp_bench import Stdio
import protocol


ROOT = Path(__file__).resolve().parents[1]


def claims(n):
    return [dict(line=i, field="data", value=hex(i)) for i in range(1, n + 1)]


class ArgumentRepair(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "capture.log"
        self.path.write_bytes(
            "".join(f"ns={i} DATA data={i}\n" for i in range(1, 21)).encode()
        )
        self.reader = SimpleNamespace(call=Mock(return_value={"text": "actual source"}))
        protocol.attach(self.reader, self.path)

    def ask(self, name, **args):
        original = deepcopy(args)
        out = argument_repair.call(
            self.reader, name, args, protocol.invoke, protocol.validate, protocol.MAX_BYTES
        )
        self.assertEqual(args, original)
        self.assertLessEqual(len(protocol.encode(out).encode()), protocol.MAX_BYTES)
        return out

    def remaining(self, out, total, processed):
        self.assertTrue(out["partial"])
        repair = out["argument_repair"]
        self.assertEqual(repair["total"], total)
        self.assertEqual(repair["processed"], processed)
        self.assertEqual(repair["remaining"], total - processed)
        calls = repair["next_calls"]
        self.assertEqual(out["next_call"], calls[0])
        for item in calls:
            protocol.validate(item["name"], item["arguments"], observed=True)
        return [item["arguments"] for item in calls]

    def test_anchors_stay_in_order_including_duplicates_and_large_context(self):
        lines = [5, 2, 5, 1, 99, 3, 6, 10, 4, 7, 11, 8, 12]
        for context in (0, 24, 25, 512):
            with self.subTest(context=context):
                self.reader.call.reset_mock()
                out = self.ask("snippet", file="src.sv", line=5, also=lines[1:], context=context)
                self.reader.call.assert_called_once()
                first = self.reader.call.call_args.args[1]
                rest = self.remaining(out, len(lines), 6 if context <= 24 else 1)
                seen = []
                for batch in [first, *rest]:
                    self.assertEqual(batch["file"], "src.sv")
                    self.assertEqual(batch["context"], context)
                    if context > 24:
                        self.assertNotIn("also", batch)
                    seen.extend([batch["line"], *batch.get("also", [])])
                self.assertEqual(seen, lines)

    def test_already_legal_calls_at_limits_are_unchanged(self):
        for name, args in (
            ("snippet", dict(file="src.sv", line=1, also=[2, 3, 4, 5, 6], context=24)),
            ("snippet", dict(file="src.sv", line=1, context=512)),
            ("transaction_chain", dict(answer_review=dict(values=claims(8)))),
            ("trace_events", dict(limit=64, tail=True)),
        ):
            with self.subTest(name=name, args=args):
                expected = protocol.invoke(self.reader, name, args)
                self.assertEqual(self.ask(name, **args), expected)

    def test_mismatch_in_later_claim_is_pending_and_reproducible(self):
        values = claims(17)
        values[-1]["value"] = "0xDEAD"
        common = dict(lines=[2, 5], draft="检查样本。" * 600)
        initial = dict(answer_review=dict(common, values=values[:8]))
        expected = protocol.invoke(self.reader, "transaction_chain", initial)
        with patch.object(self.reader.capture, "query", wraps=self.reader.capture.query) as read:
            out = self.ask("transaction_chain", answer_review=dict(common, values=values))
            read.assert_called_once()
        self.assertEqual({k: out[k] for k in expected}, expected)
        self.assertEqual([item["status"] for item in out["values"]], ["matched"] * 8)
        pending = self.remaining(out, 17, 8)
        self.assertIn("remaining values only", out["argument_repair"]["reason"])
        self.assertEqual(len(pending), 2)
        for batch, tail in zip(pending, (values[8:16], values[16:])):
            self.assertEqual(batch, {"answer_review": {"values": tail}})
        final = self.ask("transaction_chain", **pending[-1])
        self.assertEqual(final["status"], "contradicted")
        self.assertEqual(final["values"][0]["line"], 17)
        self.assertNotIn("argument_repair", final)

    def test_no_partial_execution_if_any_batch_is_invalid(self):
        base = dict(file="src.sv", line=1, also=[2] * 6)
        for args in (
            dict(base, also=[1] * 6 + [True]),
            dict(base, also=[1] * 6 + [0], context=30),
            dict(base, extra=False),
            dict(base, context=513),
            dict(base, also=[3] * 96),
            dict(file="src.sv", also=[1] * 9),
        ):
            with self.assertRaises(ValueError):
                self.ask("snippet", **args)
        self.reader.call.assert_not_called()
        with patch.object(self.reader.capture, "query") as read:
            for args in (
                dict(answer_review=dict(values=claims(8) + [dict(line=9, field="data", value=-1)])),
                dict(answer_review=dict(values=claims(9)), review=True),
                dict(answer_review=dict(values=claims(129))),
                dict(answer_review=dict(values=claims(9), draft="测" * 4097)),
            ):
                with self.assertRaises(ValueError):
                    self.ask("transaction_chain", **args)
            read.assert_not_called()

    def test_never_drop_evidence_to_fit_a_continuation(self):
        raw = {"text": "测" * 4800}
        self.reader.call.return_value = raw
        with self.assertRaisesRegex(ValueError, "budget"):
            self.ask("snippet", file="src.sv", line=1, also=[2] * 6)
        self.assertEqual(raw["text"], "测" * 4800)

    def test_mapped_captures_vcd_and_unattached_sessions_remain_strict(self):
        args = dict(file="src.sv", line=1, also=[2], context=25)
        request = {"method": "tools/call", "params": {"name": "snippet", "arguments": args}}
        for field in ("chain_rules", "event_rules"):
            with patch.object(self.reader.capture, field, {}, create=True):
                self.assertTrue(protocol.handle(request, self.reader)["isError"])
        vcd = self.root / "capture.vcd"
        vcd.write_bytes(b"$enddefinitions $end\n#1\n")
        protocol.attach(self.reader, vcd)
        self.assertTrue(protocol.handle(request, self.reader)["isError"])
        del self.reader.capture
        self.assertTrue(protocol.handle(request, self.reader)["isError"])
        self.reader.call.assert_not_called()

    def test_exact_raw_window_preserves_offsets_filters_and_confidence(self):
        prefix = "前缀\r\n\r\n".encode()
        self.path.write_bytes(prefix + b"ns=5 FIRST data=9\r\nns=6 LAST data=7")
        protocol.attach(self.reader, self.path)
        with self.assertRaises(ValueError):
            protocol.invoke(self.reader, "trace_events", {"from_line": 3})
        page = self.ask("trace_events", from_line=3, limit=1)
        self.assertEqual(page["rows"][0]["byte"], len(prefix))
        self.assertEqual(page["rows"][0]["line"], 3)
        self.assertEqual(page["rows"][0]["text"], "ns=5 FIRST data=9")
        self.assertTrue(page["partial"])
        self.assertTrue(page["truncated"])
        self.assertEqual(page["argument_repair"]["from_line"], 3)
        filtered = self.ask("trace_events", from_line=3, terms="LAST", start="6", end="6")
        self.assertEqual([r["line"] for r in filtered["rows"]], [4])
        self.assertTrue(filtered["rows"][0]["unterminated"])
        self.assertEqual(filtered["confidence"]["unterminated"]["line"], 4)
        self.assertIsNone(getattr(self.reader.capture, "transaction_scan", None))
        for args in (dict(from_line=2), dict(from_line=3, tail=True), dict(from_line=True)):
            with self.assertRaises(ValueError):
                self.ask("trace_events", **args)

    def test_bad_json_record_cannot_be_replaced_by_next_row(self):
        path = self.root / "capture.jsonl"
        path.write_bytes(b'bad JSON\n{"event":"TAKE","ns":1e-8}\n')
        protocol.attach(self.reader, path)
        with self.assertRaises(ValueError):
            self.ask("trace_events", from_line=1)
        row = self.ask("trace_events", from_line=2)["rows"][0]
        self.assertEqual(row["time"], "0.00000001")
        self.assertIn("1e-8", row["text"])

    def test_no_scan_advancement_or_stale_rebinding(self):
        with patch.object(evidence, "_MAX_BYTES", 10):
            with self.assertRaisesRegex(ValueError, "transaction_trace"):
                self.ask("trace_events", from_line=2)
        with patch.object(evidence, "_MAX_LINES", 3):
            with self.assertRaisesRegex(ValueError, "transaction_trace"):
                self.ask("trace_events", from_line=4)
            self.assertIsNone(getattr(self.reader.capture, "transaction_scan", None))
            scan = self.ask("transaction_trace")
        with self.assertRaisesRegex(ValueError, "scanned transaction prefix"):
            self.ask("trace_events", from_line=4)
        self.assertNotIn("argument_repair", self.ask("trace_events", from_line=2))
        final = self.ask("transaction_trace", **scan["next_call"]["arguments"])
        self.assertTrue(final["scan"]["complete"])
        protocol.attach(self.reader, self.path)
        self.path.write_bytes(b"ns=88 DIFFERENT\n")
        stale = self.ask("trace_events", from_line=1)
        self.assertEqual(stale["status"], "stale")
        self.assertEqual(stale["rows"], [])
        self.assertEqual(stale["freshness"]["status"], "stale")

    def test_stdio_mcp_repairs_without_relaxing_the_strict_api(self):
        (self.root / "src.sv").write_bytes(b"module top;\n" + b"// pad\n" * 99 + b"endmodule\n")
        command = [sys.executable, "-IB", str(ROOT / "lens.py")]
        db = ["--db", str(self.root / "demo.db")]
        subprocess.check_output(command + ["index", *db, "--root", str(self.root)])
        serve = command + ["serve", *db, "--capture", str(self.path)]
        with closing(Stdio(serve, subprocess.DEVNULL)) as cli:
            cli.rpc("initialize", {"protocolVersion": protocol.VERSIONS[0]})
            cli.rpc("notifications/initialized", {}, notify=True)
            args = dict(file="src.sv", line=31, also=[71], context=30)
            with self.assertRaises(protocol.ArgumentHint):
                protocol.validate("snippet", args)
            page = cli.call("snippet", **args)
            self.assertIn("1  module top;", page["text"])
            pending = self.remaining(page, 2, 1)
            self.assertIn("101  endmodule", cli.call("snippet", **pending[0])["text"])
            raw = cli.call("trace_events", from_line=4, limit=1)
            self.assertEqual(raw["rows"][0]["line"], 4)
            review = {"values": claims(9), "draft": "检查样本。" * 600}
            response = cli.rpc("tools/call", {
                "name": "transaction_chain", "arguments": {"answer_review": review},
            })
            checked = response["structuredContent"]
            self.remaining(checked, 9, 8)
            self.assertEqual(json.loads(response["content"][0]["text"]), checked)
            self.assertNotIn(review["draft"], response["content"][0]["text"])
