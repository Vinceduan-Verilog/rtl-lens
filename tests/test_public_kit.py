"""Reject generated data even if it was added to Git explicitly."""
import unittest

from dev.release import check_source_file


class PublicKitTests(unittest.TestCase):
    def test_source_and_documented_contract(self):
        for name in ("native/fsdb/reader.cpp", "dev/fsdb/capture.sv", "README.md",
                     "skills/rtl-lens/examples/ring/contract.json"):
            check_source_file(name, b"text")

    def test_capture_or_output_is_not_source(self):
        for name in ("trace.vcd", "data.FSDB.gz", "nets.fst", "wave.vpd", "dump.shm/a.sv",
                     "work/runs/arm/snapshot.py", "demo/run.vcd.md", "unlisted.json",
                     "result.zip", "sim.log", "project.db", "experiment.csv", "input.txt"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                check_source_file(name, b"example")

    def test_binary_with_a_source_suffix(self):
        with self.assertRaises(ValueError):
            check_source_file("data.sv", b"\x00\x01")
        with self.assertRaises(ValueError):
            check_source_file("README.md", b"\xff\xfe\xfa")
