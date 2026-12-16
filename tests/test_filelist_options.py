"""Filelist recovery, physical locations and explicit CLI selections."""

import argparse
from contextlib import closing, redirect_stderr, redirect_stdout
import io
from pathlib import Path
import sqlite3
import tempfile
import unittest

import catalog


class FilelistOptions(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "project"
        self.root.mkdir()
        self.db = self.root.parent / "cache.db"
        self.manifest = self.root / "design.f"
        self.manifest.write_text("a.sv\n")
        for name in "abcd":
            (self.root / f"{name}.sv").write_text(f"module {name}; endmodule\n")

    def index(self, profile=None, **kwargs):
        defaults = dict(
            root=self.root,
            db=self.db,
            filelist=["design.f"],
            source=[],
            scripts=[],
            incdir=[],
            paths="root",
            exclude=[],
            detail=[],
            structure=[],
            max_mib=None,
            mode="full",
            no_uvm_auto=False,
            checkpoint=1,
            rebuild=False,
            verify=False,
        )
        args = argparse.Namespace(**dict(defaults, **kwargs))
        with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
            return catalog.index(args, profile=profile)

    def rows(self, query):
        with closing(sqlite3.connect(str(self.db))) as db:
            return db.execute(query).fetchall()

    def paths(self):
        return {path for (path,) in self.rows("SELECT path FROM src")}

    def test_options_skip_only_their_operands(self):
        self.manifest.write_text(
            '-full64 -sverilog -timescale 1ns/1ps a.sv -o "out dir/simv" b.sv\n'
            '-l "logs/compile log" -top dut -work lib -access +rwc -v c.sv\n'
            "-timescale=10ns/1ns -Mdir=work -l=sim.log -o=simv d.sv # end\n"
        )
        self.assertEqual(self.index()["issues"], 0)
        self.assertEqual(self.paths(), {"a.sv", "b.sv", "c.sv", "d.sv"})
        self.assertEqual(len(self.rows("SELECT * FROM listing")), 4)

    def test_unknown_switch_does_not_invent_a_missing_file_for_an_opaque_value(self):
        self.manifest.write_text("-vendor simv a.sv\n-flag compile.log b.sv\nmissing.svh\n")
        self.assertEqual(self.index()["issues"], 3)
        self.assertEqual(self.paths(), {"a.sv", "b.sv"})
        issues = self.rows("SELECT path,reason FROM issue ORDER BY rowid")
        self.assertEqual([p for p, _ in issues], ["design.f:1", "design.f:2", "design.f:3"])
        self.assertIn("missing", issues[-1][1])

    def test_missing_switch_values_recover_next_source_and_option(self):
        self.manifest.write_text("-timescale a.sv\n-o\nb.sv\n-l -v c.sv\n-f -I d.sv\n-D\n")
        self.assertEqual(self.index()["issues"], 6)
        self.assertEqual(self.paths(), {"a.sv", "b.sv", "c.sv", "d.sv"})
        self.assertEqual(
            self.rows("SELECT path, reason FROM issue ORDER BY rowid"),
            [
                (f"design.f:{line}", "missing argument for " + flag)
                for line, flag in [
                    (1, "-timescale"),
                    (2, "-o"),
                    (4, "-l"),
                    (5, "-f"),
                    (5, "-I"),
                    (6, "-D"),
                ]
            ],
        )

    def test_continued_plus_lists_nested_files_and_physical_lines(self):
        for name in ("a", "b", "dir c"):
            (self.root / name).mkdir()
            (self.root / name / (name[0] + ".svh")).touch()
        (self.root / "a.sv").write_text(
            '\x60include "a.svh"\n\x60include "b.svh"\n\x60include "d.svh"\n'
        )
        (self.root / "other file.f").write_text("-v \\\n a.sv\n")
        self.manifest.write_bytes(
            b'+incdir+a \\\r\n   +b \\\r\n +"dir c" \\\r\n +define+ON=1 \\\r\n +EXTRA\r\n'
            b'-f \\\r\n "other file.f"\r\n-timescale \\\r\n 1ns/1ps\r\nb.\\\r\nsv\r\n'
        )
        self.assertEqual(self.index()["issues"], 0)
        self.assertEqual(self.paths(), {"a.sv", "b.sv", "a/a.svh", "b/b.svh", "dir c/d.svh"})
        self.assertEqual(
            self.rows("SELECT child,parent,line FROM listing ORDER BY rowid"),
            [
                ("other file.f", "design.f", 7),
                ("a.sv", "other file.f", 2),
                ("b.sv", "design.f", 10),
            ],
        )
        self.assertEqual(self.rows("SELECT v FROM meta WHERE k='defines_seen'"), [("EXTRA,ON",)])

    def test_continued_f_with_local_basis_and_diagnostics(self):
        lists = self.root / "lists"
        lists.mkdir()
        (lists / "inputs.f").write_text("-F \\\n more.f\n")
        (lists / "more.f").write_text(
            "../a.sv\nmissing.sv\n+incdir+missing\n-unknown ../b.sv\n-f invalid.f\n"
            '-o "broken\n../c.sv\n-D \\\n'
        )
        self.index(filelist=["lists/inputs.f"], paths="list")
        self.assertEqual(self.paths(), {"a.sv", "b.sv", "c.sv"})
        issues = self.rows("SELECT path,reason FROM issue")
        self.assertEqual({p for p, _ in issues}, {f"lists/more.f:{i}" for i in (2, 3, 4, 5, 6, 8)})
        self.assertTrue(any("unmodeled" in msg for _, msg in issues))
        self.assertTrue(any("continuation" in msg for _, msg in issues))

    def test_tight_and_spaced_continuations(self):
        for name in ("dir_a", "dir_b", "dir_c"):
            (self.root / name).mkdir()
        self.manifest.write_text(
            "+incdir+dir_a+ \\\n dir_b\n-Idir_b+dir_c -DA+B=1\n"
            "-timescale\\\n1ns/1ps\na.sv\\\n  b.sv\nc.sv\\"
        )
        self.assertEqual(self.index()["issues"], 1)
        self.assertEqual(self.paths(), {"a.sv", "b.sv", "c.sv"})
        self.assertEqual(self.rows("SELECT line FROM listing ORDER BY rowid"), [(6,), (7,), (8,)])
        self.assertEqual(self.rows("SELECT v FROM meta WHERE k='defines_seen'"), [("A,B",)])
        self.assertIn("continuation", self.rows("SELECT reason FROM issue")[0][0])

    def test_manual_and_managed_reject_bad_explicit_inputs_before_db_creation(self):
        (self.root / "inc").mkdir()
        for profile in (None, "managed"):
            for key, entry, option in [
                ("scripts", "scripst", "--scripts"),
                ("scripts", "a.sv", "--scripts"),
                ("scripts", "..", "--scripts"),
                ("incdir", "bad", "-I"),
                ("incdir", "a.sv", "-I"),
                ("incdir", "..", "-I"),
                ("filelist", "inc", "-f"),
                ("source", "bogus", "--source"),
            ]:
                with self.subTest(profile=profile, selection=entry, key=key):
                    with self.assertRaisesRegex(ValueError, option):
                        self.index(profile=profile, **{key: [entry]})
                    self.assertFalse(self.db.exists())

    def test_single_script_and_directory_retained_after_failed_refresh(self):
        (self.root / "run.rb").touch()
        (self.root / "tools").mkdir()
        (self.root / "tools" / "build.pl").touch()
        (self.root / "tools" / "not_a_script.sv").touch()
        inputs = dict(scripts=["run.rb", "tools"], incdir=["tools"])
        self.assertEqual(self.index(**inputs)["indexed"], 3)
        self.assertEqual(self.paths(), {"a.sv", "run.rb", "tools/build.pl"})
        before = self.db.read_bytes()
        (self.root / "run.rb").unlink()
        with self.assertRaisesRegex(ValueError, "--scripts"):
            self.index(**inputs)
        self.assertEqual(self.db.read_bytes(), before)
