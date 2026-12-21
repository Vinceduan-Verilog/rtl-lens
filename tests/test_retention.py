"""Publication retention performs all deletion tests in a private temp tree."""

import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from dev import retention
from dev.retention import prune
from dev.retention import publish as install


def publish(folder, version, wheel=True):
    names = [f"rtl-lens-{version}-offline.zip"]
    if wheel:
        names.append(f"rtl_lens-{version}-py3-none-any.whl")
    output = []
    for name in names:
        target = folder / name
        with ZipFile(target, "w") as z:
            z.writestr("version.txt", version)
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        side = folder / (name + ".sha256")
        side.write_bytes(f"{digest}  {name}\n".encode("ascii"))
        output.extend([target, side])
    return output


class RetentionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.out = self.root / "published"
        self.out.mkdir()
        self.new = publish(self.out, "1.0.0")

    def test_verified_publication_is_repeatable(self):
        old = publish(self.out, "0.9.0")
        staged = self.root / "stage"
        staged.mkdir()
        new = publish(staged, "1.1.0")
        self.assertEqual(install(staged, self.out, "1.1.0"), sorted(p.name for p in old))
        self.assertEqual(install(staged, self.out, "1.1.0"), [])
        for item in new + self.new:
            self.assertEqual(item.read_bytes(), (self.out / item.name).read_bytes())
        original = new[0].read_bytes()
        with ZipFile(new[0], "a") as z:
            z.writestr("changed.txt", "changed")
        digest = hashlib.sha256(new[0].read_bytes()).hexdigest()
        new[1].write_bytes(f"{digest}  {new[0].name}\n".encode("ascii"))
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            install(staged, self.out, "1.1.0")
        self.assertEqual(original, (self.out / new[0].name).read_bytes())

    def test_reject_downgrade_before_copy_or_cleanup(self):
        staged = self.root / "stage"
        staged.mkdir()
        publish(staged, "1.2.0")
        publish(self.out, "1.10.0", False)
        publish(self.out, "0.9.0")
        before = {p.name: p.read_bytes() for p in self.out.iterdir()}
        with self.assertRaisesRegex(ValueError, "downgrade"):
            install(staged, self.out, "1.2.0")
        with self.assertRaisesRegex(ValueError, "downgrade"):
            prune(self.out, "1.0.0")
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.out.iterdir()})

    def test_interrupted_write_is_retryable(self):
        old = publish(self.out, "0.9.0")
        staged = self.root / "stage"
        staged.mkdir()
        publish(staged, "1.1.0")
        write = Path.write_bytes

        def interrupt(path, data):
            if path.name.endswith(".whl"):
                return write(path, data[:3])
            return write(path, data)

        with patch.object(Path, "write_bytes", interrupt), self.assertRaises(OSError):
            install(staged, self.out, "1.1.0")
        self.assertEqual(set(self.out.iterdir()), set(old + self.new))
        self.assertEqual(install(staged, self.out, "1.1.0"), sorted(p.name for p in old))

    def test_copy_uses_verified_bytes_even_if_staging_is_replaced(self):
        staged = self.root / "stage"
        staged.mkdir()
        files = publish(staged, "1.1.0")
        original = {p.name: p.read_bytes() for p in files}
        prepare = retention.prepare_directory

        def replace_after_verification(folder):
            with ZipFile(files[0], "a") as z:
                z.writestr("late.txt", "unverified change")
            digest = hashlib.sha256(files[0].read_bytes()).hexdigest()
            files[1].write_bytes(f"{digest}  {files[0].name}\n".encode("ascii"))
            return prepare(folder)

        with patch.object(retention, "prepare_directory", replace_after_verification):
            self.assertEqual(install(staged, self.out, "1.1.0"), [])
        self.assertNotEqual(files[0].read_bytes(), original[files[0].name])
        for name, expected in original.items():
            self.assertEqual((self.out / name).read_bytes(), expected)

    def test_late_conflict_reports_partial_files_without_pruning_or_replacing(self):
        old = publish(self.out, "0.9.0")
        staged = self.root / "stage"
        staged.mkdir()
        files = publish(staged, "1.1.0")
        collision = self.out / files[1].name
        write = Path.write_bytes

        def concurrent_write(path, data):
            if path.name == files[-1].name:
                write(collision, b"other publisher")
            return write(path, data)

        with patch.object(Path, "write_bytes", concurrent_write), self.assertRaises(OSError) as err:
            install(staged, self.out, "1.1.0")
        self.assertIn("failed at " + files[1].name, str(err.exception))
        self.assertIn("Added " + files[0].name, str(err.exception))
        self.assertIsInstance(err.exception.__cause__, FileExistsError)
        self.assertEqual(collision.read_bytes(), b"other publisher")
        self.assertEqual((self.out / files[0].name).read_bytes(), files[0].read_bytes())
        self.assertFalse((self.out / files[2].name).exists())
        self.assertTrue(all(p.is_file() for p in old + self.new))
        collision.write_bytes(files[1].read_bytes())
        self.assertEqual(install(staged, self.out, "1.1.0"), sorted(p.name for p in old))

    def test_full_length_bad_write_does_not_expose_a_partial_release(self):
        staged = self.root / "stage"
        staged.mkdir()
        files = publish(staged, "1.1.0")
        write = Path.write_bytes

        def corrupt(path, data):
            return write(path, b"!" * len(data) if path.name == files[-1].name else data)

        with patch.object(Path, "write_bytes", corrupt), self.assertRaisesRegex(OSError, "write"):
            install(staged, self.out, "1.1.0")
        self.assertEqual(set(self.out.iterdir()), set(self.new))

    def test_staged_checksum_boundary_before_creating_nested_destination(self):
        staged = self.root / "stage"
        staged.mkdir()
        side = publish(staged, "1.1.0")[-1]
        target = self.root / "outer" / "inner"
        checksum = side.read_bytes()
        side.unlink()
        with self.assertRaisesRegex(ValueError, "Missing staged artifact"):
            install(staged, target, "1.1.0")
        side.write_bytes(checksum.ljust(513, b"\n"))
        with self.assertRaisesRegex(ValueError, "invalid checksum"):
            install(staged, target, "1.1.0")
        self.assertFalse(target.parent.exists())
        side.write_bytes(checksum.ljust(512, b"\n"))
        self.assertEqual(install(staged, target, "1.1.0"), [])
        self.assertEqual((target / side.name).read_bytes(), side.read_bytes())

    def test_reject_reparse_before_creating_child_or_reading_stage(self):
        staged = self.root / "stage"
        staged.mkdir()
        files = publish(staged, "1.1.0")
        child = self.out / "hidden"
        real = retention._link
        for item in (self.out, files[0], files[-1]):
            info = item.lstat()
            with patch.object(
                retention,
                "_link",
                side_effect=lambda s, info=info: os.path.samestat(s, info) or real(s),
            ), self.assertRaises(ValueError):
                install(staged, child, "1.1.0")
            self.assertFalse(child.exists())

    def test_conflicting_publication_never_prunes(self):
        old = publish(self.out, "0.9.0")
        staged = self.root / "stage"
        staged.mkdir()
        new = publish(staged, "1.1.0")
        (self.out / new[-1].name).write_text("different")
        with self.assertRaises(ValueError):
            install(staged, self.out, "1.1.0")
        self.assertTrue(all(item.exists() for item in old))
        self.assertFalse((self.out / new[0].name).exists())

    def test_numeric_only_in_one_directory(self):
        old = publish(self.out, "0.9.99") + publish(self.out, "0.10.0", False)
        prior = publish(self.out, "0.10.1", False)
        orphan = self.out / "rtl_lens-0.7.1-py3-none-any.whl.sha256"
        orphan.touch()
        old.append(orphan)
        others = [
            self.out / n
            for n in (
                "rtl-lens-0.9.99-offline.zip.backup",
                "rtl-lens-0.01.9-offline.zip",
                "rtl_lens-0.9.9-cp39-none-any.whl",
                "rtl-lens-0.7.1.zip",
                "rtl-lens-0.8.1-offline.zip.sha256.txt",
                "README.md",
                "release.json",
                "rtl-lens-2.0.0-offline.zip.sha256",
            )
        ]
        for p in others:
            p.touch()
        sub = self.out / "rtl-lens-0.7.2-offline.zip"
        sub.mkdir()
        nested = publish(sub, "0.6.4")
        self.assertEqual(sorted(p.name for p in old), prune(self.out, "1.0.0"))
        self.assertEqual([], prune(self.out, "1.0.0"))
        self.assertTrue(all(p.exists() for p in self.new + prior + others + nested))
        self.assertFalse(any(p.exists() for p in old))

    def test_missing_or_corrupt_retained_files_leave_old_releases(self):
        prior = publish(self.out, "0.99.0")
        old = publish(self.out, "0.2.0")
        for p in self.new + prior:
            with self.subTest(name=p.name):
                original = p.read_bytes()
                p.write_bytes(original + b"bad")
                with self.assertRaises(ValueError):
                    prune(self.out, "1.0.0")
                self.assertTrue(all(x.exists() for x in old))
                p.write_bytes(original)
        prior[-1].unlink()
        with self.assertRaises(ValueError):
            prune(self.out, "1.0.0")
        self.assertTrue(all(x.exists() for x in old))

    def test_invalid_zip_even_with_its_matching_checksum(self):
        prior = publish(self.out, "0.9.0", False)
        old = publish(self.out, "0.7.0")
        prior[0].write_bytes(b"invalid")
        digest = hashlib.sha256(b"invalid").hexdigest()
        prior[1].write_text(f"{digest}  {prior[0].name}\n", encoding="ascii")
        with self.assertRaises(ValueError):
            prune(self.out, "1.0.0")
        self.assertTrue(all(x.exists() for x in old))

    def test_no_previous_release_or_invalid_version(self):
        orphan = self.out / "rtl-lens-0.7.0-offline.zip.sha256"
        orphan.touch()
        self.assertEqual([], prune(self.out, "1.0.0"))
        for version in ("01.0.0", "../1.0.0", "1.0.0-rc1", "1.0.0\n"):
            with self.assertRaises(ValueError):
                prune(self.out, version)
        self.assertTrue(orphan.exists())

    def test_nonregular_targets_and_reparse_points(self):
        publish(self.out, "0.9.0")
        stale = self.out / "rtl-lens-0.5.1-offline.zip"
        stale.write_bytes(b"keep")
        real = retention._link

        def reparse(info):
            return info.st_ino == stale.lstat().st_ino or real(info)

        with patch.object(retention, "_link", side_effect=reparse):
            self.assertEqual([], prune(self.out, "1.0.0"))
        self.assertTrue(stale.exists())
        if os.name != "nt":
            link = self.root / "link"
            link.symlink_to(self.out, target_is_directory=True)
            with self.assertRaises(ValueError):
                prune(link, "1.0.0")
            stale.unlink()
            target = self.root / "outside"
            target.write_bytes(b"keep")
            stale.symlink_to(target)
            self.assertEqual([], prune(self.out, "1.0.0"))
            self.assertTrue(stale.is_symlink())
            self.assertEqual(b"keep", target.read_bytes())
