"""Keep wave_read's posedge contract visible, including in repaired requests."""

from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from fsdb_reader import ReadFailure
from navigate import Reader
import protocol
from wave_recovery import ReadHint
import wave_tools


def _net(initial, *changes):
    return dict(width=1, initial=initial, changes=changes, truncated=False)


def _read(scope, selected, start, end, changes):
    # Only tick 4 (falling) sees an accepted transfer.
    waves = dict(clk=_net("0", (2, "1"), (4, "0"), (6, "1")), q=_net("0", (4, "1")),
                 ready=_net("0", (3, "1"), (5, "0")), valid=_net("1"), d=_net("1"))
    return int(start), int(end), "1ps", {n: waves[n] for n in selected}


class ClockContract(unittest.TestCase):
    def setUp(self):
        self.wave = Mock(max_signals=8, max_ticks=12, total_seconds=60)
        self.wave.info.return_value = dict(time_unit="1ps", first_tick="0", last_tick="20")
        self.wave.read.side_effect = _read
        self.base = dict(module="lane", signal="q", scope="tb.dut", start="0", end="10")
        self.args = dict(self.base, clock="clk", accept=["valid", "ready"])
        self.plan = dict(
            status="found", freshness=dict(status="verified"), coverage=dict(partial=False),
            file="lane.sv", signals=["q", "clk", "valid", "ready", "d"], evidence=[],
            sampling=dict(clock="clk", edge="negedge", accept=["valid", "ready"]),
            roles=dict(clk=["clock"]), stops=[],
        )

    def read(self, args):
        protocol.validate("wave_read", args, observed=True)
        return wave_tools.invoke(self.wave, "wave_read", args, lambda _: self.plan)

    def retry(self, args):
        original = deepcopy(args)
        with self.assertRaises(ReadHint) as ctx:
            self.read(args)
        self.assertEqual(args, original)
        packet = protocol._tool_error(ctx.exception, dict(name="wave_read", arguments=args), False)
        text, block = packet["content"]
        retry = json.loads(block["text"])["retry"]
        self.assertEqual(retry["name"], "wave_read")
        self.assertEqual(retry["arguments"]["clock"], args["clock"])
        self.assertEqual(retry["arguments"]["accept"], args["accept"])
        self.assertEqual(retry["arguments"]["edge"], args.get("edge", "posedge"))
        return text["text"], retry["arguments"]

    def test_real_source_plan_default_and_explicit_override(self):
        # Exercise real indexing, plan selection and public request validation.
        # Only FSDB I/O is replaced.
        with TemporaryDirectory() as folder:
            root = Path(folder)
            db = root / "lane.db"
            (root / "lane.sv").write_text(
                "module lane(input logic clk, valid, ready, d, output logic q);\n"
                "always_ff @(negedge clk)\n  if (valid && ready) q <= d;\nendmodule\n",
                encoding="utf8",
            )
            lens = Path(__file__).resolve().parents[1] / "lens.py"
            subprocess.check_output([sys.executable, "-IB", str(lens), "index", "--root", str(root),
                                     "--db", str(db), "--mode", "full"])
            reader = Reader(db)
            try:
                reader.waveform = self.wave
                plan = protocol.invoke(reader, "wave_plan", self.base)
                suggested = plan["next_call"]["arguments"]
                self.assertEqual(suggested["edge"], "negedge")
                self.wave.read.assert_not_called()
                original = deepcopy(self.args)
                default = protocol.invoke(reader, "wave_read", self.args)
                self.assertEqual(self.args, original)
                self.assertEqual(default["edge"], "posedge")
                self.assertEqual(default["acceptance"]["accepted"], 0)
                warning = default["edge_warning"]
                self.assertIn("edge=negedge", warning["message"])
                self.assertEqual(warning["correction"], dict(edge="negedge"))
                self.assertEqual(self.wave.read.call_count, 1)
                corrected = dict(self.args, **warning["correction"])
                fixed = protocol.invoke(reader, "wave_read", corrected)
                self.assertEqual(fixed["acceptance"]["first_accepted_tick"], "4")
                self.assertEqual(fixed["edge"], "negedge")
                self.assertNotIn("edge_warning", fixed)
                explicit = protocol.invoke(reader, "wave_read", dict(self.args, edge="posedge"))
                self.assertEqual(explicit["timeline"], default["timeline"])
                self.assertNotIn("edge_warning", explicit)
                self.assertLessEqual(len(protocol.encode(default).encode()), protocol.MAX_BYTES)
            finally:
                reader.db.close()

    def test_no_guess_when_partial_ambiguous_or_different_clock(self):
        original = deepcopy(self.plan)
        for change in (dict(coverage=dict(partial=True)), dict(stops=["ambiguous_clock"]),
                       dict(sampling={}), dict(sampling=dict(clock="other", edge="negedge"))):
            with self.subTest(change=change):
                self.plan = dict(original, **change)
                result = self.read(self.args)
                self.assertEqual(result["edge"], "posedge")
                self.assertNotIn("correction", result["edge_warning"])
                self.assertNotIn("negedge", result["edge_warning"]["message"])
                message, _ = self.retry(dict(self.args, end="23"))
                self.assertIn("set edge explicitly", message)
                self.assertNotIn("negedge", message)

    def test_no_warning_for_matching_default_or_unclocked_changes(self):
        self.assertNotIn("edge_warning", self.read(self.base))
        self.plan["sampling"]["edge"] = "posedge"
        self.assertNotIn("edge_warning", self.read(self.args))
        fall = self.read(dict(self.args, edge="negedge"))
        self.assertEqual(fall["edge"], "negedge")
        self.assertNotIn("edge_warning", fall)

    def test_repair_of_missing_clock_keeps_the_planned_edge(self):
        with self.assertRaises(ReadHint) as ctx:
            self.read(dict(self.base, accept=["valid", "ready"]))
        retry = ctx.exception.retry
        self.assertEqual((retry["clock"], retry["edge"]), ("clk", "negedge"))
        self.assertNotIn("Edge omitted", str(ctx.exception))
        self.wave.read.assert_not_called()
        self.assertEqual(self.read(retry)["acceptance"]["first_accepted_tick"], "4")

    def test_selection_window_and_missing_net_repairs_keep_contract(self):
        for edge in (None, "posedge", "negedge"):
            for fault in ("selection", "window", "missing"):
                with self.subTest(edge=edge, fault=fault):
                    args = dict(self.args, select=list(self.plan["signals"]))
                    if edge:
                        args["edge"] = edge
                    if fault == "selection":
                        args["select"].remove("ready")
                    elif fault == "window":
                        args["end"] = "24"
                    else:
                        self.wave.read.side_effect = ReadFailure("missing", 4)
                    message, retry = self.retry(args)
                    if edge is None:
                        self.assertIn("default is posedge", message)
                        self.assertIn("edge=negedge", message)
                    else:
                        self.assertNotIn("Edge omitted", message)
                    self.wave.read.side_effect = _read
                    out = self.read(retry)
                    self.assertEqual(out["acceptance"]["accepted"], int(edge == "negedge"))

    def test_repeated_repairs_do_not_switch_an_explicit_edge(self):
        args = dict(self.args, edge="negedge", select=["q", "d"], end="25")
        _, selected = self.retry(args)
        _, clipped = self.retry(selected)
        self.assertEqual(clipped["end"], "12")
        self.wave.read.side_effect = ReadFailure("missing", clipped["select"].index("d"))
        _, final = self.retry(clipped)
        self.wave.read.side_effect = _read
        self.assertEqual(self.read(final)["acceptance"]["first_accepted_tick"], "4")
