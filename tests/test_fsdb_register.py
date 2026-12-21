"""Check the Claude registration preview without invoking Claude or a native reader."""

import io
import shlex
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import register_claude


class FsdbRegistration(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.db = root / "cache" / "test.db"
        self.args = ["--dry-run", "--db", str(self.db), "--root", str(root)]
        self.file = root / "wave demo.fsdb"
        self.file.write_bytes(b"\0binary fixture")
        self.helper = str(Path(sys.executable).resolve())
        self.wave = ["--fsdb", str(self.file), "--fsdb-reader", self.helper]
        self.log = root / "notes.log"
        self.log.write_text("time=9 error=1\n", encoding="utf8")
        for name in ("register_claude.shutil.which", "subprocess.Popen", "fsdb_reader._run"):
            mock = patch(name)
            self.addCleanup(mock.stop)
            self.addCleanup(mock.start().assert_not_called)

    def preview(self, extra):
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            self.assertEqual(register_claude.main(self.args + extra), 0)
        command = shlex.split(stdout.getvalue().splitlines()[-1])
        self.assertFalse(self.db.parent.exists())
        return command[command.index("--root") + 2 :]

    def rejected(self, extra):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
            register_claude.main(self.args + extra)
        self.assertEqual(error.exception.code, 2)

    def test_defaults_and_log_coexistence(self):
        self.assertEqual(self.preview([]), [])
        self.assertEqual(self.preview(self.wave), self.wave)
        combined = self.wave + ["--capture", str(self.log)]
        self.assertEqual(self.preview(combined), combined)

    def test_all_resource_limits(self):
        for option, low, high in (
            ("--fsdb-mib", 128, 65536),
            ("--fsdb-timeout", 1, 300),
            ("--fsdb-total-timeout", 1, 300),
            ("--fsdb-max-signals", 1, 16),
            ("--fsdb-max-ticks", 1, 2**64 - 1),
        ):
            with self.subTest(option=option):
                self.rejected([option, str(low)])
                for value in (low, high):
                    extra = self.wave + [option, str(value)]
                    self.assertEqual(self.preview(extra), extra)
                for value in (low - 1, high + 1):
                    self.rejected(self.wave + [option, str(value)])

    def test_require_a_regular_capture_and_absolute_helper(self):
        for extra in (
            self.wave[:2],
            self.wave[2:],
            self.wave[:3] + ["./reader"],
            self.wave[:3] + [str(self.file.parent)],
            ["--fsdb", str(self.log), *self.wave[2:]],
            ["--fsdb", str(self.file.with_name("absent.fsdb")), *self.wave[2:]],
            ["--capture", str(self.file)],
            self.wave + ["--event-map", str(self.log)],
        ):
            with self.subTest(extra=extra):
                self.rejected(extra)
