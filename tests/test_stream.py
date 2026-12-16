"""Stress the same boundaries on tiny windows, with fast deterministic checks."""

import collections
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import sqlite3
import subprocess
import sys

from navigate import Reader
import catalog
import stream_sv


class StreamTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "top.v"
        self.warn = []
        self.params = patch.multiple(stream_sv, BLOCK=93, WINDOW=47, HARD=700)
        self.params.start()
        self.addCleanup(self.params.stop)

    def parse(self, src, mode="full"):
        self.path.write_bytes(src.encode("utf8"))
        stream = stream_sv.Blocks(self.path, self.warn.append)
        out = list(stream_sv.extract(stream, mode))
        self.assertEqual(stream.lines, len(src.splitlines()))
        return out

    def same(self, src):
        expected = list(catalog.emit(src, "sv"))
        actual = self.parse(src)
        self.assertEqual(self.warn, [])
        self.assertEqual(collections.Counter(expected), collections.Counter(actual))

    def test_comment_across_chunks_and_crlf(self):
        s = "module top(input a,output q);\r\n/*" + "中文 module fake; endmodule\r\n" * 30
        s += "*/ assign q=a;\r\nendmodule\r\nmodule next_top;\r\nendmodule"
        self.same(s)
        self.assertEqual([x[2] for x in self.parse(s, "units")], ["top", "next_top"])

    def test_many_always(self):
        self.same(
            "module top;\n"
            + "".join(
                "always @(posedge c) begin\n if (en) q%d<=d; else q%d<=0;\nend\n" % (i, i)
                for i in range(220)
            )
            + "endmodule\n"
        )

    def test_instance_context_and_multiline(self):
        self.same(
            "module top;\n"
            + "".join(
                "leaf #(.W(8)) u%d(\n.a(n%d),\n.q(n%d));\n" % (i, i, i + 1) for i in range(230)
            )
            + "endmodule\n"
        )

    def test_long_single_process(self):
        self.same(
            "module top;\nwire pre=v;\nalways @(posedge clk) begin : ff\n"
            + "".join("if (en) q%d<=d;\n" % i for i in range(500))
            + "end\nassign last=q499;\nendmodule\n"
        )

    def test_long_case(self):
        self.same(
            "module top;\nwire pre=v;\nalways_comb begin\ncase(sel)\n"
            + "".join("%d: q=d%d;\n" % (i, i) for i in range(500))
            + "default: q=0;\nendcase\nend\nendmodule\n"
        )

    def test_long_generate(self):
        self.same(
            "module top;\ngenerate for(genvar i=0;i<3;i++) begin : arr\n"
            + "".join("leaf u%d(.d(x[i]),.q(n%d));\n" % (i, i) for i in range(260))
            + "end endgenerate\nendmodule\n"
        )

    def test_loud_incomplete_region(self):
        rows = self.parse(
            "module m;\nassign longexpr=" + "a+" * 400 + "a;\nassign tail=b;\nendmodule\n"
        )
        self.assertTrue(any("unsplittable" in s for s in self.warn))
        self.assertEqual([r[2] for r in rows if r[0] == "driver"], ["tail"])

    def test_dynamic_macro_and_fake_modules(self):
        rows = self.parse(
            "`define X \\\n module not_real; endmodule\n"
            '// module ignored;\nmodule real_top;\ninitial $display("endmodule");\nendmodule\n',
            "units",
        )
        self.assertEqual([(r[2], r[5], r[6]) for r in rows], [("real_top", 4, 6)])

    def test_tier_and_checkpoint(self):
        (self.root / "child.v").write_text(
            "module child(input a,output q); assign q=a; endmodule\n"
        )
        self.path.write_text("module top;\nchild u(.a(a),.q(out));\nendmodule\n")
        db = self.root / "demo.db"
        cmd = [
            sys.executable,
            "-B",
            str(Path(catalog.__file__).with_name("lens.py")),
            "index",
            "--mode",
            "units",
            "--root",
            str(self.root),
            "--db",
            str(db),
            "--checkpoint",
            "1",
        ]

        def build(*args):
            return subprocess.check_output(cmd + list(args), text=True, stderr=subprocess.PIPE)

        build()
        r = Reader(db)
        self.addCleanup(r.db.close)
        self.assertTrue(r.signal("top", "out")["notes"])
        self.assertIn("reused=1", build("--structure", "top.v"))
        self.assertEqual(r.hierarchy("top", grouped=True)["edges"][0]["source_sites"], 1)
        self.assertIn("reused=0", build("--detail", "*.v"))
        self.assertEqual(r.signal("top", "out")["steps"][1]["detail"], "a")
        self.assertIn("reused=2", build("--detail", "*.v"))
        with sqlite3.connect(str(db)) as writer:
            writer.execute("UPDATE meta SET v='building' WHERE k='state'")
        writer.close()
        with self.assertRaises(ValueError):
            r.query("overview", {})
        self.assertIn("reused=2", build("--detail", "*.v"))
        self.assertEqual(r.query("overview", {})["state"], "ready")

    def test_random_access_tail(self):
        data = "module top;\r\n" + "// note αβγ\r\n" * 96000 + "assign q = v;\r\nendmodule\r\n"
        self.path.write_bytes(data.encode("utf8"))
        db = self.root / "seek.db"
        cmd = [
            sys.executable,
            "-B",
            str(Path(catalog.__file__).with_name("lens.py")),
            "index",
            "--mode",
            "units",
            "--root",
            str(self.root),
            "--db",
            str(db),
        ]
        subprocess.check_output(cmd)
        r = Reader(db)
        self.addCleanup(r.db.close)
        self.assertGreater(r.db.execute("SELECT max(pos) FROM loc").fetchone()[0], 1000000)
        self.assertIn("96002  assign q = v;", r.snippet("top.v", 96002, context=1)["text"])
