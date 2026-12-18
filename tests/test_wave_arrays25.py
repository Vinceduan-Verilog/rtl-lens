"""Indexed FSDB leaves must be declared in the requested instance."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import fsdb_reader as reader

SCOPE = "tb.dut.ports[0].transport"
BASE = "wr_bytes_by_slot"
HEADER = "RTLENS_FSDB_ELEMENTS_1\n"


def frame(*names, scope=SCOPE, cut=0):
    rows = "".join(f"E\t{scope}.{name}\n" for name in names)
    return f"{HEADER}{rows}DONE\t{cut}"


class ArrayElements(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.capture = Path(work.name).resolve() / "closed simulation.fsdb"
        self.capture.write_bytes(b"\x00\xff")
        self.helper = Path(sys.executable).resolve()
        self.wave = reader.Fsdb(self.capture, self.helper, signals=1, mib=512, seconds=4)
        launch = patch.object(reader, "_run")
        self.run = launch.start()
        self.addCleanup(launch.stop)

    def test_exact_metadata_request_keeps_sparse_and_multidimensional_indices(self):
        names = [BASE + suffix for suffix in ("[12]", "[1]", "[002][31]")]
        self.run.return_value = frame(*names)
        self.assertEqual(self.wave.elements(SCOPE, BASE), (names, False))
        self.run.assert_called_once_with(
            self.helper, [str(self.capture), "elements", SCOPE, BASE], 512, 4
        )
        # Metadata must not bypass the operator's one-signal value limit.
        with self.assertRaises(ValueError):
            self.wave.read(SCOPE, names, "0", "1", 2)
        self.run.assert_called_once()

    def test_missing_and_bounded_metadata(self):
        self.run.return_value = frame()
        self.assertEqual(self.wave.elements(SCOPE, BASE), ([], False))
        names = [f"{BASE}[{i}]" for i in range(16)]
        for cut in (0, 1):
            self.run.return_value = frame(*names, cut=cut)
            self.assertEqual(self.wave.elements(SCOPE, BASE), (names, bool(cut)))
        self.run.return_value = frame(*names, BASE + "[16]", cut=1)
        with self.assertRaisesRegex(reader.ReadFailure, "protocol"):
            self.wave.elements(SCOPE, BASE)

    def test_exact_scope_and_plain_base_required_before_launch(self):
        for where in (None, "", 1, "tb..u", "tb.*", "tb.dut[0:1]", "t" * 385):
            with self.subTest(scope=where), self.assertRaises(ValueError):
                self.wave.elements(where, BASE)
        for base in (None, "", False, "u.a", "a[1]", "a[2:1]", "a*", "a\n", "a" * 129):
            with self.subTest(base=base), self.assertRaises(ValueError):
                self.wave.elements(SCOPE, base)
        self.run.assert_not_called()

    def test_reject_siblings_partial_names_packed_ranges_and_invalid_frames(self):
        good = BASE + "[1]"
        for bad in (
            frame(good, scope=SCOPE.replace("[0]", "[1]")),
            frame(good, scope=SCOPE + "2"),
            frame(good, scope=SCOPE + ".child"),
            frame(good, scope="tb.dut"),
            frame(good, good),
            frame(BASE),
            frame(BASE + "_other[1]"),
            frame(BASE + "[7:0]"),
            frame(good + "[7:0]"),
            frame(good + "[*]"),
            frame(good + "[-2]"),
            frame(good + "[12345678901]"),
            frame(good + "[0]" * 40),
            frame(good, cut=2),
            frame(good).replace("E\t", "S\t"),
            frame(good).replace("ELEMENTS", "SCOPES"),
            frame(good) + "\nmore",
            HEADER,
        ):
            self.run.return_value = bad
            with self.subTest(bad=bad), self.assertRaisesRegex(reader.ReadFailure, "protocol"):
                self.wave.elements(SCOPE, BASE)

    def test_no_retry_with_older_reader(self):
        self.run.side_effect = reader.ReadFailure("unsupported")
        with self.assertRaisesRegex(reader.ReadFailure, "unsupported"):
            self.wave.elements(SCOPE, BASE)
        self.run.assert_called_once()

    def test_capture_change_invalidates_elements(self):
        def edit(*args):
            self.capture.write_bytes(b"changed")
            return frame(BASE + "[1]")

        self.run.side_effect = edit
        with self.assertRaisesRegex(reader.ReadFailure, "stale"):
            self.wave.elements(SCOPE, BASE)
        self.run.assert_called_once()
