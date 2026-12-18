"""Keep the fast unit pass and chunked source facts aligned with token scanning."""

from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import lex_sv
import rtl_scan
import stream_sv
import uvm_scan


class SvDirectives(unittest.TestCase):
    def scan(self, text, mode="full", block=1, window=17, hard=1024):
        with TemporaryDirectory() as root:
            src = Path(root) / "check.sv"
            src.write_bytes(text.encode("utf8"))
            self.warnings = []
            with patch.multiple(stream_sv, BLOCK=block, WINDOW=window, HARD=hard):
                return list(stream_sv.extract(stream_sv.Blocks(src, self.warnings.append), mode))

    def compare(self, text, directives=()):
        tokens, lines = lex_sv.tokenize(text)
        expected = [
            (k, s, n, t, d, lines[a], lines[b])
            for scan in (rtl_scan.extract, uvm_scan.extract)
            for k, s, n, t, d, a, b in scan(tokens, lines)
        ]
        expected.extend(directives)
        for block in (1, 57, 8192):
            for mode, keep in (("full", None), ("map", stream_sv.KEEP), ("units", stream_sv.UNITS)):
                with self.subTest(block=block, mode=mode):
                    rows = self.scan(text, mode, block)
                    self.assertEqual(self.warnings, [])
                    self.assertEqual(
                        Counter(rows), Counter(r for r in expected if keep is None or r[0] in keep)
                    )
        return expected

    def test_virtual_interface_across_blocks_and_real_namesake(self):
        text = """class driver;
  virtual interface bus_if vif;
  typedef virtual
  /* comment spanning
     blocks */
  interface bus_if.master master_t;
endclass
extern module other();
interface class callbacks;
endclass
interface
automatic
bus_if;
endinterface
module other;
endmodule
"""
        rows = self.compare(text)
        self.assertEqual(
            [r for r in rows if r[0] in stream_sv.UNITS],
            [("interface", "", "bus_if", "", "", 11, 14), ("module", "", "other", "", "", 15, 16)],
        )
        rows = self.scan(
            "virtual\n" + "\n" * 5000 + "interface bus_if v;\nmodule real_m; endmodule", "units"
        )
        self.assertEqual([r[2] for r in rows], ["real_m"])
        self.assertFalse(self.warnings)

    def test_directives_and_port_bindings_are_disjoint(self):
        rows = self.compare("""bind
  $root.tb.g[2].dut
  pkg::check_t #(.N(width(3,4)))
  watch(.clk(clk), .q(q));
module checks;
  bind cpu : top.u0, top.u1
      check_t watch(.*), another(.rst);
  check_t watch(.q(q));
endmodule
bind cpu check_t watch(.*);
""")
        sites = [r for r in rows if r[0] == "bind_directive"]
        self.assertEqual(
            [(r[1:4], r[5:]) for r in sites],
            [
                (("", "$root.tb.g[2].dut", "pkg::check_t"), (1, 4)),
                (("checks", "cpu", "check_t"), (6, 7)),
                (("", "cpu", "check_t"), (10, 10)),
            ],
        )
        self.assertIn("another", sites[1][4])
        self.assertEqual(
            [r[1:4] for r in rows if r[0] in ("instance", "bind")],
            [("checks", "watch", "check_t"), ("checks", "watch", "q")],
        )

    def test_assertions_with_and_without_labels(self):
        rows = self.compare("""module fifo;
  assert
    property (@(posedge clk)
              req |=> ack) else $error("miss");
  has_ack: assert property (req |=> ack);
  initial begin
    quick: assert (ready);
    assert (done);
  end
  assume property (a);
  cover property (b);
  assign result = ready;
endmodule
""")
        facts = [r for r in rows if r[0] == "assertion"]
        self.assertEqual(
            [(r[1:4], r[5:]) for r in facts],
            [
                (("fifo", "", "property"), (2, 4)),
                (("fifo", "has_ack", "property"), (5, 5)),
                (("fifo", "quick", "immediate"), (7, 7)),
            ],
        )
        self.assertIn("req|=>ack", facts[0][4])
        self.assertEqual([r[2] for r in rows if r[0] == "driver"], ["result"])

    def test_fake_sites_and_macro_continuations(self):
        text = r"""`define WRAP \
  bind cpu bad u(); \
  assert property (bad);
module real_m;
  // bind dut fake u(); assert property (wrong);
  /* assert property (wrong); */
  initial $display("bind dut bad u(); assert property (wrong);");
  monitor u(.bind(x), .assert(y));
  bind missing();
  bind no_ports wrong name;
  bind dut good u(.*);
  assert property (right);
endmodule
""".replace("\n", "\r\n")
        rows = self.compare(
            text, [("define", "", "WRAP", "", "bind cpu bad u(); assert property (bad);", 1, 3)]
        )
        self.assertEqual([r[3] for r in rows if r[0] == "bind_directive"], ["good"])
        self.assertEqual([r[4] for r in rows if r[0] == "assertion"], ["right"])

    def test_oversized_directives_recover_at_statement_boundary(self):
        prefix = "bind cpu pre p();\n"
        for oversized in (
            "bind cpu : tb.u huge u(" + "x," * 120 + "z);",
            "check_it: assert property (" + "a && " * 120 + "b);",
        ):
            text = (
                "module m;\n"
                + prefix
                + oversized
                + "\nassert property (tail);\nbind cpu post p();\nendmodule\n"
            )
            tokens, _ = lex_sv.tokenize(prefix + oversized)
            for hard in (64, len(tokens) - 1):
                rows = self.scan(text, hard=hard, window=32)
                self.assertTrue(any("unsplittable" in w for w in self.warnings))
                self.assertEqual([r[3] for r in rows if r[0] == "bind_directive"], ["pre", "post"])
                self.assertEqual([r[4] for r in rows if r[0] == "assertion"], ["tail"])

    def test_long_but_splittable_directives(self):
        text = (
            "module m;\n" + "bind core chk i(\n" + ".a(x),\n" * 85 + ".*);\n"
            "assert property (\n" + "a &&\n" * 90 + "b);\nendmodule\n"
        )
        rows = self.compare(text)
        self.assertEqual([r[0] for r in rows], ["module", "bind_directive", "assertion"])
        self.assertLessEqual(len(rows[1][4]), 280)
        self.assertLessEqual(len(rows[2][4]), 240)


if __name__ == "__main__":
    unittest.main()
