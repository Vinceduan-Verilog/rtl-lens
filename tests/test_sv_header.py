"""Standalone tests for source facts from unexpanded SystemVerilog headers."""

import unittest

from lex_sv import tokenize
from rtl_scan import extract as rtl_facts
from sv_header import declarations
from uvm_scan import extract as uvm_facts


def scan(text):
    return list(declarations(*tokenize(text)))


class HeaderTests(unittest.TestCase):
    def test_aliases_struct_union_and_arrays(self):
        rows = scan("""typedef struct packed {
  bit [7:0] data;
  struct packed {logic a; logic b;} flags;
} hdr_t;
typedef union packed { hdr_t msg; logic[9:0] raw; } packet_t;
typedef bus_pkg::hdr_t matrix_t [ROWS][COLS];
typedef logic signed [W-1:0] vector_t [];
typedef node#(.W(f(1, 2))) node_t;
typedef class future;
localparam int AFTER = 9;
""")
        self.assertEqual(
            [r[1:4] for r in rows],
            [
                ("", "hdr_t", "struct"),
                ("", "packet_t", "union"),
                ("", "matrix_t", "bus_pkg::hdr_t"),
                ("", "vector_t", "logic"),
                ("", "node_t", "node#(.W(f(1,2)))"),
                ("", "future", "class"),
                ("", "AFTER", ""),
            ],
        )
        self.assertTrue(all(r[0] == "typedef" for r in rows[:-1]))
        self.assertEqual(rows[0][-2:], (1, 4))
        self.assertIn("flags", rows[0][4])
        self.assertIn("[ ROWS ] [ COLS ]", rows[2][4])

    def test_enum_members_and_physical_locations(self):
        rows = scan("""`ifndef TYPES_SVH
package automatic bus_pkg;
typedef enum logic[2:0] {
 IDLE = code(1, 2),
 WAITING,
 BEAT[3] = 2,
 LAST = {1'b1,
         2'b11}
} state_t;
enum {ON, OFF} power;
endpackage : bus_pkg
`endif
""")
        self.assertEqual(rows[0][:4], ("typedef", "bus_pkg", "state_t", "enum"))
        self.assertEqual(rows[0][-2:], (3, 9))
        self.assertEqual(
            rows[1:],
            [
                ("enum_member", "bus_pkg", "IDLE", "state_t", "code ( 1 , 2 )", 4, 4),
                ("enum_member", "bus_pkg", "WAITING", "state_t", "", 5, 5),
                ("enum_member", "bus_pkg", "BEAT", "state_t", "2", 6, 6),
                ("enum_member", "bus_pkg", "LAST", "state_t", "{ 1'b1 , 2'b11 }", 7, 8),
                ("enum_member", "bus_pkg", "ON", "", "", 10, 10),
                ("enum_member", "bus_pkg", "OFF", "", "", 10, 10),
            ],
        )

    def test_parameter_lists_and_unevaluated_expressions(self):
        rows = scan("""parameter type T=types::item_t,
  parameter int A [N] = '{f(1, 2),
                          g(3, 4)},
  B = $clog2(A[0] + 1),
  localparam C = `CONFIG(2,3), D = 8'hff;
localparam string TEXT = "typedef int F; parameter X = 1;,";
""")
        self.assertEqual([r[0] for r in rows], ["parameter"] * 3 + ["localparam"] * 3)
        self.assertEqual([r[2] for r in rows], ["T", "A", "B", "C", "D", "TEXT"])
        self.assertEqual(rows[1][4:], ("' { f ( 1 , 2 ) , g ( 3 , 4 ) }", 2, 3))
        self.assertEqual(rows[3][4], "`CONFIG ( 2 , 3 )")
        self.assertEqual(rows[4][4], "8'hff")

    def test_methods_prototypes_nested_scopes_and_no_duplicates(self):
        text = """module m #(parameter W=2); localparam P=1; endmodule
interface b; parameter R=3; endinterface
package p;
virtual class box #(type T = int, int W = 9);
  virtual interface b vif;
  pure virtual task callback();
  extern function int get();
  typedef logic [W-1:0] value_t;
  class nested;
    localparam INSIDE=1;
  endclass : nested
  virtual function void init();
    typedef logic wrong_t;
    localparam int HIDDEN = 99;
  endfunction
  localparam int AFTER = 4;
endclass
function int box::get(); localparam LEAK=1; return 1; endfunction
function automatic logic [7:0]
 crc(input int n);
  typedef logic hidden_t;
endfunction : crc
task push; localparam TMP=0; endtask
endpackage
function int identity(int x); return x; endfunction
task automatic flush(); endtask
"""
        tokens, lines = tokenize(text)
        rows = list(declarations(tokens, lines))
        self.assertEqual(
            [r[1:3] for r in rows],
            [
                ("box", "T"),
                ("box", "W"),
                ("box", "value_t"),
                ("nested", "INSIDE"),
                ("box", "AFTER"),
                ("p", "crc"),
                ("p", "push"),
                ("", "identity"),
                ("", "flush"),
            ],
        )
        self.assertEqual(
            rows[5], ("method", "p", "crc", "function", "automatic logic[7:0]", 19, 20)
        )
        self.assertEqual(rows[-1][:5], ("method", "", "flush", "task", "automatic"))
        other = {row[:3] for scanner in (rtl_facts, uvm_facts) for row in scanner(tokens, lines)}
        self.assertIn(("parameter", "m", "W"), other)
        self.assertIn(("method", "box", "get"), other)
        self.assertFalse(other.intersection(r[:3] for r in rows))

    def test_directives_keep_both_branches_and_never_expand(self):
        text = """`ifdef FAST
`ifdef ENABLE
localparam X = 4;
`endif
`elsif SLOW
typedef bit bit_t;
`else
`WRAP(typedef int HIDDEN;)
localparam Z = 5;
`endif
"""
        tokens, lines = tokenize(text)
        original = tokens[:], lines[:]
        rows = list(declarations(tokens, lines))
        self.assertEqual(original, (tokens, lines))
        self.assertEqual(
            [(r[2], r[5], r[6]) for r in rows], [("X", 3, 3), ("bit_t", 6, 6), ("Z", 9, 9)]
        )

    def test_macro_names_are_unknown_and_nested_types_are_qualified(self):
        rows = scan("""typedef logic [3:0] `TYPE_NAME;
localparam int `N=6, WIDTH=5;
typedef p::box#(int)::value_t val_t;
""")
        self.assertEqual(
            [r[2:4] for r in rows], [("WIDTH", ""), ("val_t", "p::box#(int)::value_t")]
        )

    def test_synthetic_prefix_and_incomplete_input(self):
        tokens, lines = tokenize(
            "package pkg;\nlocalparam A=1;\nfunction void unfinished(); localparam HIDDEN=1;"
        )
        physical = [-1 if n == 1 else 100 + n for n in lines]
        self.assertEqual(
            list(declarations(tokens, physical)),
            [
                ("localparam", "pkg", "A", "", "1", 102, 102),
                ("method", "pkg", "unfinished", "function", "void", 103, 103),
            ],
        )
        self.assertFalse(scan("typedef union packed { bit a; bit b; }"))
        self.assertFalse(scan("typedef struct packed { bit a;"))
        self.assertFalse(scan("begin : block typedef logic hidden_t; localparam A=1; end"))
        self.assertFalse(scan("initial fork localparam int HIDDEN=2; join_any"))

    def test_bounded_previews_and_long_lists(self):
        text = "typedef struct packed {" + "logic [7:0] a;" * 800 + "} big_t;\n"
        text += "localparam X = {" + ",".join(str(i) for i in range(2000)) + "};\n"
        text += "typedef enum {" + ",".join("M" + str(i) for i in range(3000)) + "} states_t;"
        rows = scan(text)
        self.assertEqual(len(rows), 3003)
        self.assertEqual(rows[-1][2], "M2999")
        for row in rows[:3]:
            self.assertLessEqual(len(row[4]), 280)
            self.assertTrue(row[4].endswith("..."))
