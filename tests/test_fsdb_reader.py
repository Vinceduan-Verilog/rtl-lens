"""Bounded FSDB protocol tests without a proprietary simulator or reader."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, call, patch

import fsdb_guard
import fsdb_reader as reader
from fsdb_reader import MAX_TIME, Fsdb, ReadFailure, parse_time

INFO = "RTLENS_FSDB_INFO_1\t10ps\t2\t5000"
SCOPES = "RTLENS_FSDB_SCOPES_1\n"
DATA = "RTLENS_FSDB_1\t10ps\nS\t0\t4\t01xz\nV\t0\t21\tz00x\nV\t0\t22\t1010\nE\t0\t0\nDONE"


class ReaderTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.capture = base / "closed simulation.fsdb"
        self.capture.write_bytes(b"\x00\xff")
        # Do not require execute permission on the user's temporary filesystem.
        self.helper = Path(sys.executable).resolve()
        self.db = Fsdb(self.capture, self.helper, mib=512, seconds=4, signals=2, ticks=20)
        run = patch.object(reader, "_run")
        self.run = run.start()
        self.addCleanup(run.stop)

    def test_exact_time_and_unsigned_boundary(self):
        for word, unit, ticks in (
            ("0.000000000000001s", "1fs", 1),
            ("12.50ns", "100ps", 125),
            ("3000000ps", "1us", 3),
            ("9007199254740993ps", "1ps", 2**53 + 1),
            (str(MAX_TIME), "100s", MAX_TIME),
            ("18446.744073709551615s", "1fs", MAX_TIME),
        ):
            self.assertEqual(parse_time(word, unit), ticks)
        for bad in (None, True, 4, "", "-1", "1.0", "1e2", "10 ps", "1ps", str(MAX_TIME + 1)):
            with self.subTest(word=bad), self.assertRaises(ValueError):
                parse_time(bad, "10ps")
        with self.assertRaises(ValueError):
            parse_time("18446.744073709551616s", "1fs")

    def test_no_process_on_attachment_or_invalid_selection(self):
        self.assertEqual(self.db.summary()["max_signals"], 2)
        for opts in (
            dict(mib=127),
            dict(seconds=301),
            dict(ticks=0),
            dict(signals=17),
            dict(mib=True),
        ):
            with self.subTest(opts=opts), self.assertRaises(ValueError):
                Fsdb(self.capture, self.helper, **opts)
        for helper in (None, "relative", self.capture.parent):
            with self.assertRaises(ValueError):
                Fsdb(self.capture, helper)
        for names in ([], ["a", "a"], ["a", "b", "c"], ["dut.b"], ["*"], ["a[-1]"], ["a\n"]):
            with self.subTest(names=names), self.assertRaises(ValueError):
                self.db.read("tb", names, "20", "22", 2)
        for changes in (0, False, 257):
            with self.assertRaises(ValueError):
                self.db.read("tb", ["a"], "20", "22", changes)
        for prefix in ("", "dut.*", "dut..x", "dut.", "tb[3:0]", "t" * 385):
            with self.assertRaises(ValueError):
                self.db.scopes("clk", prefix)
        self.run.assert_not_called()

    def test_metadata_cached_and_reversed_oversized_or_unaligned_read_stops(self):
        self.run.return_value = INFO
        self.db.info()["time_unit"] = "1ns"
        self.assertEqual(self.db.info()["time_unit"], "10ps")
        for start, end in (("2", "1"), ("2", "23"), ("11ps", "40ps"), ("1", "2"), ("4999", "5001")):
            with self.subTest(start=start, end=end), self.assertRaises(ValueError):
                self.db.read("tb", ["clk"], start, end, 1)
        self.run.assert_called_once_with(self.helper, [str(self.capture), "info"], 512, 4)

    def test_metadata_not_cached_on_malformed_header(self):
        for fields in ("1ps\t2\t1", "2ps\t0\t1", f"1ns\t-\t{MAX_TIME + 1}", "1ns\t-\t-\t-"):
            self.run.return_value = "RTLENS_FSDB_INFO_1\t" + fields
            with self.assertRaises(ReadFailure):
                self.db.info()
        self.run.return_value = "RTLENS_FSDB_INFO_1\t1ps\t-\t-"
        self.assertEqual(self.db.info(), dict(time_unit="1ps", first_tick=None, last_tick=None))

    def test_scopes_boundaries_and_prefix(self):
        self.run.return_value = SCOPES + "S\ttb.dut\nS\ttb.dut.g[1]\nDONE\t1"
        self.assertEqual(self.db.scopes("a[7:0]", "tb.dut"), (["tb.dut", "tb.dut.g[1]"], True))
        self.run.assert_called_once_with(
            self.helper, [str(self.capture), "scopes", "a[7:0]", "tb.dut"], 512, 4
        )
        for rows in (
            "S\ttb.dut2\nDONE\t0",
            "S\ttb.dut\nS\ttb.dut\nDONE\t0",
            "S\ttb.dut.*\nDONE\t0",
            "DONE\t2",
            "".join(f"S\ttb.dut.u{i}\n" for i in range(17)) + "DONE\t0",
        ):
            self.run.return_value = SCOPES + rows
            with self.assertRaises(ReadFailure):
                self.db.scopes("a", "tb.dut")

    def test_exact_selection_same_tick_order_and_missing_initial(self):
        self.run.side_effect = [
            INFO,
            DATA.replace("\t22\t", "\t21\t").replace(
                "DONE", "S\t1\t1\t-\nV\t1\t22\tz\nE\t1\t1\nDONE"
            ),
        ]
        start, end, unit, waves = self.db.read("tb.g[2]", ["q[3:0]", "clk"], "0.2ns", "220ps", 2)
        self.assertEqual((start, end, unit), (20, 22, "10ps"))
        self.assertEqual(waves["q[3:0]"]["initial"], "01xz")
        self.assertEqual(waves["q[3:0]"]["changes"], [(21, "z00x"), (21, "1010")])
        self.assertEqual(
            waves["clk"], dict(width=1, initial=None, changes=[(22, "z")], truncated=True)
        )
        self.run.assert_called_with(
            self.helper,
            [str(self.capture), "20", "22", "2", "tb.g[2].q[3:0]", "tb.g[2].clk"],
            512,
            4,
        )

    def test_bad_frames_fail_closed(self):
        self.run.return_value = INFO
        self.db.info()
        for source, replacement in (
            ("10ps", "1ps"),
            ("0\t4", "0\t4097"),
            ("01xz", "0x"),
            ("z00x", "0009"),
            ("V\t0", "V\t1"),
            ("21", "20"),
            ("22", "23"),
            ("22", "20"),
            ("E\t0\t0", "V\t0\t22\t1000\nE\t0\t0"),
            ("E\t0\t0", "E\t0\t2"),
            ("E\t0\t0", "E\t1\t0"),
            ("DONE", ""),
            ("DONE", "DONE\nmore"),
        ):
            self.run.return_value = DATA.replace(source, replacement)
            with self.subTest(source=source, replacement=replacement), self.assertRaises(
                ReadFailure
            ):
                self.db.read("tb", ["q"], "20", "22", 2)

    def test_reader_errors_never_retry_a_wider_read(self):
        self.run.return_value = INFO
        self.db.info()
        for kind in ("window", "memory", "load", "missing", "timeout", "guard"):
            self.run.reset_mock()
            self.run.side_effect = ReadFailure(kind)
            with self.assertRaises(ReadFailure) as failed:
                self.db.read("tb", ["clk"], "2", "2", 1)
            self.assertEqual(failed.exception.kind, kind)
            self.run.assert_called_once_with(
                self.helper, [str(self.capture), "2", "2", "1", "tb.clk"], 512, 4
            )

    def test_capture_edit_while_reading_invalidates_response_and_cache(self):
        def edit(*args):
            self.capture.write_bytes(b"changed")
            return DATA

        self.run.return_value = INFO
        self.db.info()
        self.run.side_effect = edit
        with self.assertRaises(ReadFailure):
            self.db.read("tb", ["q"], "20", "22", 2)
        with self.assertRaises(ReadFailure):
            self.db.info()
        self.assertEqual(self.run.call_count, 2)

    def test_cached_metadata_rechecks_helper_and_omits_local_paths(self):
        self.run.return_value = INFO
        self.db.info()
        gone = FileNotFoundError(str(self.helper))
        with patch.object(reader, "_identity", side_effect=gone):
            with self.assertRaises(ReadFailure) as failed:
                self.db.info()
        self.assertNotIn(str(self.helper), str(failed.exception))
        self.run.assert_called_once()


class GuardTests(unittest.TestCase):
    def test_bounded_frames_and_only_recognized_error_codes(self):
        def launch(cmd, **options):
            options["stdout"].write(data)
            options["stderr"].write(diagnostic)
            child = MagicMock()
            child.__enter__.return_value = child
            child.wait.return_value = status
            return child

        for status, data, diagnostic, expected, index in (
            (0, b"ok\n", b"", None, None),
            (0, b"a" * 63 + b"\n", b"", "output", None),
            (0, b"partial", b"", "output", None),
            (0, b"\xff\n", b"", "protocol", None),
            (1, b"ok\n", b"missing\t1\nprivate-path\n", "missing", 1),
            (1, b"", b"private-path\n", "reader_exit", None),
            (-25, b"", b"", "output", None),
        ):
            with self.subTest(
                status=status, expected=expected, data=data, diagnostic=diagnostic
            ), patch.object(sys, "platform", "linux"), patch.object(
                reader.signal, "SIGXFSZ", 25, create=True
            ), patch.object(reader, "MAX_REPORT", 64), patch.object(
                subprocess, "Popen", side_effect=launch
            ) as spawn:
                if expected is None:
                    self.assertEqual(reader._run("/reader", ["a.fsdb", "info"], 512, 4), "ok")
                else:
                    with self.assertRaises(ReadFailure) as failed:
                        reader._run("/reader", ["a.fsdb", "info"], 512, 4)
                    self.assertEqual(
                        (failed.exception.kind, failed.exception.index), (expected, index)
                    )
                    self.assertNotIn("private-path", str(failed.exception))
                spawn.assert_called_once()

    def test_limits_before_exec_and_no_exec_after_failed_limit(self):
        limits = SimpleNamespace(
            RLIMIT_CORE=0,
            RLIMIT_AS=1,
            RLIMIT_CPU=2,
            RLIMIT_FSIZE=3,
            RLIM_INFINITY=-1,
            getrlimit=lambda kind: (100, 150) if kind == 1 else (-1, -1),
            setrlimit=Mock(),
        )
        argv = ["guard", "200", "5", "1000", "/reader", "one capture.fsdb", "info"]
        with patch.dict(sys.modules, resource=limits), patch.object(
            sys, "argv", argv
        ), patch.object(os, "umask") as mask, patch.object(os, "execv") as execute:
            fsdb_guard.main()
            limits.setrlimit.assert_has_calls(
                [call(0, (0, 0)), call(1, (100, 100)), call(2, (5, 5)), call(3, (1000, 1000))]
            )
            mask.assert_called_once_with(0o077)
            execute.assert_called_once_with("/reader", argv[4:])
            execute.reset_mock()
            limits.setrlimit.side_effect = OSError
            with self.assertRaises(OSError):
                fsdb_guard.main()
            execute.assert_not_called()

    def test_timeout_kills_group_and_reaps_once(self):
        process = MagicMock()
        process.__enter__.return_value = process
        process.wait.side_effect = [subprocess.TimeoutExpired("reader", 2), -9]
        with patch.object(sys, "platform", "linux"), patch.object(
            os, "killpg", create=True
        ) as kill, patch.object(reader.signal, "SIGKILL", 9, create=True), patch.object(
            subprocess, "Popen", return_value=process
        ) as spawn, patch.dict(os.environ, {"UNRELATED_OPTION": "never pass"}), self.assertRaises(
            ReadFailure
        ) as failed:
            reader._run(Path("/reader"), ["one capture.fsdb", "info"], 512, 2)
        self.assertEqual(failed.exception.kind, "timeout")
        self.assertEqual(process.wait.call_args_list, [call(timeout=2), call()])
        kill.assert_called_once_with(process.pid, 9)
        spawn.assert_called_once()
        cmd = spawn.call_args.args[0]
        self.assertEqual(
            cmd[-6:],
            [
                str(512 << 20),
                "2",
                str(reader.MAX_REPORT),
                str(Path("/reader")),
                "one capture.fsdb",
                "info",
            ],
        )
        opts = spawn.call_args.kwargs
        self.assertTrue(opts["start_new_session"])
        self.assertFalse(opts.get("shell"))
        self.assertNotIn("UNRELATED_OPTION", opts["env"])

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux resource limits")
    def test_linux_child_observes_hard_limits(self):
        # Run the real trampoline. A short Python probe stands in for the SDK.
        probe = """
import os, resource, sys
for kind, cap in [(resource.RLIMIT_CORE,0), (resource.RLIMIT_AS, 512<<20),
                  (resource.RLIMIT_CPU,5), (resource.RLIMIT_FSIZE,8<<20)]:
    soft,hard=resource.getrlimit(kind)
    assert 0 <= soft == hard <= cap
assert os.umask(0o077) == 0o077
assert sys.argv[1:] == ['one capture.fsdb','info']
print('ok')
"""
        result = reader._run(
            sys.executable, ["-IB", "-c", probe, "one capture.fsdb", "info"], 512, 5
        )
        self.assertEqual(result, "ok")
