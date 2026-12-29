"""Synthetic simulator diagnostics and window constraints. No waveform file required."""

import ast
import inspect
import unittest
from unittest.mock import Mock

import wave_window
from fsdb_reader import MAX_TIME, Fsdb, _parse_info
from wave_window import choose, failure_line, no_anchor


META = dict(time_unit="10ps", first_tick="0", last_tick="100000", max_ticks="4000")


class FailureTimes(unittest.TestCase):
    def check_time(self, text, tick):
        out = choose(META, text=text)
        self.assertEqual(out["status"], "ready", (text, out))
        self.assertEqual(out["at"], str(tick), text)
        self.assertIn(out["basis"], ("log", "symptom"))
        self.assertLess(int(out["start"]), tick)
        self.assertGreaterEqual(int(out["end"]), tick)

    def check_stop(self, status="needs_time", **kwargs):
        out = choose(META, **kwargs)
        self.assertEqual(out["status"], status, (kwargs, out))
        self.assertTrue(out["notes"] and out["next"])
        self.assertTrue({"start", "end"}.isdisjoint(out))

    def test_vcs_failure_not_start_or_source_line(self):
        self.check_time('Error: "check.sv", 37: tb.dut.a: started at 120 ps failed at 350 ps', 35)
        self.check_time('Fatal: "driver.sv", 812: tb.dut: at time 12.50 NS', 1250)
        self.check_time("Error-[SVA] assertion failed\nTime: 5.25 ns Scope: tb.dut", 525)
        self.check_time("# ** Error: Data mismatch\n#    Time: 10 ns Iteration: 3", 1000)
        self.check_time("[ 100 ps ] ERROR: q changed", 10)
        self.check_time("Assertion failed at time: 30ps", 3)

    def test_uvm_severity_unit_and_report_body(self):
        self.check_time(
            "UVM_INFO @ 1 ns: [REPORT] ERROR inserted\n"
            "UVM_WARNING monitor.sv(74) @ 2 ns: [ERROR] retry\n"
            "UVM_ERROR check.sv(137) @ 3.25 ns: uvm_test_top [BAD] expected at 4ns\n"
            "UVM_ERROR : 1", 325
        )
        self.check_time("UVM_FATAL @ 20ps: uvm_top [DROP] timeout: 100ns", 2)
        self.check_time("UVM_ERROR @ 0.5 us: [ADDR] 0x123 count=5", 50000)
        self.check_time("UVM_ERROR @ 0.5 µs: [ADDR] 0x123 count=5", 50000)
        self.check_time("UVM_ERROR @ 0.5 μs: [ADDR] 0x123 count=5", 50000)

    def test_chinese_and_actual_observation(self):
        for text in (
            "断言在 0.35ns 失败", "仿真到350皮秒报错", "错误时刻：350 ps",
            "0.35纳秒时，数据不匹配", "在350ps，信号出现异常", "断言 350ps 失败",
            "预期在2ns结束，但实际在350ps报错", "期望 2ns，实测在 350ps 出错",
            "断言预期在1ns，实际350ps出错", "reset released at 1ns, error at 350ps",
            "Expected at 2ns, observed at 350ps", "Error t=350ps",
        ):
            with self.subTest(text=text):
                self.check_time(text, 35)

    def test_repeated_and_conflicting_diagnostics(self):
        self.check_time("UVM_ERROR @ 0.5ns: first\nError at 500ps", 50)
        for text in (
            "UVM_ERROR @ 1ns: first\nUVM_FATAL @ 5 ns: second",
            "Error at 10ns and 12ns", "报错时间 20ps、30ps", "在1ns和2ns报错",
            "Error at 10ns and at 11ns", "报错发生在1ns和在2ns",
            "报错时间 1ns 或者 3ns", "12ns 时出现错误，日志提示 @ 14ns",
            "Error @ 100ps, error @ 110ps", "Error @ 100ps\nError @ 9ps",
            "Error @ 100ps\nUVM_FATAL @ 1234: unit not printed",
            "Error @ 100ps\nError @ 2000ns",
        ):
            with self.subTest(text=text):
                self.check_stop("ambiguous", text=text)

    def test_no_unit_no_guess(self):
        for text in (
            "", "UVM_ERROR @ 12345: [SEQ] mismatch", "VCS Error at time 4500",
            "错误时刻为 35", "t=3.25: error", "Error tb.sv:223 addr=0x123 count=180",
            "UVM_ERROR : 52", "Assertion failed in cycle 51", "failed at 0x100ns",
            "Error at -2ns", "Error at 12.5", "Error at 1e3ns", "Error at 0.355ns",
            "Error at 1,500ns", "Error at 7ns_per_cycle", "Error at 2ns/clk",
            "Error at 1ns\n" + " " * 4096 + "Error at 2ns", None,
        ):
            with self.subTest(text=text):
                self.check_stop(text=text)

    def test_duration_expectations_and_non_failure_records(self):
        for text in (
            "UVM_INFO @ 20ns: [ERROR] expected", "UVM_WARNING @ 20ns: test failed",
            "Expected failure at 12ns", "Expected at 12ns, got 3", "预计在12ns出错",
            "没有在12ns报错", "在 12ns 预计报错", "在12ns没有错误", "若在10ns报错",
            "Timeout: 12ns", "timeout time=12ns", "超时时间为12ns", "超时时间：12ns",
            "Assertion starts at 4ns, then fails", "Error: started at 4ns",
            "Error 12ns later", "报错在 12ns 之后", "Error: wait for 3ns",
            "error: clock period 2ns, address=0x333", "clock period 10ns",
            "UVM_ERROR @ 900: expected at 2ns", "错误时间在1ns到2ns之间",
            "Error at 2ns-3ns", "simulator finished at time 400 ns", "4400ns",
            "At 2ns, expected q to fail", "Expected failure\nTime: 10ns",
            "在10ns开始，预计在20ns报错", "期待time=10ns报错", "进入时间为5ns，之后报错",
            "12ns时钟周期，发生错误", "误差时限20ns时，应该报错", "reset released at 1ns, error",
            "No error observed at 2ns", "not observed at 2ns", "没有实际在2ns报错",
            "expected valid at 2ns but not observed at 3ns", "timeout configured at 3ns",
        ):
            with self.subTest(text=text):
                self.check_stop(text=text)

    def test_explicit_at_wins_or_rejects_without_fallback(self):
        out = choose(META, at="200", text="Error at 100ns\nError at 300ns")
        self.assertEqual((out["at"], out["basis"]), ("200", "explicit"))
        self.assertEqual(choose(META, at="2ns")["at"], "200")
        for at in ("", "0.355ns", "2.5", "0x30", "-1", 2, True, str(MAX_TIME + 1)):
            with self.subTest(at=at):
                self.check_stop(at=at, text="Error at 5ns")


class LogFallback(unittest.TestCase):
    def test_failure_line_is_a_keyword_filter_only(self):
        for text in ("Fatal: tb", "Error-[SVA]", "assertion FAILED", "UVM_ERROR", "出错",
                     "mismatch", "信号失配", "断言触发", "100ns 未报错", "x" * 5000 + " error"):
            self.assertTrue(failure_line(text))
        for text in ("", None, "Time: 35ns", "UVM_INFO [NOTICE] reset", "error_count=0"):
            self.assertFalse(failure_line(text))

    def test_negated_events_do_not_create_anchors(self):
        for text in (
            "100ns 未报错", "在20ns没报错", "100ns 无异常", "100ns时尚未发现任何错误",
            "error at 10 ns did not occur", "error at 10 ns was expected",
            "error at 10 ns was not observed", "error at 10 ns didn't occur",
            "error at 10 ns was expected\nTime: 22 ns", "在20ns时，没有发生错误",
        ):
            with self.subTest(text=text):
                self.assertTrue(no_anchor(text))
                self.assertEqual(choose(META, text=text)["reason"], "no_anchor")
        for text in (
            "UVM_ERROR monitor.sv(61) @ 10ns: tb.c [BAD] expected 5 got 3",
            "UVM_ERROR @ 10 ns: [BAD] expected at 5ns got 0",
            "UVM_FATAL @ 10 ns: expected 0x11, got 0x12",
            "100ns 未报错，实际在10ns报错", "在20ns没报错\nError at 10 ns",
        ):
            with self.subTest(text=text):
                self.assertFalse(no_anchor(text))
                self.assertEqual(choose(META, text=text)["at"], "1000")

    def test_full_vcs_and_uvm_headers(self):
        for text in (
            'Fatal: "abc.sv", 53: tb.dbg[0]: at time 20096300 ps',
            'Fatal: "abc.sv", 53: tb.count[0]: at time 20096300 ps',
            'Error: "expected.sv", 53: tb.addr[0]: started at 9ns failed at 20096300ps',
            'UVM_FATAL /tests/expected.sv(53) @ 20096.3 ns: env [BAD] expected 2ns',
            'UVM_ERROR /tests/addr.svh(7) @ 20.0963us: [ID 11] length=4096',
        ):
            for unit, ticks in (("1ps", "20096300"), ("10ps", "2009630"), ("100ps", "200963")):
                with self.subTest(text=text, unit=unit):
                    out = choose(dict(META, time_unit=unit, last_tick="30000000"), text=text)
                    self.assertEqual((out["at"], out["basis"]), (ticks, "log"))
                    self.assertFalse(no_anchor(text))
                    self.assertNotIn("reason", out)
                    self.assertNotIn(".sv", str(out))

    def test_counts_identifiers_and_expected_times_allow_log_lookup(self):
        for text in (
            "", "数据错误，长度=4096，ID=2，地址0x8020",
            "在32字节的事务中报错", "在 8 拍后出现错误", "在3号通道上报错",
            "在 128 个 beat 后失败", "在 3 路并发时报错", "在 16 笔写事务时出错",
            "数据在第 4 笔事务时出错，预期在 20ns 完成", "错误发生在 ID 1 上",
            "在 16 位地址上报错", "burst mismatch at 4096 bytes", "Error at 18 cycles",
            "Error at 32'h1000", "在4096这个长度上报错", "在 8 这个 ID 上发生错误",
            "Error at 0x1000, len=16", "UVM_ERROR : 53", "UVM_INFO @ 12ns: no error",
            "时钟周期10ns，超过 80 拍未应答", "在 20 个周期后出现错误",
            "Error: " + "1 " * 2040,
        ):
            with self.subTest(text=text[:80]):
                out = choose(META, text=text)
                self.assertTrue(no_anchor(text))
                self.assertEqual(out["status"], "needs_time")
                self.assertEqual(out["reason"], "no_anchor")

    def test_incomplete_or_conflicting_observations_block_log_lookup(self):
        for text in (
            "UVM_ERROR @ 52: [ID] mismatch", "报错时间是 38", "Error at 1e3ns",
            "Fatal: at time 0ns", "Failed at time 0.015ns", "Error @ -1ns",
            "Error at 2000ns", "报错时间 1ns 到 2ns", "Error at 1ns-3ns",
            "Error @ 50ticks", "报错发生在20ns左右",
            "Error @ 100ps\nError @ 110ps", "Error @ 100ps\nError @ 110",
            "Error @ 1234: expected 1ns", "@ 1250", None, "x" * 4097,
        ):
            with self.subTest(text=str(text)[:80]):
                out = choose(META, text=text)
                self.assertFalse(no_anchor(text))
                self.assertNotEqual(out.get("reason"), "no_anchor")
                self.assertIn(out["status"], ("needs_time", "ambiguous"))

    def test_explicit_fields_and_dense_numeric_payloads(self):
        for text in ("Time: 50ns", "t = 50 ns", "仿真时间 50ns", "@50000ps"):
            self.assertFalse(no_anchor(text))
            self.assertEqual(choose(META, text=text)["at"], "5000")
        text = "Fatal: " + "1 " * 2020 + "at time 50ns"
        self.assertEqual(choose(META, text=text)["at"], "5000")
        self.assertEqual(choose(META, text=text + " or 60ns")["status"], "ambiguous")


class WindowBounds(unittest.TestCase):
    def test_known_clock_and_explicit_span(self):
        out = choose(META, at="10ns", period="0.5ns")
        self.assertEqual((out["start"], out["at"], out["end"]), ("849", "1000", "1050"))
        out = choose(META, at="10ns", span="50ps", period="2")
        self.assertEqual((out["start"], out["at"], out["end"]), ("996", "1000", "1001"))
        self.assertIn("period", " ".join(choose(META, at="10ns")["notes"]))

    def test_first_edge_and_inclusive_last_tick(self):
        info = dict(META, first_tick="37", last_tick="47")
        for target in (36, 37, 48):
            out = choose(info, at=str(target))
            self.assertEqual(out["status"], "needs_time")
            self.assertNotIn("start", out)
        out = choose(info, at="38", span="4")
        self.assertEqual((out["start"], out["end"]), ("37", "39"))
        out = choose(info, at="47", period="4")
        self.assertEqual((out["start"], out["end"]), ("37", "47"))
        self.assertTrue(any("clipped" in note for note in out["notes"]))
        self.assertEqual(choose(META, at="0")["status"], "needs_time")
        self.assertEqual(choose(info)["status"], "needs_time")

    def test_unclocked_probe_adapts_to_timescale_and_cap(self):
        for unit, expected in (("1fs", 1000000), ("10ps", 4000), ("1ns", 40), ("100ns", 1)):
            meta = dict(time_unit=unit, first_tick="1", last_tick="4000000", max_ticks="1000000")
            out = choose(meta, at="2000000")
            self.assertEqual(int(out["end"]) - int(out["start"]), expected)
            self.assertTrue(any("No period" in note for note in out["notes"]))

    def test_each_supported_fsdb_scale(self):
        for unit in ("fs", "ps", "ns", "us", "ms", "s"):
            for factor in (1, 10, 100):
                scale = str(factor) + unit
                meta = dict(META, time_unit=scale)
                out = choose(meta, text=f"UVM_ERROR @ {factor * 11} {unit}: q", period=scale)
                self.assertEqual((out["start"], out["at"], out["end"]), ("7", "11", "12"))

    def test_fs_scale_64_bit_and_missing_bounds(self):
        meta = dict(META, first_tick=None, last_tick=None, time_unit="1fs")
        out = choose(meta, text="UVM_FATAL @ 18446.744073709551615s: overflow")
        self.assertEqual((out["at"], out["end"]), (str(MAX_TIME), str(MAX_TIME)))
        self.assertTrue(any("incomplete" in note for note in out["notes"]))
        out = choose(meta, text="Error at 0.000001ns", period="1fs")
        self.assertEqual((out["start"], out["at"], out["end"]), ("0", "1", "2"))
        out = choose(meta, at="9007199254740993fs", max_ticks=1)
        self.assertEqual((out["start"], out["end"]), (str(2**53), str(2**53 + 1)))
        self.assertEqual(choose(meta, at="18446.744073709551616s")["status"], "needs_time")

    def test_limits_cannot_be_raised_and_never_lose_prior_tick(self):
        meta = dict(META, max_ticks="7", first_tick="20", last_tick="40")
        for cap in ("1", 2, "5", 7, 8, 1000):
            for target in range(21, 41):
                for width in ("1", "3", "8", "200ns", None):
                    out = choose(meta, at=str(target), max_ticks=cap, span=width)
                    start, end = int(out["start"]), int(out["end"])
                    self.assertTrue(20 <= start < target <= end <= 40)
                    self.assertLessEqual(end - start, min(7, int(cap)))
        self.assertEqual(meta["max_ticks"], "7")
        self.assertEqual(choose(meta, at="30", max_ticks=9999)["start"], "24")

    def test_invalid_limits_bounds_and_unknown_units(self):
        for bad in (
            {}, None, dict(META, time_unit=""), dict(META, time_unit="2ps"),
            dict(META, max_ticks="0"), dict(META, first_tick="4ns"),
            dict(META, first_tick="4", last_tick="3"), dict(META, last_tick=MAX_TIME + 1),
        ):
            self.assertEqual(choose(bad, text="Error at 2ns")["status"], "needs_time")
        for key in ("span", "period", "max_ticks"):
            for value in (True, 0, "0", "-1", "9ps", "12.3", "", str(MAX_TIME + 1)):
                self.assertEqual(choose(META, at="2ns", **{key: value})["status"], "needs_time")

    def test_reader_accepts_the_target_at_the_last_tick(self):
        meta = _parse_info("RTLENS_FSDB_INFO_1\t10ps\t100\t500")
        wave = Mock(max_signals=1, max_ticks=4)
        wave.info.return_value = meta
        wave._request.return_value = (
            "RTLENS_FSDB_1\t10ps\nS\t0\t1\t0\nV\t0\t500\t1\nE\t0\t0\nDONE"
        )
        out = choose(dict(meta, max_ticks="4"), text="Error at 5ns", period="1ns")
        _, _, _, nets = Fsdb.read(wave, "tb", ["clk"], out["start"], out["end"], 32)
        self.assertEqual(nets["clk"]["initial"], "0")
        self.assertEqual(nets["clk"]["changes"], [(500, "1")])
        wave._request.assert_called_once_with("497", "500", "32", "tb.clk")

    def test_python38_syntax(self):
        ast.parse(inspect.getsource(wave_window), feature_version=(3, 8))


if __name__ == "__main__":
    unittest.main()
