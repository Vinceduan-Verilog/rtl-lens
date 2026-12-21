"""One wall budget for planning, reading and all recovery work. No Verdi required."""

import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch

import fsdb_reader as reader
import protocol
import wave_tools
from wave_recovery import read_window


class PlanDeadline(unittest.TestCase):
    def test_sql_progress_interrupt_reports_the_earlier_limit_and_restores_connection(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        args = dict(module="unit", scope="tb", signal="q", start="1", end="21")
        query = (
            "WITH RECURSIVE t(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM t WHERE x<5000) "
            "SELECT count(*) FROM t"
        )
        clock = SimpleNamespace(now=10.0)
        clock.monotonic = lambda: clock.now

        def slow_plan(client, **params):
            clock.now += elapsed
            client.db.execute(query)
            self.fail("Expected SQL progress interruption")

        for total, elapsed, message in ((2, 3, "total_timeout"), (60, 13, "SQL budget")):
            client = SimpleNamespace(db=db, waveform=SimpleNamespace(
                total_seconds=total, max_signals=8,
            ))
            with self.subTest(total=total), patch.object(
                reader, "monotonic", clock.monotonic
            ), patch.object(protocol, "time", clock), patch("wave_plan.plan", slow_plan):
                with self.assertRaisesRegex(ValueError, message):
                    protocol.invoke(client, "wave_read", args)
                self.assertFalse(db.in_transaction)
                self.assertEqual(wave_tools.read_deadline(), float("inf"))
                self.assertEqual(db.execute(query).fetchone(), (5000,))


class ReadDeadline(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.capture = Path(temp.name, "fixture.fsdb")
        self.capture.write_bytes(b"\0binary")
        self.args = dict(module="unit", scope="tb", signal="q", start="1", end="21")
        self.plan = dict(
            file="unit.sv", coverage={"partial": False}, evidence=[dict(line=8)],
            freshness={"status": "verified"}, status="found",
            signals=["q", "a", "b", "i", "j"], roles={},
            indexed=[dict(base="a", index="i"), dict(base="b", index="j")],
        )
        self.now = 500.0
        self.calls = []
        for stub in (
            patch.object(reader, "monotonic", side_effect=lambda: self.now),
            patch.object(reader, "_run", side_effect=self.native),
            patch.object(protocol, "read_query", return_value=self.plan),
        ):
            stub.start()
            self.addCleanup(stub.stop)

    def attach(self, total=60):
        self.client = SimpleNamespace()
        args = SimpleNamespace(
            fsdb=self.capture, fsdb_reader=sys.executable, fsdb_total_timeout=total,
        )
        wave_tools.attach(self.client, args)
        return self.client.waveform

    def native(self, helper, argv, mib, seconds):
        self.assertEqual(seconds, 30)
        self.now += 1
        if argv[1] == "info":
            self.calls.append("info")
            return "RTLENS_FSDB_INFO_1\t1ps\t0\t25"
        if argv[1] == "elements":
            self.calls.append(argv[3])
            return "\n".join([
                "RTLENS_FSDB_ELEMENTS_1",
                *(f"E\ttb.{argv[3]}[{i}]" for i in range(3)), "DONE\t0",
            ])
        names = [n.split(".")[-1] for n in argv[4:]]
        self.calls.append(names[0] if len(names) == 1 else "read")
        records = ["RTLENS_FSDB_1\t1ps"]
        for n, name in enumerate(names):
            if name in ("a", "b"):
                raise reader.ReadFailure("missing", n)
            bits = "10" if name == "i" else "01"
            records.extend([f"S\t{n}\t2\t{bits}", f"E\t{n}\t0"])
        return "\n".join([*records, "DONE"])

    def test_timeout_at_each_step_has_no_retry_or_partial_evidence(self):
        stages = ["info", "read", "a", "i", "read", "b", "j", "read"]
        for count in range(1, len(stages) + 1):
            with self.subTest(stage=count):
                self.calls.clear()
                self.attach(count)
                result = protocol.handle(
                    dict(method="tools/call", params=dict(name="wave_read", arguments=self.args)),
                    self.client,
                )
                self.assertTrue(result["isError"])
                self.assertNotIn("structuredContent", result)
                self.assertEqual(len(result["content"]), 1)
                self.assertIn("FSDB total_timeout", result["content"][0]["text"])
                self.assertEqual(self.calls, stages[:count])
                self.assertEqual(wave_tools.read_deadline(), float("inf"))
        self.calls.clear()
        self.attach(9)
        result = protocol.invoke(self.client, "wave_read", self.args)
        self.assertEqual(self.calls, stages)
        self.assertEqual([r["selector_matches"] for r in result["recovery"]],
                         [["a[2]"], ["b[1]"]])

    def test_selector_reuse_lasts_one_read_even_when_metadata_is_cached(self):
        self.plan["indexed"][1]["index"] = "i"
        wave = self.attach(8)
        for before in (["info"], []):
            self.calls.clear()
            _, notes = read_window(wave, self.plan, self.args)
            self.assertEqual(self.calls, before + ["read", "a", "i", "read", "b", "read"])
            self.assertEqual([n["selector_matches"] for n in notes], [["a[2]"], ["b[2]"]])
        self.assertEqual(wave.summary()["total_timeout_s"], 8)
        self.assertEqual(wave.summary()["timeout_s"], 30)

    def test_absent_instance_cannot_bypass_cold_metadata_or_recovery_budget(self):
        self.attach()
        missing = self.args.copy()
        del missing["scope"]
        for args in (missing, dict(self.args, scope="tb.*")):
            with self.assertRaises(ValueError):
                protocol.invoke(self.client, "wave_read", args)
        self.assertEqual(self.calls, [])

        def absent(helper, argv, mib, seconds):
            if argv[1] == "info":
                return self.native(helper, argv, mib, seconds)
            self.now += 1
            if argv[1] == "elements":
                self.calls.append("elements")
                self.assertEqual(argv[2:], ["tb.absent", "q"])
                return "RTLENS_FSDB_ELEMENTS_1\nDONE\t0"
            self.calls.append("read")
            self.assertEqual(argv[4], "tb.absent.q")
            raise reader.ReadFailure("missing", 0)

        args = dict(self.args, scope="tb.absent")
        for total in range(1, 5):
            self.calls.clear()
            self.attach(total)
            reason = "total_timeout" if total <= 3 else "FSDB missing"
            with self.subTest(total=total), patch.object(
                reader, "_run", side_effect=absent
            ), self.assertRaisesRegex(ValueError, reason):
                protocol.invoke(self.client, "wave_read", args)
            self.assertEqual(self.calls, ["info", "read", "elements"][:total])

    def test_source_cost_counts_before_first_helper_and_after_last(self):
        for first, final, expected in ((10, 0, 0), (8, 0, 2), (1, 1, 8)):
            with self.subTest(first=first, final=final):
                wave = self.attach(10)
                self.calls.clear()

                def source(_):
                    self.now += final if self.calls else first
                    return self.plan

                with self.assertRaisesRegex(reader.ReadFailure, "total_timeout"):
                    wave_tools.invoke(wave, "wave_read", self.args, source)
                self.assertEqual(len(self.calls), expected)
                self.assertEqual(wave_tools.read_deadline(), float("inf"))

    def test_new_request_on_same_reader_gets_a_fresh_budget(self):
        wave = self.attach(2)
        with self.assertRaisesRegex(reader.ReadFailure, "total_timeout"):
            read_window(wave, self.plan, self.args)
        self.assertEqual(self.calls, ["info", "read"])
        self.now += 5
        result = protocol.invoke(self.client, "wave_read", dict(self.args, select=["q"]))
        self.assertEqual(self.calls, ["info", "read", "q"])
        self.assertIn("q", result["initial"])
        self.assertEqual(wave_tools.read_deadline(), float("inf"))


class HelperDeadline(unittest.TestCase):
    def setUp(self):
        self.now = 100.0
        self.process = MagicMock()
        self.process.__enter__.return_value = self.process
        self.spawn_time = 0
        for stub in (
            patch.object(reader, "monotonic", side_effect=lambda: self.now),
            patch.object(sys, "platform", "linux"),
            patch.object(os, "killpg", create=True),
            patch.object(reader.signal, "SIGKILL", 9, create=True),
            patch.object(subprocess, "Popen", side_effect=self.launch),
        ):
            stub.start()
            self.addCleanup(stub.stop)

    def launch(self, cmd, **options):
        self.now += self.spawn_time
        return self.process

    def test_deadline_already_passed_never_launches(self):
        with self.assertRaisesRegex(reader.ReadFailure, "total_timeout"), reader.read_budget(1):
            self.now += 1
            reader._run("/reader", ["a.fsdb", "info"], 512, 30)
        subprocess.Popen.assert_not_called()
        os.killpg.assert_not_called()

    def test_startup_spent_budget_kills_and_reaps_without_positive_wait(self):
        self.spawn_time = 2
        with self.assertRaisesRegex(reader.ReadFailure, "total_timeout"), reader.read_budget(2):
            reader._run("/reader", ["a.fsdb", "info"], 512, 30)
        self.process.wait.assert_called_once_with()
        os.killpg.assert_called_once_with(self.process.pid, 9)

    def test_fractional_remainder_and_shorter_helper_cap(self):
        self.spawn_time = 0.25
        for budget, wait, kind in ((1, 0.75, "total_timeout"), (60, 30, "timeout")):
            self.process.wait.reset_mock()
            self.process.wait.side_effect = [subprocess.TimeoutExpired("reader", wait), -9]
            os.killpg.reset_mock()
            with self.assertRaises(reader.ReadFailure) as exc, reader.read_budget(budget):
                reader._run("/reader", ["a.fsdb", "info"], 512, 30)
            self.assertEqual(exc.exception.kind, kind)
            self.assertEqual(subprocess.Popen.call_args.args[0][4], "30")
            self.assertEqual(self.process.wait.call_args_list, [call(timeout=wait), call()])
            os.killpg.assert_called_once_with(self.process.pid, 9)
