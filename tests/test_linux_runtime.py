"""Live Linux checks for procfs, advisory writer locks and descriptor walks."""

import errno
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import inventory
from mcp_bench import Stdio
from writer_lock import WriterLock


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(sys.platform == "linux", "Requires Linux procfs, flock and dir_fd")
class LinuxRuntime(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.db = self.base / "index.db"

    def test_status_and_benchmark_measure_the_same_linux_process(self):
        if not Path("/proc/self/status").is_file():
            self.skipTest("procfs is unavailable")
        cmd = [
            sys.executable,
            "-I",
            "-B",
            str(ROOT / "lens.py"),
            "serve",
            "--root",
            str(ROOT / "example"),
            "--db",
            str(self.db),
        ]
        with tempfile.TemporaryFile(dir=self.base) as log:
            client = Stdio(cmd, log)
            try:
                client.initialize()
                client.call("index_status", timeout=10)  # Warm the status path.
                status = client.call("index_status", timeout=10)
                peak = client.memory()
                rows = Path("/proc/%d/status" % client.proc.pid).read_bytes().splitlines()
            finally:
                client.close()
        kib = {
            row.split()[0]: int(row.split()[1])
            for row in rows
            if row.startswith((b"VmRSS:", b"VmHWM:"))
        }
        self.assertGreater(status["rss_mib"], 0)
        self.assertGreaterEqual(status["peak_rss_mib"], status["rss_mib"])
        # Sampling straddles one small JSON reply. Allow page accounting drift.
        self.assertAlmostEqual(status["rss_mib"], kib[b"VmRSS:"] / 1024, delta=1.0)
        self.assertAlmostEqual(status["peak_rss_mib"], kib[b"VmHWM:"] / 1024, delta=1.0)
        self.assertAlmostEqual(peak, kib[b"VmHWM:"] / 1024, delta=1.0)

    def test_writer_observes_foreign_flock_and_recovers_after_exit(self):
        import fcntl

        child = """
import os, sys
sys.path.insert(0, sys.argv[1])
from writer_lock import Busy, WriterLock
try:
    with WriterLock(sys.argv[2]):
        print('acquired', flush=True)
        os._exit(0)  # Deliberately bypass __exit__ and Python cleanup.
except Busy:
    print('busy')
"""

        def attempt(db):
            return subprocess.check_output(
                [sys.executable, "-I", "-B", "-c", child, str(ROOT), str(db)], timeout=10
            ).strip()

        path = WriterLock(self.db).path
        with path.open("w+b") as owner:
            fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(attempt(self.db), b"busy")
            self.assertEqual(attempt(self.base / "another.db"), b"acquired")
        self.assertEqual(attempt(self.db), b"acquired")
        with WriterLock(self.db) as recovered:
            self.assertTrue(os.path.samestat(os.fstat(recovered.handle), path.stat()))

    def walk_during_change(self, change):
        self.assertTrue(inventory._USE_FD)
        root = self.base / "src"
        (root / "rtl").mkdir(parents=True)
        (root / "rtl" / "original.v").write_bytes(b"abc")
        opened = []

        class ChangingTree(inventory.Inventory):
            def walk(walker, directory, prefix="", parent_fd=None):
                # Intervene after the real DirEntry.stat but before child open.
                if prefix == "rtl/":
                    self.assertEqual(directory, "rtl")
                    self.assertTrue(os.path.samestat(os.fstat(parent_fd), root.stat()))
                    opened.append(parent_fd)
                    change(root)
                super().walk(directory, prefix, parent_fd)

        stats = ChangingTree(5)
        stats.walk(root)
        self.assertEqual(len(opened), 1)
        with self.assertRaises(OSError) as closed:
            os.fstat(opened[0])
        self.assertEqual(closed.exception.errno, errno.EBADF)
        return stats

    def test_inventory_follows_open_directory_across_rename(self):
        def replace_parent(root):
            root.rename(self.base / "moved")
            (root / "rtl").mkdir(parents=True)
            (root / "rtl" / "replacement.sv").write_bytes(b"wrong")

        stats = self.walk_during_change(replace_parent)
        self.assertEqual(stats.errors, 0)
        self.assertEqual(stats.largest, [(3, "rtl/original.v")])

    def test_inventory_refuses_child_swapped_to_link_after_stat(self):
        def replace_child(root):
            moved = self.base / "outside"
            (root / "rtl").rename(moved)
            (root / "rtl").symlink_to(moved, target_is_directory=True)

        stats = self.walk_during_change(replace_child)
        self.assertEqual(stats.errors, 1)
        self.assertIn("rtl/", stats.warnings[0])
        self.assertEqual(stats.counts["Total"], [0, 0])


if __name__ == "__main__":
    unittest.main()
