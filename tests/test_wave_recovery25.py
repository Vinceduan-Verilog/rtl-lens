"""A retry must preserve sampling and stay within the original limits."""

import json
import unittest
from unittest.mock import Mock

import protocol
import wave_tools
from fsdb_reader import ReadFailure
from wave_recovery import ReadHint, planned_call, read_window


def net(bits, *changes):
    return dict(width=len(bits), initial=bits, changes=changes, truncated=False)


def reply(**signals):
    return 0, 12, "1ps", signals


class Recovery(unittest.TestCase):
    def setUp(self):
        self.wave = Mock(max_signals=5, max_ticks=20, total_seconds=60)
        self.wave.info.return_value = dict(time_unit="1ps", first_tick="0", last_tick="200")
        self.plan = dict(
            signals=["slots", "clk", "ix", "valid", "ready"],
            indexed=[dict(base="slots", index="ix")],
            sampling=dict(clock="clk", edge="negedge", accept=["valid", "ready"]),
            roles={"clk": ["clock"], "ix": ["write_index"]},
            module="queue", file="rtl.sv", signal="slots", coverage={"partial": False},
            freshness={"status": "verified"}, status="found", evidence=[],
        )
        self.args = dict(scope="top.q", module="queue", signal="slots", start="0", end="12")

    def call(self, **kw):
        params = dict(self.args, **kw)
        protocol.validate("wave_read", params, observed=True)
        return wave_tools.invoke(self.wave, "wave_read", params, lambda _: self.plan)

    def test_structured_hint(self):
        args = dict(self.args, clock="clk", select=["arbitrary", "slots[3]", "ix"])
        with self.assertRaises(ReadHint) as ctx:
            self.call(**args)
        result = protocol._tool_error(ctx.exception, dict(name="wave_read", arguments=args), False)
        retry = json.loads(result["content"][1]["text"])["retry"]
        self.assertEqual(retry["name"], "wave_read")
        self.assertEqual(retry["arguments"]["select"], ["slots[3]", "clk", "ix"])
        self.assertNotIn("accept", retry["arguments"])
        self.assertEqual(retry["arguments"]["edge"], "posedge")
        self.wave.info.assert_not_called()

    def test_retry_preserves_explicit_index_and_clock(self):
        self.plan["signals"].append("bclk")
        with self.assertRaises(ReadHint) as ctx:
            self.call(clock="bclk", accept=["valid[0]", "ready"], select=["slots", "bclk"])
        retry = ctx.exception.retry
        self.assertEqual(retry["clock"], "bclk")
        self.assertEqual(retry["edge"], "posedge")
        self.assertEqual(retry["accept"], ["valid[0]", "ready"])
        self.assertIn("valid[0]", retry["select"])
        self.wave.max_signals = 2
        with self.assertRaises(ValueError) as ctx:
            self.call(clock="clk", accept=["valid", "ready"])
        self.assertNotIsInstance(ctx.exception, ReadHint)
        self.wave.read.assert_not_called()

    def test_array_sample_prioritizes_selector(self):
        self.wave.elements.return_value = (["slots[0]", "slots[1]", "slots[2]"], True)
        self.wave.read.side_effect = [
            ReadFailure("missing", 0),
            reply(ix=net("xxxx", (1, "1001"))),
            reply(**{"slots[9]": net("1"), "ix": net("1001"), "valid": net("1"),
                     "ready": net("0", (2, "1")), "clk": net("1", (2, "0"), (3, "1"), (4, "0"))}),
        ]
        out = self.call(**planned_call(self.wave, self.plan, self.args))
        self.assertEqual(out["recovery"][0]["selector_matches"], ["slots[9]"])
        self.assertEqual(out["acceptance"]["first_accepted_tick"], "4")
        self.assertEqual(out["timeline"][0]["asserted_at"], ["ready"])
        self.assertTrue(out["recovery"][0]["more"])
        self.assertEqual(self.wave.read.call_args.args[1], ["slots[9]", "clk", "valid", "ready", "ix"])
        self.assertTrue(all(len(c.args[1]) <= 5 for c in self.wave.read.call_args_list))

    def test_protect_clock_and_index(self):
        self.wave.max_signals = 3
        self.wave.elements.return_value = (["slots[0]", "slots[1]"], False)
        self.wave.read.side_effect = [ReadFailure("missing", 0), reply()]
        _, notes = read_window(self.wave, self.plan, self.args)
        self.assertEqual(notes[0]["omitted"], ["valid", "ready"])
        self.assertEqual(self.wave.read.call_args.args[1], ["slots[0]", "clk", "ix"])

    def test_explicit_repair_keeps_original_base(self):
        self.wave.elements.return_value = (["slots[0]", "slots[1]"], False)
        self.wave.read.side_effect = [ReadFailure("missing", 0), ReadFailure("missing", 2)]
        with self.assertRaises(ReadHint) as ctx:
            self.call(select=["slots", "ix"])
        self.assertEqual(ctx.exception.retry["select"], ["slots"])

    def test_metadata_only(self):
        self.wave.elements.return_value = (["slots[2]"], False)
        out = wave_tools.invoke(self.wave, "wave_scopes", {"signal":"slots","scope":"top.q"}, None)
        self.assertEqual(out["elements"], ["slots[2]"])
        self.assertFalse(out["observed"])
        with self.assertRaises(ValueError):
            wave_tools.invoke(self.wave, "wave_scopes", dict(scope="top", prefix="t", signal="q"), None)
        self.wave.read.assert_not_called()

    def test_no_substitution(self):
        for args in (dict(select=["slots[7]"]), dict(select=["valid","clk"],accept=["valid"],clock="clk")):
            self.wave.read.side_effect = ReadFailure("missing", 0)
            with self.assertRaises(ValueError):
                self.call(**args)
        self.wave.elements.assert_not_called()
        self.assertEqual(self.wave.read.call_count, 2)

    def test_no_retry_of_critical_failures(self):
        for reason in ("stale", "ambiguous", "timeout", "protocol", "window", "dump_off", "guard"):
            self.wave.read.side_effect = ReadFailure(reason, 0)
            with self.assertRaises(ReadFailure):
                self.call()
        self.wave.elements.assert_not_called()
        self.assertEqual(self.wave.read.call_count, 7)

    def test_budget_and_clock_validation(self):
        for args in [dict(clock=""), dict(clock="x.y"), dict(accept=[]), dict(clock="clk", accept=["clk"])]:
            with self.assertRaises(ValueError):
                self.call(**args)
        self.wave.info.assert_not_called()
        with self.assertRaises(ReadHint) as ctx:
            self.call(start="185ps", end="217")
        self.assertEqual(ctx.exception.retry["end"], "200")
        with self.assertRaises(ReadHint) as ctx:
            self.call(start="1", end="40")
        self.assertEqual(ctx.exception.retry["end"], "21")
        self.wave.read.assert_not_called()
