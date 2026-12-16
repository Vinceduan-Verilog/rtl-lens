import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from uvm_hint import HEAD_BYTES, SV_MAX_BYTES, V_MAX_BYTES, likely


class HintTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def probe(self, data, name="sample.sv"):
        path = self.root / name
        if isinstance(data, str):
            data = data.encode("utf-8")
        path.write_bytes(data)
        return likely(path, len(data))

    def test_class_and_verification_hints(self):
        for source in (
            "class my_test extends company_test; endclass",
            "virtual class /* multiline\n */ C #(type D=logic) extends pkg::Base;",
            "uvm_phase phase;",
            "import uvm_pkg::*;",
            "\x60uvm_do_on(tx, seqr)",
            '\x60include "uvm_macros.svh"',
            '\x60include /* OK */ "vendor/uvm_macros.svh"',
            '\x60include "vendor\\uvm_macros.svh"',
            "p[i].mon.ap /* gap */ . connect (sb.in);",
            'obj = T # (A,B) :: type_id :: create("x");',
            'config_db #(int)::set(this, "", "x", value);',
            "function void env#(T)::build_phase(input P p);",
            'initial run_test ("t");',
            "start_item(req);",
            "covergroup counts; endgroup",
            "interface pins; clocking cb @(posedge clk); endclocking endinterface",
        ):
            with self.subTest(source=source):
                self.assertTrue(self.probe(source))

    def test_false_positive_guards(self):
        for source in (
            "module m; // import uvm_pkg::*;\r\nendmodule",
            "/* class A;\n`uvm_info\n ap.connect(x) */ module m; endmodule",
            "/* unterminated class Foo extends uvm_env;",
            '"unfinished class Foo extends uvm_env;\\',
            'initial $display("a \\"class Fake\\" uvm_pkg::*");',
            'initial $display("uvm_macros.svh");',
            'string header = "\x60include \\"uvm_macros.svh\\"";',
            "u i(.connect(data), .run_test(go), .write(w));",
            "module my_uvm_wrapper(input logic class_valid); endmodule",
            "interface plain_if; logic ready; endinterface",
            "module m; wire \\class.uvm_reset ; endmodule",
            "module m; logic signed class_count; endmodule",
            b"uvm_error\x00binary",
            b"",
        ):
            with self.subTest(source=source):
                self.assertFalse(self.probe(source))

    def test_extension_and_encoding(self):
        for ext in (".sv", ".SVH", ".svi", ".vh", ".V"):
            with self.subTest(ext=ext):
                self.assertTrue(
                    self.probe(b"\xef\xbb\xbf// \xff\r\nclass Test;", "mixed case" + ext)
                )
        self.assertFalse(self.probe("class Test;", "ignored.rb"))
        self.assertFalse(likely(self.root / "missing.sv", 16))

    def test_prefix_only(self):
        marker = b"class Example;"
        self.assertTrue(self.probe(marker + b" " * HEAD_BYTES))
        self.assertFalse(self.probe(b" " * HEAD_BYTES + marker))
        self.assertFalse(self.probe(b"/*" + b" " * (HEAD_BYTES - 30) + marker + b" " * 100 + b"*/"))

    def test_read_cap_and_size_limits(self):
        class Probe(io.BytesIO):
            reads = []

            def read(self, n=-1):
                self.reads.append(n)
                return super().read(n)

        with patch.object(Path, "open", side_effect=lambda *a, **kw: Probe(b"uvm_pkg::x")) as op:
            for ext, limit in ((".v", V_MAX_BYTES), (".sv", SV_MAX_BYTES)):
                path = self.root / ("large" + ext)
                self.assertFalse(likely(path, limit + 1))
                self.assertFalse(likely(path, 0))
                op.assert_not_called()
                self.assertTrue(likely(path, limit))
                self.assertEqual(op.call_count, 1)
                op.reset_mock()
        self.assertEqual(Probe.reads, [HEAD_BYTES, HEAD_BYTES])

    def test_example(self):
        root = Path(__file__).resolve().parents[1] / "example"
        paths = [root / p for p in ("tb/stream_pkg.sv", "rtl/byte_stage.sv", "rtl/stream_top.sv")]
        self.assertEqual([likely(p, p.stat().st_size) for p in paths], [True, False, False])
