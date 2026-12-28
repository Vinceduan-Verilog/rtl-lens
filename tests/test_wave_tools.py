"""Opt-in protocol, source gating and bounded sampling. No SDK required."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import protocol
from fsdb_reader import ReadFailure
from navigate import Reader
from wave_view import render

HOME = Path(__file__).resolve().parents[1]
RTL = """module demo(input clk, input rst_n, input enable, input [7:0] data, output logic [7:0] q);
always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) q <= 0;
    else if (enable) q <= data;
endmodule

module stream(input clk, input grant, input retire, output reg slot_busy);
always @(posedge clk)
    if (retire) slot_busy <= 1'b0;
    else if (grant) slot_busy <= 1'b1;
endmodule

module other(input clk, input stall, output reg valid);
always @(posedge clk)
    if (!stall) valid <= 1'b1;
endmodule
"""
ROOT = dict(module="demo", signal="q")
TARGET = dict(ROOT, scope="tb.dut", start="0", end="0.03ns")


def fake(helper, argv, mib, seconds):
    if argv[1] == "info":
        return "RTLENS_FSDB_INFO_1\t1ps\t0\t100"
    if argv[1] == "scopes":
        return "RTLENS_FSDB_SCOPES_1\nS\ttb.dut\nDONE\t0"
    out = ["RTLENS_FSDB_1\t1ps"]
    for i, path in enumerate(argv[4:]):
        if path == "tb.dut.clk":
            out.extend([f"S\t{i}\t1\t0", f"V\t{i}\t15\t1", f"V\t{i}\t20\t0"])
        else:
            out.extend([f"S\t{i}\t8\t00000000", f"V\t{i}\t15\t11001100"])
        out.append(f"E\t{i}\t0")
    return "\n".join([*out, "DONE"])


class WaveMCP(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        work = tempfile.TemporaryDirectory()
        cls.addClassCleanup(work.cleanup)
        cls.root = Path(work.name)
        cls.file = cls.root / "trace.fsdb"
        cls.file.write_bytes(b"\0binary placeholder")
        (cls.root / "demo.sv").write_text(RTL, encoding="utf8")
        cls.db = cls.root / "demo.db"
        subprocess.check_output(
            [
                sys.executable,
                "-IB",
                str(HOME / "lens.py"),
                "index",
                "--root",
                str(cls.root),
                "--db",
                str(cls.db),
                "--mode",
                "full",
            ]
        )

    def setUp(self):
        self.reader = Reader(self.db)
        self.addCleanup(self.reader.db.close)
        self.args = SimpleNamespace(fsdb=self.file, fsdb_reader=sys.executable)
        launch = patch("fsdb_reader._run", side_effect=fake)
        self.run_helper = launch.start()
        self.addCleanup(launch.stop)

    def request(self, method, **params):
        return protocol._reply(dict(jsonrpc="2.0", id=1, method=method, params=params), self.reader)

    def ask(self, name, args=None):
        result = self.request("tools/call", name=name, arguments=args or {})["result"]
        self.assertFalse(result.get("isError"), result)
        self.assertLessEqual(len(result["content"][0]["text"].encode()), protocol.MAX_BYTES)
        return result["structuredContent"]

    def test_discovery_and_simultaneous_log(self):
        def names():
            return {i["name"] for i in self.request("tools/list")["result"]["tools"]}

        self.assertFalse(set(protocol.WAVE) & names())
        self.assertEqual(self.request("tools/call", name="wave_info")["error"]["code"], -32602)
        self.args.capture = self.root / "events.log"
        self.args.capture.write_text("t=12 error=1\n", encoding="ascii")
        protocol.attach_options(self.reader, self.args)
        self.assertEqual(
            names(), set(protocol.TOOLS) | set(protocol.WAVE) | set(protocol.OBSERVATION)
        )
        self.assertIn(
            "wave_plan",
            self.request("initialize", protocolVersion="2025-11-25")["result"]["instructions"],
        )
        self.assertTrue(self.ask("trace_events")["rows"])
        self.assertIn("waveform", self.ask("overview"))
        self.assertEqual(self.ask("signal", ROOT)["waveform"]["next_call"]["arguments"], ROOT)
        self.run_helper.assert_not_called()
        self.assertEqual(self.ask("wave_info")["time_unit"], "1ps")
        self.assertEqual(self.ask("wave_scopes", dict(signal="q"))["scopes"], ["tb.dut"])
        self.assertEqual(self.run_helper.call_count, 2)
        with self.assertRaisesRegex(ValueError, "--fsdb"):
            protocol.attach(self.reader, self.file)

    def test_lean_with_log_plans_before_requesting_an_fsdb_window(self):
        self.args.tool_profile = "lean"
        self.args.capture = self.root / "lean.log"
        self.args.capture.write_text("ns=10 RESULT error=1\n", encoding="ascii")
        protocol.attach_options(self.reader, self.args)
        tools = {t["name"] for t in self.request("tools/list")["result"]["tools"]}
        self.assertEqual(tools & set(protocol.WAVE), set(protocol.WAVE))
        self.assertEqual(tools & set(protocol.OBSERVATION), {"trace_events"})
        self.assertTrue(self.ask("trace_events")["rows"])
        lead = self.ask("signal", ROOT)["waveform"]["next_call"]
        self.assertEqual(lead["name"], "wave_plan")
        plan = self.ask(lead["name"], dict(TARGET, **lead["arguments"]))
        self.run_helper.assert_not_called()
        read = plan["next_call"]
        sample = self.ask(read["name"], dict(read["arguments"], select=["clk", "q"], clock="clk"))
        self.assertEqual(sample["timeline"][0]["before"], {"clk": "0", "q": "0x00"})
        self.assertEqual(
            [call.args[1][1:] for call in self.run_helper.call_args_list],
            [["info"], ["0", "30", "32", "tb.dut.clk", "tb.dut.q"]],
        )

    def test_symptom_to_slot_plan_without_signal_or_capture_values(self):
        protocol.attach_options(self.reader, self.args)
        for symptom in (
            "背压时槽位提前复用，数据重复",
            "a slot is released too early during a stall",
        ):
            lead = self.ask("debug_start", dict(symptom=symptom))
            call = lead["waveform"]["next_call"]
            self.assertEqual(call["name"], "wave_plan")
            self.assertEqual(call["arguments"], dict(module="stream", signal="slot_busy"))
            plan = self.ask(call["name"], call["arguments"])
            self.assertEqual(set(plan["signals"]), {"slot_busy", "clk", "retire", "grant"})
        self.run_helper.assert_not_called()

    def test_plan_first_without_known_scope_then_sample(self):
        protocol.attach_options(self.reader, self.args)
        p = self.ask("wave_plan", ROOT)
        self.assertEqual(p["next_call"], dict(name="wave_scopes", arguments=dict(signal="q")))
        plan = self.ask("wave_plan", TARGET)
        self.assertFalse(plan["observed"])
        self.assertEqual(plan["signals"], ["q", "clk", "rst_n", "enable", "data"])
        self.run_helper.assert_not_called()
        call = plan["next_call"]
        result = self.ask(call["name"], dict(call["arguments"], select=["clk", "q"], clock="clk"))
        argv = self.run_helper.call_args.args[1]
        self.assertEqual(argv[1:], ["0", "30", "32", "tb.dut.clk", "tb.dut.q"])
        self.assertEqual(result["source"]["lines"], [3, 4])
        self.assertEqual(
            result["timeline"],
            [dict(tick="15", before=dict(clk="0", q="0x00"), at=dict(clk="1", q="0xcc"))],
        )
        self.ask("wave_read", dict(TARGET, select=["data[0]"]))
        self.assertEqual(self.run_helper.call_args.args[1][-1], "tb.dut.data[0]")

    def test_no_reader_on_bad_inputs_or_unknown_source(self):
        self.args.fsdb_max_signals = 2
        protocol.attach_options(self.reader, self.args)
        for field, value in [
            ("scope", "*"),
            ("scope", None),
            ("start", 0),
            ("end", "-1"),
            ("signal", "tb.q"),
            ("select", ["clk"] * 2),
            ("select", ["arbitrary[2]"]),
            ("select", ["q", "data", "clk"]),
            ("select", []),
            ("select", [{}]),
            ("select", ["*"]),
            ("select", ["data[*]"]),
            ("changes", 0),
            ("limit", True),
            ("clock", "missing"),
            ("edge", "posedge"),
            ("path", "override.fsdb"),
            ("reader", "change"),
        ]:
            with self.subTest(key=field, value=value), self.assertRaises(ValueError):
                protocol.invoke(self.reader, "wave_read", dict(TARGET, **{field: value}))
        for opts, status in [
            (dict(module="absent"), "missing"),
            (dict(signal="clk"), "no_local_driver"),
            (dict(line=500), "line_not_found"),
        ]:
            result = self.ask("wave_read", dict(TARGET, **opts))
            self.assertEqual(result["status"], status)
            self.assertFalse(result["observed"])
        with patch("wave_plan.freshness.changed", return_value=True):
            self.assertEqual(self.ask("wave_read", TARGET)["status"], "stale")
        self.run_helper.assert_not_called()

    def test_no_mixed_revisions_or_open_database_during_sdk_access(self):
        protocol.attach_options(self.reader, self.args)

        def change(*args):
            self.assertFalse(self.reader.db.in_transaction)
            return fake(*args)

        self.run_helper.side_effect = change
        import wave_plan

        original = wave_plan.plan

        def again(*args, **kwargs):
            out = original(*args, **kwargs)
            if self.run_helper.called:
                out["status"] = "stale"
            return out

        with patch("wave_plan.plan", side_effect=again), self.assertRaisesRegex(
            ValueError, "changed"
        ):
            protocol.invoke(self.reader, "wave_read", TARGET)

    def test_never_expand_on_missing(self):
        protocol.attach_options(self.reader, self.args)
        self.run_helper.side_effect = ["RTLENS_FSDB_INFO_1\t1ps\t0\t100", ReadFailure("missing", 1)]
        with self.assertRaisesRegex(ValueError, "clk"):
            protocol.invoke(self.reader, "wave_read", TARGET)
        self.assertEqual(self.run_helper.call_count, 2)

    def test_cli_plan_does_not_execute_reader(self):
        output = subprocess.check_output(
            [
                sys.executable,
                "-IB",
                str(HOME / "lens.py"),
                "query",
                "--db",
                str(self.db),
                "--fsdb",
                str(self.file),
                "--fsdb-reader",
                sys.executable,
                "--json",
                "wave_plan",
                "module=demo",
                "signal=q",
            ]
        )
        self.assertEqual(json.loads(output)["signals"][0], "q")


def net(initial, *changes, cut=False):
    return dict(width=len(initial or "0"), initial=initial, changes=changes, truncated=cut)


class WaveSamples(unittest.TestCase):
    def test_multi_change_at_a_single_tick_and_xz(self):
        waves = dict(
            clk=net("0", (2, "1"), (3, "0"), (4, "1")), q=net("x", (2, "1"), (2, "z"), (3, "1"))
        )
        raw = render("top", 0, 4, "10ps", waves)
        self.assertEqual(raw["timeline"][0]["changes"]["q"], ["1", "z"])
        rows = render("top", 0, 4, "10ps", waves, "clk")["timeline"]
        self.assertEqual(rows[0]["before"]["q"], "x")
        self.assertEqual(rows[0]["at"]["q"], "z")
        self.assertEqual(rows[0]["same_tick"]["q"], ["1", "z"])
        self.assertEqual(rows[1]["before"]["q"], "1")
        fall = render("top", 0, 4, "10ps", waves, "clk", "negedge")
        self.assertEqual([v["tick"] for v in fall["timeline"]], ["3"])

    def test_ambiguous_edges_and_missing_initial(self):
        waves = dict(clk=net(None, (2, "1"), (3, "x"), (4, "0"), (4, "1")))
        result = render("top", 0, 5, "1ps", waves, "clk")
        self.assertEqual(result["status"], "partial")
        self.assertIn("unknown_initial", result["stops"])
        self.assertEqual(result["timeline"][-1]["ambiguous_clock"], ["x", "0", "1"])
        with self.assertRaises(ValueError):
            render("top", 0, 5, "1ps", dict(clk=net("01")), "clk")

    def test_drop_incomplete_tick_across_all_nets(self):
        waves = dict(q=net("0", (8, "1"), cut=True), clk=net("0", (8, "1"), (9, "0")))
        for clock in (None, "clk"):
            result = render("top", 0, 10, "1ns", waves, clock)
            self.assertEqual(result["through_tick"], "7")
            self.assertEqual(result["timeline"], [])
            self.assertIn("change_limit", result["stops"])

    def test_four_state_wide_vectors_and_output_bound(self):
        waves = {f"q{i}": net("x" * 4096) for i in range(16)}
        out = render("top", 0, 600, "1ps", waves)
        self.assertFalse(out["observed"])
        self.assertEqual(out["stops"], ["initial_limit"])
        waves = {
            f"q{i}": net("1" * 64, *[(t, "x" * 1024) for t in range(1, 257)]) for i in range(8)
        }
        out = render("top", 0, 600, "1ps", waves)
        self.assertIn("byte_limit", out["stops"])
        self.assertEqual(out["through_tick"], out["timeline"][-1]["tick"])
        self.assertLessEqual(len(protocol.encode(out)), 11800)
        self.assertEqual(out["initial"]["q0"], "0xffffffffffffffff")
