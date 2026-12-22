"""End-to-end trace_events tests including MCP serialization and bounded log windows."""

import io
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import evidence
import protocol


def record(n, *, scope="rx", clock="clk", sample="pre", edge="pos", event="TAKE", extra=""):
    return (f"ns={n} {event} scope={scope} clock={clock} sample={sample} edge={edge} "
            f"valid=1 data={n % 3}{extra}\n")


def request(args):
    return dict(jsonrpc="2.0", id=2, method="tools/call",
                params=dict(name="trace_events", arguments=args))


class EventTable(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "samples.log"
        self.reader = SimpleNamespace()

    def attach(self, data):
        self.path.write_bytes(data if isinstance(data, bytes) else data.encode("utf8"))
        protocol.attach(self.reader, self.path)

    def ask(self, error=False, **args):
        reply = protocol._reply(request(args), self.reader)
        self.assertNotIn("error", reply)
        result = reply["result"]
        text = result["content"][0]["text"]
        self.assertLessEqual(len(text.encode("utf8")), protocol.MAX_BYTES)
        if error:
            self.assertTrue(result["isError"])
            return text
        self.assertFalse(result.get("isError"), text)
        self.assertEqual(result["structuredContent"], json.loads(text))
        return result["structuredContent"]

    def test_stdio_tool_listing_and_exact_legacy_and_modern_payloads(self):
        self.attach(record(1) + record(2))
        for version in ("2025-03-26", "2025-11-25"):
            requests = [dict(jsonrpc="2.0", id=0, method="initialize", params=dict(protocolVersion=version)),
                        dict(jsonrpc="2.0", id=1, method="tools/list"), request(dict(compact=True))]
            input_bytes = b"".join((json.dumps(q) + "\n").encode("utf8") for q in requests)
            sink = io.BytesIO()
            with patch("sys.stdin", SimpleNamespace(buffer=io.BytesIO(input_bytes))), \
                    patch("sys.stdout", SimpleNamespace(buffer=sink)):
                protocol.serve(self.reader)
            hello, listing, result = [json.loads(line)["result"] for line in sink.getvalue().splitlines()]
            self.assertEqual(hello["protocolVersion"], version)
            tool, = [t for t in listing["tools"] if t["name"] == "trace_events"]
            spec = tool["inputSchema"]["properties"]
            self.assertEqual(spec["compact"]["type"], "boolean")
            self.assertEqual(spec["lines"]["maxItems"], 48)
            self.assertTrue(spec["lines"]["uniqueItems"])
            text = result["content"][0]["text"]
            self.assertEqual(json.loads(text)["matched"], 2)
            self.assertLessEqual(len(text.encode("utf8")), protocol.MAX_BYTES)
            if version == "2025-03-26":
                self.assertNotIn("structuredContent", result)
            else:
                self.assertEqual(result["structuredContent"], json.loads(text))

    def test_group_identity_and_lossless_keys_with_no_carry_forward(self):
        cases = ({}, dict(scope="RX"), dict(clock="clk2"), dict(sample="post"),
                 dict(edge="neg"), dict(event="POP"))
        original = [record(10 + i, **c, extra=" held=1" if i == 0 else "")
                    for i in range(2) for c in cases]
        self.attach("".join(original))
        out = self.ask(compact=True)
        self.assertEqual(len(out["shared"]), len(cases))
        self.assertEqual([r["line"] for r in out["rows"]], list(range(1, len(original) + 1)))
        for row, raw in zip(out["rows"], original):
            header = out["shared"][row["group"]]
            self.assertNotIn("held=", header)
            stamp, event, *fields = raw.split()
            self.assertEqual(stamp, out["time_unit"] + "=" + row["time"])
            self.assertEqual(header.split()[0], event)
            self.assertCountEqual(header.split()[1:] + row["text"].split(), fields)
        # Selecting a subset must recompute shared fields solely from that subset.
        subset = self.ask(compact=True, lines=[7, 1])
        self.assertEqual([r["line"] for r in subset["rows"]], [1, 7])
        self.assertEqual(len(subset["shared"]), 1)

    def test_unknown_metadata_and_duplicate_fields_stay_verbatim(self):
        cases = [record(1, extra=extra) for extra in (" valid=0", " VALID=0", " phase=post",
                                                       " clk=other", " clock=other", " event=POP")]
        cases.extend([record(2, sample="x"), record(3, scope="X"), record(4, clock="unknown")])
        self.attach("".join(cases * 2))
        out = self.ask(compact=True)
        self.assertFalse(out["shared"])
        self.assertEqual([r["text"] for r in out["rows"]], [s.strip() for s in cases * 2])

    def test_untrusted_rows_and_mixed_units_retain_diagnostics(self):
        self.attach("t=5 ALARM\n" + record(6) + record(7).rstrip())
        out = self.ask(compact=True)
        self.assertEqual(out["rows"][0]["weak_time_field"], "t")
        self.assertTrue(out["rows"][2]["unterminated"])
        self.assertEqual(out["confidence"]["unterminated"]["line"], 3)
        self.assertFalse(out["shared"])
        self.attach(record(1) + record(2) + "ps=2 A\n")
        mixed = self.ask(compact=True)
        self.assertEqual(mixed["time_unit"], "mixed")
        self.assertTrue(mixed["partial"])
        self.assertFalse(mixed["shared"])

    def test_literal_terms_inclusive_time_limits_and_no_match(self):
        self.attach(record(1) + record(2, event="XFER") + record(3) + record(4))
        out = self.ask(compact=True, terms="take xfer", start="1", end="3", limit=2)
        self.assertEqual((out["matched"], out["truncated"]), (3, True))
        self.assertEqual([r["time"] for r in out["rows"]], ["2", "3"])
        empty = self.ask(compact=True, terms="readback")
        self.assertEqual((empty["status"], empty["rows"], empty["truncated"]), ("no_match", [], False))
        self.ask(error=True, compact=True, start="12", end="3")

    def test_exact_lines_sorted_duplicates_rejected_and_blank_records_missing(self):
        self.attach(record(1) + "\n" + record(3) + record(3))
        out = self.ask(lines=[8, 4, 3, 2, 1])
        self.assertEqual(out["missing_lines"], [2, 8])
        self.assertEqual([r["line"] for r in out["rows"]], [1, 3, 4])
        self.assertEqual([r["text"] for r in out["rows"]], [record(i).strip() for i in (1, 3, 3)])
        for value in ([1, 1], [], [True], [None], ["1"], [1.0], [0], [2**53], list(range(1, 50))):
            self.ask(error=True, lines=value)
        for opts in (dict(start="2"), dict(from_line=1), dict(limit=2), dict(terms="rx"),
                     dict(tail=False), dict(compact=False)):
            self.ask(error=True, lines=[1], **opts)
        self.ask(error=True, compact=True, from_line=1)
        self.ask(error=True, compact=True, tail=False)
        self.ask(error=True, compact=True, limit=65)

    def test_byte_only_tail_never_invents_line_numbers_even_with_other_warnings(self):
        raw = (record(1) + record(2) + record(3)).encode()
        for prefix in (b"", b"\xff\n"):
            self.attach(b"ignored\n" + prefix + raw)
            with patch.object(evidence, "_MAX_BYTES", len(prefix) + len(raw)):
                out = self.ask(compact=True)
                self.assertTrue(out["partial"])
                self.assertFalse(out["physical_lines"])
                self.assertIn("byte", self.ask(error=True, lines=[1, 3]).lower())
            self.assertEqual(len(out["rows"]), 3)
            self.assertTrue(out["shared"])
            for row in out["rows"]:
                self.assertIsNone(row["line"])
                self.assertTrue(self.path.read_bytes()[row["byte"]:].startswith(
                    ("ns=" + row["time"] + " ").encode("ascii")))

    def test_line_only_window_preserves_absolute_lines_including_unterminated_end(self):
        for end in ("", "\n"):
            self.attach(record(1) + record(2) + record(3).strip() + end)
            with patch.object(evidence, "_MAX_LINES", 2):
                out = self.ask(lines=[1, 2, 3, 4])
            self.assertTrue(out["partial"])
            self.assertEqual([r["line"] for r in out["rows"]], [2, 3])
            self.assertEqual(out["missing_lines"], [4])
            self.assertEqual(out["unavailable_lines"], [1])

    def test_unreadable_selected_records_and_unclipped_long_fields(self):
        oversized = b"y" * (evidence._MAX_LINE + 1)
        long_row = record(4, extra=" note=" + "a" * 4000)
        self.attach(record(1).encode() + b"\xff\n" + oversized + b"\n" + long_row.encode())
        out = self.ask(lines=[1, 2, 3, 4])
        self.assertTrue(out["partial"])
        self.assertEqual(out["unavailable_lines"], [2, 3])
        self.assertEqual(out["missing_lines"], [])
        self.assertEqual(out["rows"][-1]["text"], long_row.strip())
        self.assertFalse(out["truncated"])

    def test_unaddressable_large_capture_fails_fast_but_stale_takes_precedence(self):
        self.attach(record(1) + record(2))
        with patch.object(evidence, "_MAX_BYTES", 16):
            with patch.object(self.reader.capture, "query", side_effect=AssertionError("unnecessary scan")):
                self.assertIn("byte", self.ask(error=True, lines=[2]).lower())
            self.path.write_bytes(b"replaced\n")
            self.assertEqual(self.ask(lines=[2])["status"], "stale")

    def test_no_lossy_row_clipping_and_omissions_are_separate_from_missing(self):
        records = [record(i, extra=' note="' + "示例" * 300 + '"') for i in range(1, 48)]
        self.attach("".join(records))
        out = self.ask(lines=list(range(1, 49)), compact=True)
        self.assertTrue(out["truncated"])
        self.assertEqual(out["missing_lines"], [48])
        self.assertTrue(out["omitted_lines"])
        self.assertEqual(out["matched"], 47)
        self.assertEqual(out["omitted_lines"] + [r["line"] for r in out["rows"]], list(range(1, 48)))
        self.assertGreaterEqual(len(out["rows"]), 6)
        for row in out["rows"]:
            self.assertEqual(row["text"], records[row["line"] - 1].strip())
            self.assertNotIn("clipped", row)
        self.attach(record(1, extra=" " + "\x01" * 4000))
        self.assertIn("budget", self.ask(error=True, compact=True))

    def test_tail_cap_and_freshness(self):
        self.attach("".join(record(i) for i in range(1, 250)))
        out = self.ask(compact=True)
        self.assertTrue(out["truncated"])
        self.assertEqual(out["matched"], 249)
        self.assertEqual(len(out["rows"]), 192)
        self.assertEqual(out["rows"][-1]["line"], 249)
        self.assertEqual(out["freshness"]["status"], "verified")
        self.path.write_bytes(b"ns=3 rewritten\n")
        for args in (dict(compact=True), dict(lines=[1])):
            out = self.ask(**args)
            self.assertEqual(out["status"], "stale")
            self.assertEqual(out["freshness"]["status"], "stale")
            self.assertFalse(out["rows"])
            self.assertNotIn("shared", out)

    def test_ordinary_trace_unchanged_and_unsupported_formats_declined(self):
        self.attach(record(1))
        self.assertNotIn("shared", self.ask(tail=True))
        for ext in (".jsonl", ".vcd"):
            self.path = self.path.with_suffix(ext)
            self.attach("{}\n")
            self.ask(error=True, lines=[1])
            self.ask(error=True, compact=True)
        self.path = self.path.with_suffix(".log")
        self.attach(record(1))
        self.reader.capture.event_rules = {}
        self.ask(error=True, compact=True)
