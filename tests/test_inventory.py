import contextlib
import io
import os
from pathlib import Path
import shlex
import stat
import tempfile
import unittest
from unittest.mock import Mock, patch

import inventory


class InventoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "src"
        self.root.mkdir()

    def source(self, rel, size):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("wb") as stream:
            stream.truncate(size)
        return path

    def run_cli(self, *extra):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = inventory.main(["--root", str(self.root), *map(str, extra)])
        return code, stdout.getvalue(), stderr.getvalue()

    def test_no_content_reads_or_writes(self):
        for rel in (
            "rtl/a.V",
            "rtl/b.sv",
            "rtl/defs.svh",
            "rtl/lib.vinc",
            "Gemfile",
            "gen/test.pl",
            "log.txt",
            "csrc/ignored.v",
        ):
            self.source(rel, 9)
        tree = set(self.root.rglob("*"))
        stats = inventory.Inventory(2)
        with patch("builtins.open", side_effect=AssertionError("source opened")), patch(
            "io.open", side_effect=AssertionError("source opened")
        ):
            stats.walk(self.root)
        self.assertEqual(set(self.root.rglob("*")), tree)
        self.assertEqual(stats.counts["Total"], [6, 54])
        self.assertEqual(stats.counts["Verilog"], [2, 18])
        self.assertEqual(stats.counts[".v only"], [1, 9])
        self.assertEqual(stats.counts["SystemVerilog"], [2, 18])
        self.assertEqual(stats.counts["Ruby"], [1, 9])
        self.assertEqual(stats.counts["Perl"], [1, 9])
        self.assertEqual((stats.excluded, stats.errors), (1, 0))
        self.assertEqual(len(stats.largest), 2)

    def test_bounds_and_top_n_without_allocating_source_payloads(self):
        stats = inventory.Inventory(2)
        mib = inventory.MIB
        for n in (1, 12, 64, 256, 1024):
            stats.add("even.v", "Verilog", n * mib)
            stats.add("odd.v", "Verilog", n * mib + 1)
        self.assertEqual([stats.counts[label][0] for label in inventory.LABELS], [1, 2, 2, 2, 2, 1])
        self.assertEqual(stats.counts["> 12 MiB"][0], 7)
        self.assertEqual(sorted(n for n, _ in stats.largest), [1024 * mib, 1024 * mib + 1])

    def test_pilot_filelist_and_no_overwrite(self):
        self.source("dir a/big.v", 20)
        self.source("-test.sv", 10)
        self.source("small.rb", 5)
        path = self.base / "pilot.f"
        rc, output, _ = self.run_cli(
            "--disk", self.base, "--top", 2, "--list", path, "--ratio", 1.5
        )
        self.assertEqual(rc, 0)
        self.assertIn("53 B", output)
        self.assertIn("pilot source bytes 30", output)
        original = path.read_text(encoding="utf-8")
        self.assertEqual(shlex.split(original), ["./dir a/big.v", "./-test.sv"])
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(path.stat().st_mode) & 0o077, 0)
        with self.assertRaises(SystemExit):
            self.run_cli("--list", path)
        self.assertEqual(path.read_text(encoding="utf-8"), original)

    def test_invalid_arguments_and_unsafe_filelist_names(self):
        path = self.base / "test.f"
        for rel in ("a\nb.v", "rtl/$ROOT.v", "gen/%path%.v", "gen/\x60foo\x60.sv"):
            with self.assertRaises(ValueError):
                inventory.write_list(path, [(1, rel)])
            self.assertFalse(path.exists())
        for value in ("NaN", "inf", "0", "-1"):
            with self.assertRaises(SystemExit):
                self.run_cli("--ratio", value)
        with self.assertRaises(SystemExit):
            self.run_cli("--top", -1)
        rc, out, _ = self.run_cli("--top", 0)
        self.assertEqual(rc, 0)
        self.assertNotIn("Approximate main index", out)

    def test_links_and_special_files_are_skipped(self):
        stats = inventory.Inventory(5)
        if os.name != "posix":
            # Windows hosts often forbid creation of symlinks. Exercise the
            # same metadata decisions for symlinks, reparse points and pipes.
            entries = []
            for mode, attrs in ((stat.S_IFLNK, 0), (stat.S_IFDIR, 0x400), (stat.S_IFIFO, 0)):
                item = Mock()
                item.name = "external.v"
                item.stat.return_value = Mock(st_mode=mode, st_file_attributes=attrs)
                entries.append(item)
            with patch(
                "inventory.os.scandir", return_value=contextlib.nullcontext(entries)
            ) as scan:
                stats.walk(self.root)
            scan.assert_called_once()
            for item in entries:
                item.stat.assert_called_once_with(follow_symlinks=False)
            self.assertEqual((stats.links, stats.errors, stats.counts["Total"]), (2, 0, [0, 0]))
            return
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "out.v").touch()
        try:
            (self.root / "external").symlink_to(outside, target_is_directory=True)
            (self.root / "linked.v").symlink_to(outside / "out.v")
        except OSError as exc:
            self.skipTest("Symlinks unavailable on this host: " + str(exc))
        if hasattr(os, "mkfifo"):
            os.mkfifo(self.root / "pipe.v")
        stats.walk(self.root)
        self.assertEqual(stats.links, 2)
        self.assertEqual(stats.counts["Total"], [0, 0])
        self.assertEqual(stats.errors, 0)

    def test_missing_permissions_do_not_make_a_partial_pilot(self):
        path = self.base / "pilot.f"
        with patch("inventory.os.scandir", side_effect=PermissionError(13, "Access denied")):
            rc, output, err = self.run_cli("--list", path)
        self.assertEqual(rc, 1)
        self.assertIn("metadata errors 1", output)
        self.assertIn("Incomplete inventory", err)
        self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
