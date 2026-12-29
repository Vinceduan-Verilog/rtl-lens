"""Pre-load mapping limits refer to logical names in this exact read, not physical IDs."""

from contextlib import nullcontext
from copy import deepcopy
from io import BytesIO
import sys
import unittest
from unittest.mock import MagicMock, Mock, patch

import fsdb_reader as reader
from fsdb_reader import ReadFailure
import protocol
import wave_tools


class NativeDiagnostics(unittest.TestCase):
    """Exercise the Linux helper boundary without starting an SDK or touching a capture."""

    def failure(self, message, status=1, *, output=b"", count=16):
        def launch(cmd, **options):
            options["stdout"].write(output)
            options["stderr"].write(message)
            child = MagicMock()
            child.__enter__.return_value = child
            child.wait.return_value = status
            return child

        argv = ["case.fsdb", "1", "12", "7", *(f"tb.q{i}" for i in range(count))]
        with patch.object(sys, "platform", "linux"), patch.object(
            reader.signal, "SIGXFSZ", 25, create=True
        ), patch.object(
            reader.tempfile, "TemporaryDirectory", return_value=nullcontext("tmp")
        ), patch.object(
            reader.tempfile, "TemporaryFile", side_effect=lambda **kw: BytesIO()
        ), patch.object(
            reader.subprocess, "Popen", side_effect=launch
        ) as spawn, self.assertRaises(ReadFailure) as caught:
            reader._run("/reader", argv, 512, 4)
        spawn.assert_called_once()
        return caught.exception

    def test_decimal_mask_including_bit_15(self):
        for mask in (1, 10, 256, 32769, 65535):
            with self.subTest(mask=mask):
                exc = self.failure(f"mapping_limit\t{mask}\n".encode("ascii"))
                self.assertEqual((exc.kind, exc.index), ("mapping_limit", mask))

    def test_invalid_diagnostics_never_yield_a_usable_mask(self):
        for body in (b"", b"0", b"02", b"-2", b"+2", b"0x02", b"2.0", b"2\t3", b"2\t",
                     b"2 ", b"65536", b"65538", b"9" * 150):
            with self.subTest(body=body):
                exc = self.failure(b"mapping_limit\t" + body + b"\n")
                self.assertNotEqual(exc.kind, "mapping_limit")

    def test_only_one_complete_diagnostic_before_any_output(self):
        valid = b"mapping_limit\t4\n"
        for message in (b"mapping_limit\n", b"mapping_limit 4\n", valid[:-1], b" " + valid,
                        valid.replace(b"\n", b"\r\n"), valid + b"\n", valid + b"memory\n"):
            with self.subTest(message=message):
                self.assertNotEqual(self.failure(message).kind, "mapping_limit")
        self.assertNotEqual(self.failure(valid, output=b"RTLENS_FSDB_1\t1ns\n").kind,
                            "mapping_limit")

    def test_guard_checks_mask_against_actual_request_width(self):
        valid = b"mapping_limit\t5\n"
        self.assertEqual(self.failure(valid, count=3).index, 5)
        for count in (0, 1, 2, 17):
            with self.subTest(count=count):
                self.assertNotEqual(self.failure(valid, count=count).kind, "mapping_limit")

    def test_abnormal_exit_does_not_authorize_a_subset(self):
        for code in (-25, -9, 2, 127):
            with self.subTest(code=code):
                exc = self.failure(b"mapping_limit\t4\n", code)
                self.assertNotEqual(exc.kind, "mapping_limit")


class Capture:
    max_signals = 16
    max_ticks = 100
    total_seconds = 10

    def __init__(self, *failures):
        self.calls = []
        self.failures = iter(failures)
        self.elements = Mock(return_value=(["slots[3]", "slots[8]"], False))

    def info(self):
        return dict(time_unit="1ns", first_tick="0", last_tick="100")

    def read(self, scope, names, start, end, changes):
        # Freeze each attempt. A buggy in-place rewrite must not alter prior evidence.
        self.calls.append((scope, list(names), start, end, changes))
        failure = next(self.failures, None)
        if failure is not None:
            raise failure
        # Any unintended retry would appear to succeed, including a wrong target.
        values = {n: dict(width=1, initial="1", changes=[], truncated=False) for n in names}
        if "clk" in values:
            values["clk"]["changes"] = [(3, "0"), (5, "1"), (7, "0")]
        if "ready" in values:
            values["ready"].update(initial="0", changes=[(3, "1")])
        return int(start), int(end), "1ns", values


PINS = dict(clock="clk", edge="negedge", accept=["valid", "ready"])


class MappingRecovery(unittest.TestCase):
    def setUp(self):
        self.plan = dict(
            module="queue", signal="held", file="queue.sv", status="found",
            freshness={"status": "verified"}, coverage={"partial": False}, evidence=[],
            signals=["held", "clk", "valid", "ready", "data"],
            roles={"held": ["target"], "clk": ["clock"], "valid": ["gate"],
                   "ready": ["gate"], "data": ["data"]},
            sampling=deepcopy(PINS),
        )

    def ask(self, wave, **options):
        if "at" not in options:
            options.update(start="1", end="12")
        args = dict(module="queue", signal=self.plan["signal"], scope="tb.dut",
                    changes=7, **deepcopy(options))
        protocol.validate("wave_read", args, observed=True)
        return wave_tools.invoke(wave, "wave_read", args, lambda _: self.plan)

    def check_omitted(self, out, expected):
        self.assertTrue(out["observed"])
        notes = out["recovery"]
        self.assertCountEqual([n for row in notes for n in row.get("omitted", [])], expected)
        self.assertTrue(any("map" in row.get("reason", "").lower() for row in notes))
        self.assertTrue(set(expected).isdisjoint(out["widths"]))

    def test_nonadjacent_blocked_inputs_do_not_evict_healthy_neighbours(self):
        names = ["held", "clk", "valid", "ready", *(f"d{i}" for i in range(12))]
        self.plan["signals"] = names.copy()
        wave = Capture(ReadFailure("mapping_limit", (1 << 4) | (1 << 15)))
        out = self.ask(wave, **PINS)
        kept = names[:4] + names[5:15]
        self.assertEqual(wave.calls, [("tb.dut", group, "1", "12", 7) for group in (names, kept)])
        self.check_omitted(out, ["d0", "d11"])
        self.assertEqual(list(out["widths"]), kept)
        self.assertEqual((out["clock"], out["edge"]), ("clk", "negedge"))
        self.assertEqual(out["acceptance"]["signals"], ["valid", "ready"])
        self.assertEqual(out["acceptance"]["first_accepted_tick"], "7")

    def test_auto_drops_a_blocked_hint_without_claiming_a_transfer(self):
        wave = Capture(ReadFailure("mapping_limit", 4))
        out = self.ask(wave, auto=True)
        self.assertEqual(wave.calls[0][1], ["held", "clk", "valid", "ready", "data"])
        self.assertEqual(wave.calls[1][1], ["held", "clk", "ready", "data"])
        self.assertEqual(len(wave.calls), 2)
        self.check_omitted(out, ["valid"])
        self.assertNotIn("accept_hint", out["auto"])
        self.assertNotIn("acceptance", out)

    def test_clock_only_probe_and_group_have_independent_positions(self):
        wave = Capture(ReadFailure("mapping_limit", 1), ReadFailure("mapping_limit", 2))
        out = self.ask(wave, auto=True, at="8ns")
        self.assertEqual([call[1] for call in wave.calls], [
            ["clk"], ["held", "clk", "valid", "ready", "data"],
            ["held", "valid", "ready", "data"],
        ])
        self.check_omitted(out, ["clk"])
        self.assertIn("held", out["widths"])
        self.assertNotIn("period_ticks", out["auto"]["window"])
        self.assertNotIn("accept_hint", out["auto"])
        self.assertTrue({"clock", "edge", "clock_period", "acceptance"}.isdisjoint(out))
        self.assertTrue(all("before" not in row for row in out["timeline"]))
        self.assertFalse(any("clk" in group for group in out["auto"].get("alternates", [])))
        for kind, detail in (("mapping_limit", 2), ("load", 1), ("memory", 1), ("timeout", 1)):
            with self.subTest(kind=kind):
                wave = Capture(ReadFailure(kind, detail))
                with self.assertRaises(ReadFailure):
                    self.ask(wave, auto=True, at="8ns")
                self.assertEqual([call[1] for call in wave.calls], [["clk"]])

    def assert_blocked(self, wave, name, **options):
        try:
            out = self.ask(wave, **options)
        except ValueError as exc:
            message = str(exc)
        else:
            self.assertIs(out["observed"], False)
            self.assertNotIn("timeline", out)
            message = str(out)
        self.assertIn(name, message)
        self.assertRegex(message.lower(), r"map|defer")

    def test_blocked_target_clock_or_predicate_cannot_be_bypassed(self):
        for pos, name in enumerate(("held", "clk", "valid", "ready")):
            with self.subTest(name=name):
                # One optional input is also blocked. Removing it cannot repair this read.
                wave = Capture(ReadFailure("mapping_limit", (1 << pos) | 16))
                self.assert_blocked(wave, name, auto=True, **PINS)
                self.assertEqual(len(wave.calls), 1)
                wave.elements.assert_not_called()

    def test_explicit_accept_alone_protects_the_inferred_clock(self):
        wave = Capture(ReadFailure("mapping_limit", 2))
        self.assert_blocked(wave, "clk", auto=True, accept=["valid", "ready"])
        self.assertEqual(len(wave.calls), 1)

    def test_explicit_packed_predicate_cannot_be_replaced_by_a_single_lane(self):
        wave = Capture(ReadFailure("mapping_limit", 4))
        names = ["held", "clk", "valid[3:0]", "ready", "data"]
        self.assert_blocked(wave, "valid[3:0]", select=names, clock="clk",
                            accept=["valid[2]", "ready"])
        self.assertEqual(wave.calls, [("tb.dut", names, "1", "12", 7)])

    def test_explicit_reordered_selection_is_never_silently_reduced(self):
        for auto in (False, True):
            with self.subTest(auto=auto):
                wave = Capture(ReadFailure("mapping_limit", 1))
                self.assert_blocked(wave, "data", select=["data", "held", "clk"], auto=auto)
                self.assertEqual(wave.calls, [("tb.dut", ["data", "held", "clk"], "1", "12", 7)])

    def test_any_suggested_subset_preserves_word_clock_edge_and_packed_predicate(self):
        self.plan.update(signal="slots", signals=["slots", "clk", "valid", "ready", "data"])
        names = ["slots[8]", "data", "clk", "valid[3:0]", "ready"]
        pins = dict(clock="clk", edge="negedge", accept=["valid[2]", "ready"])
        wave = Capture(ReadFailure("mapping_limit", 2))
        with self.assertRaises(ValueError) as caught:
            self.ask(wave, select=names, **pins)
        self.assertIn("data", str(caught.exception))
        self.assertEqual(wave.calls, [("tb.dut", names, "1", "12", 7)])
        wave.elements.assert_not_called()
        retry = getattr(caught.exception, "retry", None)
        if retry is not None:
            protocol.validate("wave_read", retry, observed=True)
            self.assertEqual(retry["select"], ["slots[8]", "clk", "valid[3:0]", "ready"])
            self.assertEqual({key: retry[key] for key in pins}, pins)

    def test_late_target_and_blocked_count_survive_the_client_error_limit(self):
        self.plan["signals"].append("reset")
        names = ["data", "clk", "valid", "ready", "reset", "held"]
        wave = Capture(ReadFailure("mapping_limit", 63))
        with self.assertRaises(ValueError) as caught:
            self.ask(wave, select=names)
        args = dict(module="queue", signal="held", scope="tb.dut", start="1", end="12",
                    changes=7, select=names)
        err = protocol._tool_error(caught.exception, dict(name="wave_read", arguments=args), False)
        message = err["content"][0]["text"][:400]
        self.assertIn("held", message)
        self.assertRegex(message, r"(?i)\b6\b|\+\s*1\b|\b1 (?:more|other|omitted)\b")
        self.assertEqual(wave.calls, [("tb.dut", names, "1", "12", 7)])

    def test_exact_array_word_stays_the_target(self):
        self.plan.update(signal="slots[8]", signals=["slots[8]", "clk", "data"])
        wave = Capture(ReadFailure("mapping_limit", 4))
        out = self.ask(wave, auto=True)
        self.check_omitted(out, ["data"])
        self.assertEqual(list(out["widths"]), ["slots[8]", "clk"])
        self.assertEqual(wave.calls[-1][1], ["slots[8]", "clk"])
        wave.elements.assert_not_called()
        wave = Capture(ReadFailure("mapping_limit", 1))
        self.assert_blocked(wave, "slots[8]", auto=True)
        self.assertEqual(len(wave.calls), 1)
        wave.elements.assert_not_called()

    def test_mask_after_array_discovery_uses_the_new_positions(self):
        self.plan.update(signal="slots", signals=["slots", "clk", "data"])
        first = ["slots", "clk", "data"]
        expanded = ["slots[3]", "slots[8]", "clk", "data"]
        wave = Capture(ReadFailure("missing", 0), ReadFailure("mapping_limit", 8))
        out = self.ask(wave)
        self.check_omitted(out, ["data"])
        self.assertEqual([item[1] for item in wave.calls], [first, expanded, expanded[:3]])
        self.assertEqual(list(out["widths"]), expanded[:3])
        wave = Capture(ReadFailure("missing", 0), ReadFailure("mapping_limit", 2))
        self.assert_blocked(wave, "slots[8]")
        self.assertEqual([item[1] for item in wave.calls], [first, expanded])
        wave.elements.assert_called_once_with("tb.dut", "slots")

    def test_invalid_masks_do_not_authorize_any_retry(self):
        for mask in (None, 0, -1, 32, 32 | 16, 65536, "16", 16.0, True):
            with self.subTest(mask=mask):
                wave = Capture(ReadFailure("mapping_limit", mask))
                with self.assertRaises(ValueError):
                    self.ask(wave, auto=True)
                self.assertEqual(len(wave.calls), 1)
                wave.elements.assert_not_called()

    def test_other_failures_are_terminal_even_with_a_plausible_mask(self):
        for kind in ("load", "stale", "timeout", "total_timeout", "memory", "guard",
                     "output", "reader_exit", "window", "protocol", "dump_off"):
            for prior in ([], [ReadFailure("mapping_limit", 16)]):
                with self.subTest(kind=kind, after_subset=bool(prior)):
                    wave = Capture(*prior, ReadFailure(kind, 4))
                    with self.assertRaises(ReadFailure) as caught:
                        self.ask(wave, auto=True)
                    self.assertEqual(caught.exception.kind, kind)
                    self.assertEqual(len(wave.calls), 1 + len(prior))
                    wave.elements.assert_not_called()
