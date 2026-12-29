"""Integration counterexamples for bounded selection, capture identity and edge semantics."""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from evidence import Source
from fsdb_reader import Fsdb, ReadFailure, _parse_owners
import protocol
import wave_auto
import wave_tools


ARGS = dict(module="unit", signal="state", auto=True)
PLAN = dict(
    module="unit", signal="state", status="found", file="unit.sv",
    freshness={"status": "verified"}, coverage={"partial": False},
    signals=["state", "clk", "en", "payload"],
    sampling=dict(clock="clk", edge="negedge", via="driver", accept=["en"]),
    roles={"state": ["target"], "clk": ["clock"], "en": ["gate"], "payload": ["data"]},
    evidence=[dict(kind="driver", name="state", target="always_ff", edge="negedge clk",
                   line=3, lhs="state", rhs="payload", source="if (en) state <= payload;", guards=["en"])],
)


class Capture:
    max_signals = 8
    max_ticks = 250
    total_seconds = 10

    def __init__(self):
        self.lookups = []
        self.calls = []
        self.paths = (["tb.dut"], False, "module_and_leaf")
        self.fail = None

    def info(self):
        return dict(time_unit="1ns", first_tick="0", last_tick="200")

    def owners(self, module, signal, prefix=None):
        self.lookups.append((module, signal, prefix))
        return self.paths

    def read(self, scope, names, start, end, changes):
        self.calls.append((scope, names, start, end, changes))
        if self.fail and "clk" in names:
            raise ReadFailure(self.fail)
        left, right = int(start), int(end)
        values = {}
        for n in names:
            if n == "clk":
                initial = str((left // 5) % 2)
                items = [(x, str((x // 5) % 2)) for x in range(left + 1, right + 1) if x % 5 == 0]
            else:
                initial = str(int(n != "state" or left >= 80))
                items = [(80, "1")] if n == "state" and left < 80 <= right else []
            values[n] = dict(initial=initial, changes=items[:changes], width=1, truncated=len(items) > changes)
        return left, right, "1ns", values


class AutoFlow(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / "observations.log"
        self.wave = Capture()

    def ask(self, args, capture=None, source=lambda params: PLAN):
        protocol.validate("wave_read", args, observed=True)
        return wave_tools.invoke(self.wave, "wave_read", args, source, capture)

    def log(self, text):
        self.file.write_text(text, encoding="utf-8")
        return Source(self.file)

    def test_full_path_without_explicit_time_uses_bound_log_and_real_edges(self):
        data = self.ask(dict(ARGS, symptom="第2路长度32时出错"),
                        self.log('Fatal: "fake.sv", 53: tb.dbg[0]: at time 80000 ps\n'))
        win = data["auto"]["window"]
        self.assertEqual((win["basis"], win["at"], win["period_ticks"]), ("bound_log", "80", "10"))
        self.assertEqual((win["start"], win["end"]), ("49", "90"))
        self.assertEqual(self.wave.lookups, [("unit", "state", None)])
        self.assertEqual(len(self.wave.calls), 2)
        self.assertEqual(self.wave.calls[0][1], ["clk"])
        self.assertEqual(data["scope"], "tb.dut")
        self.assertEqual(data["auto"]["scope_basis"], "module_and_leaf")
        self.assertFalse(data["source"]["scope_verified"])
        self.assertEqual(data["source"]["writer_excerpts"][0]["line"], 3)
        self.assertEqual(data["source"]["sampling_hint"]["edge"], "negedge")
        self.assertEqual(data["auto"]["accept_hint"], ["en"])
        row = next(r for r in data["timeline"] if r["tick"] == "80")
        self.assertEqual((row["before"]["state"], row["at"]["state"]), ("0", "1"))
        self.assertNotIn("accepted", row)

    def test_multiple_times_remain_unknown_even_with_different_log_vocabulary(self):
        for line in ("FAIL at 20 ns", "timed out at 20ns", "20ns断言触发"):
            data = self.ask(ARGS, self.log("UVM_ERROR @ 10 ns\n" + line))
            self.assertEqual(data["status"], "ambiguous", line)
            self.assertFalse(data["observed"])
        self.assertFalse(self.wave.calls)

    def test_scope_fails_closed_on_multiple_or_partial_results(self):
        for paths, cut in ((["tb.a", "tb.b"], False), (["tb.a"], True), ([], False)):
            self.wave.paths = paths, cut, "module_and_leaf"
            data = self.ask(dict(ARGS, prefix="tb", at="80ns"))
            self.assertEqual(data["scopes"], paths)
            self.assertFalse(data["observed"])
        self.assertFalse(self.wave.calls)
        self.assertEqual(self.wave.lookups[-1][-1], "tb")

    def test_explicit_clock_does_not_silence_edge_mismatch(self):
        data = self.ask(dict(ARGS, at="80ns", clock="clk", accept=["en"]))
        self.assertEqual(data["edge_warning"]["correction"]["edge"], "negedge")

    def test_optional_clock_probe_cannot_bypass_raw_recovery(self):
        self.wave.fail = "dependency_limit"
        data = self.ask(dict(ARGS, at="80ns"))
        self.assertEqual(data["auto"]["selection"], "raw_target_only")
        self.assertNotIn("accept_hint", data["auto"])
        self.assertEqual(set(data["widths"]), {"state"})
        self.assertTrue(all("before" not in r for r in data["timeline"]))
        for pin in ({"clock": "clk"}, {"accept": ["en"]}, {"select": ["state", "clk"]}):
            with self.assertRaisesRegex(ValueError, "dependency"):
                self.ask(dict(ARGS, at="80ns", **pin))

    def test_timeout_or_stale_is_not_a_retry(self):
        for error in ("timeout", "stale", "total_timeout", "window"):
            self.wave.calls.clear()
            self.wave.fail = error
            with self.assertRaisesRegex(ReadFailure, error):
                self.ask(dict(ARGS, at="80"))
            self.assertEqual(len(self.wave.calls), 1)

    def test_malformed_requests_never_touch_the_capture(self):
        for args in (dict(ARGS, auto=False), dict(ARGS, clock="clk", at="one"),
                     dict(ARGS, period="3", start="0", end="4"),
                     dict(ARGS, prefix="tb", scope="tb.dut"), dict(ARGS, start="2"),
                     dict(ARGS, symptom="s" * 4097), dict(ARGS, auto=1)):
            with self.assertRaises(ValueError):
                self.ask(args)
        self.assertFalse(self.wave.lookups + self.wave.calls)

    def test_missing_time_and_explicit_but_unitless_logs(self):
        self.assertEqual(self.ask(ARGS)["status"], "needs_time")
        bound = self.log("UVM_ERROR @ 80ns\n")
        self.assertEqual(self.ask(dict(ARGS, symptom="UVM_ERROR @ 120"), bound)["status"], "needs_time")
        self.assertFalse(self.wave.calls)
        self.assertTrue(self.ask(dict(ARGS, at="80"))["observed"])

    def test_symptom_hint_carries_a_short_user_observation_but_no_long_log(self):
        exposure = dict(signals=[dict(ARGS, kind="driver", tier="full")])
        for text in ("在80ns报错", "x" * 1000):
            lead = wave_tools.guidance("debug_start", {"symptom": text}, exposure)
            call = lead["auto_call"]
            self.assertEqual(call["name"], "wave_read")
            self.assertEqual("symptom" in call["arguments"], len(text) <= 160)
            if "symptom" in call["arguments"]:
                self.assertTrue(self.ask(call["arguments"])["observed"])

    def test_manual_selection_and_time_avoid_all_extra_probes(self):
        args = dict(ARGS, scope="tb.dut", select=["state"], start="45", end="80")
        data = self.ask(args)
        self.assertEqual(data["auto"]["window"]["basis"], "range")
        self.assertEqual(self.wave.calls, [("tb.dut", ["state"], "45", "80", 32)])
        self.assertFalse(self.wave.lookups)

    def test_limit_one_does_not_read_an_extra_clock(self):
        self.wave.max_signals = 1
        data = self.ask(dict(ARGS, at="80"))
        self.assertEqual(len(self.wave.calls), 1)
        self.assertEqual(set(data["widths"]), {"state"})

    def test_log_tail_bound_and_refresh_during_read(self):
        bound = self.log("FAIL at 40ns\n" + "x" * 68000 + "\nUVM_ERROR @ 80ns")
        data = self.ask(ARGS, bound)
        self.assertIn("64 KiB", str(data["auto"]["window"]))
        with patch.object(bound, "fresh", return_value=False), self.assertRaisesRegex(ValueError, "changed"):
            self.ask(ARGS, bound)
        self.file.write_text("FAIL at 120ns", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.ask(ARGS, bound)
        self.assertTrue(self.ask(dict(ARGS, at="80ns"), bound)["observed"])

    def test_pre_and_post_rtl_verification(self):
        stale = dict(PLAN, freshness={"status": "stale"})
        self.assertIs(self.ask(ARGS, source=lambda p: stale), stale)
        self.assertFalse(self.wave.calls + self.wave.lookups)
        pair = iter([PLAN, stale])
        with self.assertRaisesRegex(ValueError, "plan changed"):
            self.ask(dict(ARGS, at="80"), source=lambda p: next(pair))


class ClosedMetadata(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / "case.fsdb"
        self.file.write_bytes(b"fixture")
        self.wave = Fsdb(self.file, sys.executable)

    def test_bounded_cache_copy_and_stale_detection(self):
        report = "RTLENS_FSDB_OWNERS_1\nS\ttb.dut\nDONE\t0"
        with patch("fsdb_reader._run", return_value=report) as run:
            first = self.wave.owners("unit", "state")
            first[0].clear()
            self.assertEqual(self.wave.owners("unit", "state"), (["tb.dut"], False, "module_and_leaf"))
            self.assertEqual(run.call_count, 1)
            for i in range(45):
                self.wave.owners("unit", "state" + str(i))
            self.assertEqual(len(self.wave._declarations), 32)
            self.file.write_bytes(b"changed file")
            with self.assertRaisesRegex(ReadFailure, "stale"):
                self.wave.owners("unit", "state44")

    def test_pre_owners_helper_detected_once(self):
        values = [ReadFailure("unsupported"), "RTLENS_FSDB_SCOPES_1\nS\ttb.dut\nDONE\t0",
                  "RTLENS_FSDB_SCOPES_1\nDONE\t0"]
        with patch("fsdb_reader._run", side_effect=values) as run:
            self.assertEqual(self.wave.owners("unit", "state"), (["tb.dut"], False, "legacy_leaf"))
            self.assertFalse(self.wave.owners("unit", "another")[0])
            self.assertEqual(run.call_count, 3)

    def test_untyped_and_invalid_owners_are_not_verified(self):
        report = "RTLENS_FSDB_SCOPES_1\nS\ttb.dut\nDONE\t0"
        self.assertEqual(_parse_owners(report, "tb")[2], "untyped_dump")
        with self.assertRaises(ReadFailure):
            _parse_owners(report, "tb1")
        with patch("fsdb_reader._run", side_effect=ReadFailure("timeout")):
            with self.assertRaisesRegex(ReadFailure, "timeout"):
                self.wave.owners("unit", "state")
