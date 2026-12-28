"""No test invokes Claude, starts a server or writes client configuration."""

import contextlib
import io
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import register_claude as register


class RegisterTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "design project"
        self.root.mkdir()
        self.db = self.base / "db dir" / "test.sqlite3"
        self.cmd = ["--root", str(self.root), "--db", str(self.db)]
        self.cli = str(self.base / "bin dir" / "claude")
        mocks = patch("register_claude.subprocess.run")
        self.run_cli = mocks.start()
        self.run_cli.return_value = subprocess.CompletedProcess([], 0)
        self.addCleanup(mocks.stop)
        lookup = patch("register_claude.shutil.which", return_value=self.cli)
        self.which = lookup.start()
        self.addCleanup(lookup.stop)

    def test_dry_run_defaults(self):
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream):
            rc = register.main(["--dry-run", "--db", "demo.db"])
        self.assertEqual(rc, 0)
        self.assertEqual(
            shlex.split(stream.getvalue().splitlines()[-1]),
            [
                "claude",
                "mcp",
                "add",
                "--scope",
                "local",
                "--transport",
                "stdio",
                "rtl-lens",
                "--",
                os.path.abspath(sys.executable),
                "-I",
                "-B",
                str(Path(register.__file__).resolve().with_name("lens.py")),
                "serve",
                "--db",
                str(Path("demo.db").resolve()),
                "--profile",
                "lean",
                "--root",
                str(Path.cwd().resolve()),
            ],
        )
        self.run_cli.assert_not_called()
        self.which.assert_not_called()

    def test_capture_is_explicit_and_single_file(self):
        capture = self.base / "sample log.txt"
        args = self.cmd + ["--dry-run", "--capture", str(capture)]
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            register.main(args)
        capture.write_text("ns=1 ISSUE active=1\n", encoding="utf8")
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream):
            self.assertEqual(register.main(args), 0)
        command = shlex.split(stream.getvalue().splitlines()[-1])
        self.assertEqual(command[-2:], ["--capture", str(capture)])
        self.run_cli.assert_not_called()

    def test_event_map_needs_sampled_capture(self):
        cfg = self.base / "local fields.map"
        cfg.write_text("REQ pick slot=index", encoding="utf-8-sig")
        args = self.cmd + ["--dry-run", "--event-map", str(cfg)]
        log = self.base / "events.log"
        vcd = self.base / "waves.vcd"
        vcd.write_text("$enddefinitions $end\n", encoding="utf8")
        log.write_text("ns=3 REQ index=3\n", encoding="utf8")
        for bad in (args, args + ["--capture", str(vcd)]):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                register.main(bad)
        args += ["--capture", str(log)]
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream):
            self.assertEqual(register.main(args), 0)
        self.assertEqual(
            shlex.split(stream.getvalue().splitlines()[-1])[-4:],
            ["--capture", str(log), "--event-map", str(cfg)],
        )
        cfg.unlink()
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            register.main(args)
        self.run_cli.assert_not_called()

    def test_debug_budget(self):
        for value in ("0", "10", "10000"):
            stream = io.StringIO()
            with contextlib.redirect_stdout(stream):
                register.main(self.cmd + ["--dry-run", "--debug-budget", value])
            args = shlex.split(stream.getvalue().splitlines()[-1])
            self.assertEqual(args[-2:], ["--debug-budget", value])
        for value in ("-1", "10001"):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                register.main(self.cmd + ["--debug-budget", value])
        self.run_cli.assert_not_called()

    def test_explicit_registration_mock_only(self):
        name = "block_2"
        value = "block; echo unsafe"
        for folder in ("scripts", "inc", "inc2", value):
            (self.root / folder).mkdir()
        for manifest in ("x.f", "y.f"):
            (self.root / manifest).touch()
        initial = set(self.root.iterdir())
        options = [
            "-f",
            "x.f",
            "--filelist",
            "y.f",
            "--source",
            value,
            "--scripts",
            "scripts",
            "--paths",
            "list",
            "--incdir",
            "inc",
            "-I",
            "inc2",
            "--exclude",
            "work",
            "--structure",
            "rtl/**",
            "--detail",
            "tb/**/*.sv",
            "--checkpoint",
            "0",
            "--max-mib",
            "32",
            "--focus-mib",
            "128",
            "--no-uvm-auto",
            "--auto-refresh",
        ]
        self.assertEqual(register.main(self.cmd + ["--name", name] + options), 0)
        self.run_cli.assert_called_once()
        positional, kwargs = self.run_cli.call_args
        command = positional[0]
        self.assertEqual(kwargs, {"cwd": str(self.root), "shell": False, "check": False})
        self.assertEqual(
            command[:9],
            [self.cli, "mcp", "add", "--scope", "local", "--transport", "stdio", name, "--"],
        )
        self.assertEqual(
            command[13:],
            [
                "serve",
                "--db",
                str(self.db),
                "--profile",
                "lean",
                "--root",
                str(self.root),
                "-f",
                "x.f",
                "-f",
                "y.f",
                "--source",
                value,
                "--scripts",
                "scripts",
                "-I",
                "inc",
                "-I",
                "inc2",
                "--exclude",
                "work",
                "--structure",
                "rtl/**",
                "--detail",
                "tb/**/*.sv",
                "--paths",
                "list",
                "--no-uvm-auto",
                "--auto-refresh",
                "--checkpoint",
                "0",
                "--max-mib",
                "32",
                "--focus-mib",
                "128",
            ],
        )
        self.assertFalse(self.db.parent.exists())
        self.assertEqual(set(self.root.iterdir()), initial)

    def test_missing_explicit_inputs_never_register(self):
        for option in ("--scripts", "-I", "--source", "-f"):
            with self.subTest(option=option), contextlib.redirect_stderr(
                io.StringIO()
            ), self.assertRaises(SystemExit):
                register.main(self.cmd + [option, "typo"])
        self.run_cli.assert_not_called()
        self.assertFalse(self.db.parent.exists())

    def test_reject_unknown_switches_and_injected_options(self):
        bad = (
            ["--shell"],
            ["--scope", "user"],
            ["--det", "tb"],
            ["--source=--rebuild"],
            ["--name", "a b"],
            ["--name=-evil"],
            ["--scripts", "../outside"],
            ["--paths", "cwd"],
            ["--focus-mib", "0"],
            ["--max-mib", "0"],
            ["--checkpoint", "-1"],
            ["--db", "source.sv"],
            ["--", "anything"],
        )
        for flags in bad:
            with self.subTest(flags=flags), contextlib.redirect_stderr(
                io.StringIO()
            ), self.assertRaises(SystemExit):
                register.main(self.cmd + flags)
        self.run_cli.assert_not_called()
        self.which.assert_not_called()

    def test_failures_do_not_retry_or_overwrite(self):
        self.which.return_value = None
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            register.main(self.cmd)
        self.run_cli.assert_not_called()
        self.which.return_value = self.cli
        self.run_cli.return_value = subprocess.CompletedProcess([], 7)
        self.assertEqual(register.main(self.cmd), 7)
        self.run_cli.assert_called_once()
        self.assertFalse(self.db.exists())


if __name__ == "__main__":
    unittest.main()
