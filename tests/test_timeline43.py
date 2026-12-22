"""Recover every timestamp, physical reference and token from the timeline view."""
import unittest
from unittest.mock import patch

import evidence
import protocol
import test_event_table42 as base


def reconstruct(packet):
    """Expand only explicit samples. Never forward fill or interpolate."""
    result = {}
    for stream in packet["rows"]:
        if "samples" not in stream:
            result[stream["line"]] = stream["text"].split()
            continue
        for run in stream["samples"]:
            coords, data = run.split(" | ")
            fields = stream["columns"].split()
            assert len(fields) == len(data.split())
            exact = ["=".join(pair) for pair in zip(fields, data.split())]
            for sample in coords.split():
                number, time = sample.split("@")
                line = int(number[1:])
                assert number.startswith("L") and line not in result
                result[line] = [packet["time_unit"] + "=" + time, *stream["fixed"].split(), *exact]
    return result


class Timeline(unittest.TestCase):
    setUp = base.EventTable.setUp
    attach = base.EventTable.attach
    ask = base.EventTable.ask

    def check_samples(self, out, rows, lines):
        actual = reconstruct(out)
        self.assertEqual(sorted(actual), list(lines))
        self.assertEqual(out["returned"], len(actual))
        for line, tokens in actual.items():
            expected = rows[line - 1].split()
            self.assertEqual(tokens[:2], expected[:2])
            self.assertCountEqual(tokens[2:], expected[2:])

    def test_interleaved_clocks_post_missing_fields_and_reused_values(self):
        rows = [
            base.record(1, extra=" tag=0x001"),
            base.record(1, sample="post"),
            base.record(10, extra=" tag=0x001"),
            base.record(10, scope="other", extra=" tag=0x001"),
            base.record(10, clock="slow"),
            base.record(10, edge="neg"),
            base.record(11, extra=" tag=0xxx"),
            base.record(12, extra=" tag=0x001"),
            base.record(13),
            base.record(14, event="OTHER"),
        ]
        self.attach("".join(rows))
        out = self.ask(timeline=True)
        self.assertEqual(out["view"], "timeline")
        self.check_samples(out, rows, range(1, 11))
        self.assertEqual(len(out["rows"]), 7)
        self.assertEqual(out["rows"][0]["columns"], "data tag")
        self.assertEqual(out["rows"][0]["samples"][0], "L1@1 L3@10 | 1 0x001")
        self.assertEqual(out["rows"][0]["samples"][1], "L7@11 | 2 0xxx")
        self.assertFalse(out["truncated"])
        selected = self.ask(timeline=True, lines=[7, 3, 13])
        self.check_samples(selected, rows, (3, 7))
        self.assertEqual(selected["missing_lines"], [13])
        self.assertNotIn("fixed", self.ask(lines=[3])["rows"][0])

    def test_repeated_samples_are_explicit_and_bounded(self):
        rows = [base.record(i * 3, extra=" ptr=0x01") for i in range(1, 518)]
        self.attach("".join(rows))
        out = self.ask(timeline=True)
        self.assertEqual(out["matched"], 517)
        self.assertTrue(out["truncated"])
        self.check_samples(out, rows, range(6, 518))
        self.assertEqual(len(out["rows"][0]["samples"]), 1)
        self.assertEqual(out["rows"][0]["columns"], "")
        old = self.ask(compact=True)
        self.assertLess(len(protocol.encode(out)), len(protocol.encode(old)))
        self.assertLess(len(old["rows"]), out["returned"])

    def test_ambiguous_or_delimited_fields_are_never_encoded_as_columns(self):
        rows = [base.record(4, extra=tail) for tail in (
            " valid=2", " KEY=1 key=0", " tag=0@4", " tag=a|b", " event=E", " 控制=1",
        )]
        rows.append(base.record(5))
        self.attach("".join(rows))
        out = self.ask(timeline=True)
        raw = [r for r in out["rows"] if "text" in r]
        self.assertEqual([r["text"] for r in raw], [s.strip() for s in rows[:-1]])
        self.check_samples(out, rows, range(1, 8))

    def test_budgeted_suffix_round_trip_for_many_changing_wide_values(self):
        rows = [base.record(i, extra=" word=0x" + ("%0118x" % i)) for i in range(1, 190)]
        self.attach("".join(rows))
        out = self.ask(timeline=True)
        self.assertTrue(out["truncated"])
        self.assertGreater(out["returned"], 1)
        self.check_samples(out, rows, range(190 - out["returned"], 190))
        self.assertEqual(out["freshness"]["status"], "verified")
        self.path.write_bytes(b"ns=1 changed\n")
        self.assertEqual(self.ask(timeline=True)["status"], "stale")

    def test_no_fabricated_line_in_byte_tail_and_no_bypass_of_mapping_or_filters(self):
        self.attach("".join(base.record(i) for i in range(30)))
        with patch.object(evidence, "_MAX_BYTES", 730):
            out = self.ask(timeline=True)
            self.assertTrue(out["partial"])
            self.assertFalse(out["physical_lines"])
            self.assertTrue(out["rows"])
            self.assertTrue(all(r["line"] is None and "byte" in r for r in out["rows"]))
        for args in (dict(timeline=False), dict(timeline=1), dict(timeline=True, tail=False),
                     dict(timeline=True, from_line=2), dict(timeline=True, lines=[3], end="2")):
            self.ask(error=True, **args)
        self.reader.capture.event_rules = {}
        self.ask(timeline=True, error=True)
