"""Local simulation captures are explicit, finite and independent of the index."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import evidence
import evidence_vcd
from evidence import Source

VCD = """$date
  Jan 1
$end
$comment #100 1! $end
$timescale
  10 ps
$end
$scope module top $end
$var wire 1 ! clk $end
$var reg 4 # payload [3:0] $end
$scope module child $end
$var wire 1 ! sample $end
$upscope $end
$upscope $end
$enddefinitions $end
#0
$dumpvars
x!
bx #
$end
#10
1! b0010 #
#11
$comment 0! #12 $end
b10z1 #
#12345678901234567890
0!
"""


class CaptureTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)

    def create(self, text, name="a.log"):
        self.path = self.home / name
        self.path.write_bytes(text.encode("utf8") if isinstance(text, str) else text)
        return Source(self.path)

    def test_or_literals_casefold_and_decimal_bounds(self):
        s = self.create(
            "\ufeffMON ns=0 WARN timeout\r\nMON ns=1.009 ISSUE [1]\r\n"
            "MON ns=1.01 STORE [2]\nMON ns=1.1 LOAD [2]\nMON ns=2 STOP [1]"
        )
        rows = s.query("STORE [1] load", "1.010", "1.10")
        self.assertEqual([r["time"] for r in rows["rows"]], ["1.01", "1.1"])
        self.assertEqual(rows["time_unit"], "ns")
        self.assertFalse(rows["partial"])
        self.assertFalse(rows["truncated"])
        self.assertEqual(s.query("warn")["rows"][0]["text"], "MON ns=0 WARN timeout")
        self.assertEqual(s.query("*.log")["status"], "no_match")
        self.assertEqual(s.query("stop")["rows"][0]["line"], 5)
        self.assertNotIn(str(self.home), json.dumps(s.query()))

    def test_large_integer_times_and_untimed_rows(self):
        s = self.create("INFO @ 4 ps: hello\n$time=12345678901234567890\nmarker\n")
        out = s.query(start="12345678901234567890")
        self.assertEqual(out["matched"], 1)
        self.assertTrue(out["partial"])
        self.assertEqual(s.query(end="3.99")["matched"], 0)

    def test_time_search_agrees_with_full_scan(self):
        for head in ("x ", "", "id.", "field_", "#", "i$"):
            for name in (
                "ns",
                "ps",
                "ms",
                "us",
                "fs",
                "s",
                "TiMe",
                "$TIME",
                "ts",
                "timestamp",
                "t",
                "time_us",
                "S",
                "\u017f",
                "@",
            ):
                data = head + name + (" " if name == "@" else "=") + "12.5" + " " * 73 + "t=3"
                original = [
                    ((v[1] or "@").lower(), v[2], (v[3] or "").lower())
                    for v in evidence._LOG_TIME.finditer(data)
                ]
                self.assertEqual(list(evidence._labels(data, False)), original, data)

    def test_jsonl(self):
        s = self.create(
            '{"ns":1.4,"signal":"busy"}\n{"t":"2 ns","signal":"idle"}\n'
            '{"time_ns":3,"signal":"busy"}\n{"time":4,"v":"X"}\n',
            "test.JSONL",
        )
        self.assertEqual(s.summary()["format"], "jsonl")
        self.assertEqual(s.query("busy", start="2")["rows"][0]["time"], "3")
        self.assertEqual(s.query("idle")["rows"][0]["line"], 2)
        self.assertEqual(s.query(end="4")["matched"], 4)
        broken = self.create("bad\n[]\n" + "[" * 1500 + "]" * 1500, "a.ndjson").query()
        self.assertEqual(broken["rows"], [])
        self.assertTrue(broken["partial"])

    def test_mixed_units_and_ambiguous_json_do_not_look_complete(self):
        s = self.create(
            '{"event":"a","time":1,"time":2}\n{"time_ps":10}\n{"t":"1 ns"}\n', "e.jsonl"
        )
        visited = []
        result = s.query(visit=visited.append)
        self.assertTrue(result["partial"])
        self.assertEqual(result["time_unit"], "mixed")
        self.assertEqual([r["line"] for r in visited], [2, 3])
        self.assertEqual([r["time"] for r in visited], ["10", "1"])
        self.assertEqual(s.query(start="10")["matched"], 1)

    def test_explicit_time_beats_signal_names_in_both_orders(self):
        from sample_check import check

        for fmt in ("log", "jsonl"):
            for reverse in (False, True):
                with self.subTest(fmt=fmt, reverse=reverse):
                    lines = []
                    for ns, state, ok in [(10, 1, 0), (11, 10, 1)]:
                        fields = dict(event="ISSUE", s=state, t=state, ts=state, ns=ns, ok=ok)
                        if reverse:
                            fields = dict(reversed(list(fields.items())))
                        if fmt == "jsonl":
                            lines.append(json.dumps(fields))
                        else:
                            lines.append(" ".join(f"{k}={v}" for k, v in fields.items()))
                    src = self.create("\n".join(lines), f"signals.{fmt}")
                    q = src.query(start="10", end="10")
                    self.assertFalse(q["partial"])
                    self.assertEqual(q["time_unit"], "ns")
                    self.assertEqual([r["line"] for r in q["rows"]], [1])
                    result = check(src, "ISSUE", "ok", start="10", end="10")
                    self.assertEqual(result["status"], "violated")
                    self.assertEqual(result["counterexamples"][0]["line"], 1)

    def test_conflicting_time_never_grants_a_pass(self):
        from sample_check import check

        for filename, text in [
            ("a.log", "ns=2 ns=3 ISSUE ok=0\nns=2 ISSUE ok=1"),
            ("b.log", "ns=2 ps=2 ISSUE ok=0\nns=2 ISSUE ok=1"),
            ("c.log", "time=2 ns=3 ISSUE ok=0\nns=2 ISSUE ok=1"),
            ("d.log", "time_ps=2ns ISSUE ok=0\nns=2 ISSUE ok=1"),
            ("e.log", "t=2 ns=x ISSUE ok=0\nns=2 ISSUE ok=1"),
            ("f.log", "t=2 ts=3 ISSUE ok=0\nns=2 ISSUE ok=1"),
            (
                "g.jsonl",
                '{"time_ns":2,"time":3,"event":"ISSUE","ok":0}\n{"event":"ISSUE","ns":2,"ok":1}',
            ),
        ]:
            with self.subTest(filename=filename):
                src = self.create(text, filename)
                q = src.query()
                self.assertEqual(q["rows"][0]["time"], "")
                self.assertTrue(q["partial"])
                self.assertTrue(q["warnings"])
                filtered = check(src, "ISSUE", "ok", start="2", end="2")
                self.assertEqual(filtered["status"], "inconclusive")
                self.assertEqual(check(src, "ISSUE", "ok")["status"], "violated")

    def test_field_assignments_are_not_time_suffixes(self):
        log = self.create("t=9 s=1 ISSUE\ns=1 time=10 ISSUE\n$time=11 ts=1 ISSUE")
        q = log.query()
        self.assertEqual([r["time"] for r in q["rows"]], ["9", "10", "11"])
        self.assertFalse(q["partial"])
        self.assertEqual(q["time_unit"], "")
        clock = self.create("time_ns=9 @ 9.00 ns: ISSUE\nns=10.0 time=10 ISSUE")
        self.assertFalse(clock.query()["partial"])
        self.assertEqual(clock.query()["time_unit"], "ns")

    def test_long_match_keeps_visible_hit_after_case_folding(self):
        text = "ß" * 1350 + "ENDPOINT" + "物" * 530
        s = self.create(text)
        out = s.query(terms="EndPoint")
        found = out["rows"][0]
        self.assertTrue(out["truncated"])
        self.assertTrue(found["clipped"])
        self.assertIn("ENDPOINT", found["text"])
        p = found["char_offset"]
        self.assertEqual(found["text"], text[p : p + 1024])

    def test_vcd_names_aliases_unknowns_and_comments(self):
        s = self.create(VCD, "signals.VCD")
        all_rows = s.query()
        self.assertEqual(all_rows["format"], "vcd")
        self.assertEqual(all_rows["time_unit"], "10ps")
        self.assertFalse(all_rows["partial"])
        self.assertEqual(all_rows["matched"], 9)
        rows = s.query("payload")["rows"]
        self.assertEqual(rows[1]["signal"], "top.payload[3:0]")
        self.assertEqual(rows[1]["width"], 4)
        self.assertEqual(rows[1]["hex"], "0x2")
        self.assertNotIn("hex", rows[0])
        self.assertNotIn("hex", rows[2])
        self.assertEqual(rows[2]["value"], "10z1")
        self.assertEqual(s.query("sample", "10", "11")["matched"], 1)
        self.assertEqual(s.query(start="12345678901234567890")["matched"], 2)
        self.assertEqual(s.query(limit=1, tail=True)["rows"][0]["signal"], "top.child.sample")
        with self.assertRaises(ValueError):
            s.query(visit=list().append)

    def test_vcd_truncated_or_unsupported_marks_gaps(self):
        for broken in (
            "$scope module never_closed",
            "$enddefinitions $end\n#2 0!",
            "$enddefinitions $end\n#bad",
            VCD + "$unknown 1! $end",
            VCD + "#3",
            VCD + "b10111 #",
            VCD + "$dumpvars",
            VCD + "r0.1 !",
            VCD + "b1",
            VCD + "0" * 8700,
        ):
            with self.subTest(broken=broken[-20:]):
                q = self.create(broken, "x.vcd").query()
                self.assertTrue(q["partial"])
                self.assertTrue(q["warnings"])

    def test_vcd_budgets_and_unaligned_suffix(self):
        s = self.create(VCD, "x.vcd")
        for key in ("_MAX_TOKENS", "_MAX_NAMES", "_MAX_EVENTS"):
            with patch.object(evidence_vcd, key, 1):
                self.assertTrue(s.query()["partial"])
        with patch.object(evidence, "_MAX_BYTES", len(VCD) - 5):
            q = s.query(tail=True)
            self.assertTrue(q["partial"])
            self.assertLess(q["matched"], 9)

    def test_tail_and_prefix_limit_only_output(self):
        s = self.create("a\nb\nc\nd\ne")
        for tail, expected in [(False, ["a", "b"]), (True, ["d", "e"])]:
            visited = []
            q = s.query(limit=2, tail=tail, visit=visited.append)
            self.assertEqual([r["text"] for r in q["rows"]], expected)
            self.assertEqual([r["text"] for r in visited], list("abcde"))
            self.assertEqual(q["matched"], 5)
            self.assertTrue(q["truncated"])
            self.assertFalse(q["partial"])
        self.assertTrue(s.query(visit=lambda r: False)["partial"])

    def test_budget_never_creates_half_records(self):
        s = self.create("one\ntwo\nthree\nfour\n")
        with patch.object(evidence, "_MAX_BYTES", 7):
            q = s.query()
            self.assertTrue(q["partial"])
            self.assertEqual([r["text"] for r in q["rows"]], ["one"])
            q = s.query(tail=True)
            self.assertTrue(q["partial"])
            self.assertEqual([r["text"] for r in q["rows"]], ["four"])
            self.assertIsNone(q["rows"][0]["line"])
            self.assertEqual(q["rows"][0]["byte"], 14)
        with patch.object(evidence, "_MAX_BYTES", 5):
            self.assertEqual(s.query(tail=True)["rows"][0]["text"], "four")
        with patch.object(evidence, "_MAX_LINES", 2):
            for ending in ("", "\n"):
                s = self.create("one\ntwo\nthree\nfour" + ending)
                self.assertEqual(s.query(tail=True)["rows"][0]["line"], 3)
                self.assertEqual(s.query()["rows"][-1]["line"], 2)
                self.assertTrue(s.query(tail=True)["partial"])

    def test_oversize_and_utf8(self):
        s = self.create(b"\x80\n" + b"w" * 10000 + b"\npass")
        q = s.query()
        self.assertTrue(q["partial"])
        self.assertEqual([r["line"] for r in q["rows"]], [3])
        s = self.create(("A" * 4096 + "\n") * 64)
        visited = []
        latest = s.query(visit=visited.append, limit=64, tail=True)
        self.assertTrue(latest["truncated"])
        self.assertFalse(latest["partial"])
        self.assertTrue(latest["rows"][-1]["clipped"])
        self.assertEqual(latest["rows"][-1]["line"], 64)
        self.assertLess(len(json.dumps(latest).encode()), 12000)
        self.assertEqual(len(visited[0]["text"]), 4096)

    def test_changed_missing_and_replaced_file(self):
        s = self.create("normal")
        old = self.path.stat()
        other = self.home / "second"
        other.write_bytes(b"secret")
        os.utime(other, ns=(old.st_atime_ns, old.st_mtime_ns))
        other.replace(self.path)
        self.assertEqual(s.query()["status"], "stale")
        self.assertEqual(s.query()["rows"], [])
        self.path.unlink()
        self.assertEqual(s.query()["status"], "stale")
        s = self.create("line1\nline2")
        self.path.write_bytes(b"new data")
        self.assertEqual(s.query()["status"], "stale")

    def test_change_during_read(self):
        s = self.create("line1\nline2\n")
        res = s.query(visit=lambda _: self.path.write_bytes(b"changed"))
        self.assertEqual(res["status"], "stale")
        self.assertEqual(res["rows"], [])

    def test_descriptor_identity_checked_before_first_visit(self):
        s = self.create("source\n")
        other = self.home / "other"
        other.write_bytes(b"secret\n")
        visited = []
        with patch.object(evidence.os, "fstat", return_value=other.stat()):
            result = s.query(visit=visited.append)
        self.assertEqual(result["status"], "stale")
        self.assertEqual(visited, [])
        self.assertNotIn("secret", json.dumps(result))

    def test_forbidden_sources_and_bad_arguments(self):
        for arg in (self.home, self.home / "missing"):
            with self.assertRaises(ValueError):
                Source(arg)
        with self.assertRaises(ValueError):
            self.create(b"a\0b")
        if hasattr(os, "mkfifo"):
            path = self.home / "pipe"
            os.mkfifo(path)
            with self.assertRaises(ValueError):
                Source(path)
        s = self.create("")
        self.assertEqual(s.query()["status"], "no_match")
        for args in (
            {"terms": "w " * 17},
            {"terms": "a" * 513},
            {"tail": 0},
            {"start": 3.3},
            {"start": "NaN"},
            {"end": "-1"},
            {"start": "300", "end": "100"},
            {"limit": 0},
            {"limit": True},
            {"limit": 65},
        ):
            with self.assertRaises(ValueError):
                s.query(**args)
