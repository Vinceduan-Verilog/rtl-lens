import unittest

from lex_sv import tokenize
from rtl_scan import extract


class RtlScanTests(unittest.TestCase):
    def scan(self, src):
        tokens, lines = tokenize(src)
        result = []
        for k, scope, name, target, detail, i, j in extract(tokens, lines):
            self.assertTrue(0 <= i <= j < len(tokens))
            result.append((k, scope, name, target, detail, lines[i], lines[j]))
        return result

    def test_modules_and_ports(self):
        facts = self.scan("""package my_pkg; parameter int W = 8; endpackage
interface bus (input clk); endinterface
module automatic top import my_pkg::*; #(parameter D=2)
    (input logic [W-1:0] d [D], a, output q, ref bit b);
    function logic f(input tmp); return tmp; endfunction
endmodule
module legacy(d,q); input [7:0] d; output q; endmodule""")
        self.assertEqual(
            [r[1:4] for r in facts if r[0] == "port"],
            [
                ("bus", "clk", "input"),
                ("top", "d", "input"),
                ("top", "a", "input"),
                ("top", "q", "output"),
                ("top", "b", "ref"),
                ("legacy", "d", "input"),
                ("legacy", "q", "output"),
            ],
        )
        self.assertIn(("module", "", "top", "", "", 3, 6), facts)
        self.assertIn(("interface", "", "bus", "", "", 2, 2), facts)
        self.assertIn(("package", "", "my_pkg", "", "", 1, 1), facts)

    def test_parameterized_instances_and_generate(self):
        facts = self.scan("""module top;
generate for(genvar p=0; p<N; p++) begin : ports
  if (p==0) begin : a
    foo #(.W(f(W,2)), .D(3))
      u (.data({x[p],y}), .rst_n, .o(),
         .s(x[p +: 2]), .*);
  end else begin : b
    bar u(x[p],,y), v(.q);
  end
end endgenerate
endmodule""")
        instances = [r[2:5] for r in facts if r[0] == "instance"]
        self.assertEqual(
            instances,
            [
                ("u", "foo", "ports.a #(.W(f(W,2)),.D(3))"),
                ("u", "bar", "ports.b"),
                ("v", "bar", "ports.b"),
            ],
        )
        bindings = [r[3:5] for r in facts if r[0] == "bind"]
        self.assertEqual(
            bindings,
            [
                ("data", "{x[p],y}"),
                ("rst_n", "rst_n"),
                ("o", ""),
                ("s", "x[p+:2]"),
                ("*", "*"),
                ("#0", "x[p]"),
                ("#1", ""),
                ("#2", "y"),
                ("q", "q"),
            ],
        )
        self.assertEqual([r[2] for r in facts if r[0] == "generate"], ["ports", "a", "b"])

    def test_guard_and_driver(self):
        facts = self.scan("""module dut;
wire good = x <= y, bad = !good;
assign {sum, carry} = a + b;
always_ff @(posedge clk or negedge rst_n) begin : step
  if (!rst_n) q <= '0;
  else if (count <= limit)
     q[sel].field <= data[sel];
end
always_comb begin
  for (int k=0; k<=N; k++) begin : logic_block
    unique case (state)
      IDLE, PAUSE: val[k] = 0;
      default: val[k] = data[k];
    endcase
  end
end
initial #1 done = 0;
always @(*) if (a <= b) z = 1;
endmodule""")
        drivers = [r[2:4] for r in facts if r[0] == "driver"]
        self.assertEqual(
            drivers,
            [
                ("good", "assign"),
                ("bad", "assign"),
                ("sum", "assign"),
                ("carry", "assign"),
                ("q", "always_ff"),
                ("q", "always_ff"),
                ("val", "always_comb"),
                ("val", "always_comb"),
                ("done", "initial"),
                ("z", "always"),
            ],
        )
        self.assertIn(("guard", "dut", "q", "if", "count <= limit", 7, 7), facts)
        self.assertIn(("guard", "dut", "q", "else", "!( ! rst_n )", 7, 7), facts)
        self.assertIn(("guard", "dut", "val", "case", "state : IDLE , PAUSE", 12, 12), facts)
        self.assertNotIn("instance", {r[0] for r in facts})

    def test_skips_comments_macros_and_attributes(self):
        facts = self.scan("""module m;
// foo u1(.a);
`ifdef DEBUG
(* keep = "true" *) wire [3:0] data [N] = init;
`endif
/* if (bad) ok <= 1; */
assign a = b ? f(x, y) : '0, c = "x, = //";
endmodule""")
        self.assertEqual([r[2] for r in facts if r[0] == "driver"], ["data", "a", "c"])

    def test_incomplete_source(self):
        self.scan("module x(); if (p) begin : g always @(posedge clk) begin if (")
        self.scan("module m; always_comb " + ("if (x) " * 1500) + "data=2; endmodule")

    def test_directives_and_original_line_numbers(self):
        facts = self.scan("""`define PRIMARY 3
module m;
`include "my_inc.svh"
`define FOO(n) assign fake = n; \\
    assign also_fake = n;
assign real_o = `FOO(x);
foo u(
`ifdef SEL
    .a(x),
`endif
    .b(y));
`ASSERT(check_name, x <= y)
assign next_o = `PRIMARY;
endmodule""")
        self.assertEqual([r[2] for r in facts if r[0] == "driver"], ["real_o", "next_o"])
        self.assertIn(("driver", "m", "real_o", "assign", "`FOO ( x )", 6, 6), facts)
        self.assertIn(("bind", "m", "u", "a", "x", 9, 9), facts)
        self.assertIn(("bind", "m", "u", "b", "y", 11, 11), facts)
        self.assertIn(("module", "", "m", "", "", 2, 14), facts)

    def test_legacy_edge_and_level_sensitivity(self):
        facts = self.scan("""module d(q, clk, a, data);
(* preserve *) output reg q;
input clk, a;
input [7:0] data;
always @(posedge clk or negedge a)
    if (!a) q <= 0; else q <= data[0];
always @(a or data) if (a) x = data;
always @* y = data;
endmodule""")
        self.assertEqual(
            [r[2:4] for r in facts if r[0] == "port"],
            [("q", "output"), ("clk", "input"), ("a", "input"), ("data", "input")],
        )
        self.assertEqual(
            [r[2:4] for r in facts if r[0] == "driver"],
            [("q", "always"), ("q", "always"), ("x", "always"), ("y", "always")],
        )
        self.assertEqual(
            [(r[2], r[4]) for r in facts if r[3] == "event"],
            [("q", "posedge clk or negedge a")] * 2,
        )

    def test_deep_edge_block(self):
        facts = self.scan(
            "module d; always @(negedge clk) " + ("if (x) " * 12) + "q <= d; endmodule"
        )
        self.assertIn(("guard", "d", "q", "event", "negedge clk", 1, 1), facts)
        self.assertEqual(sum(r[0] == "guard" and r[3] != "event" for r in facts), 8)

    def test_sva_labels_blocks_and_recovery(self):
        facts = self.scan("""module d;
property a; @(posedge clk) valid |-> ready; endproperty : a
p: assert property (a);
foo u(.a);
always_comb begin
  ok: assert (x <= y) else begin $error("bad"); end
  should_survive = x;
end
assert property (a) else $error("bad");
assign out = should_survive;
endmodule""")
        self.assertIn(("instance", "d", "u", "foo", "", 4, 4), facts)
        self.assertEqual(
            [r[2:4] for r in facts if r[0] == "driver"],
            [("should_survive", "always_comb"), ("out", "assign")],
        )

    def test_recover_next_unit_and_statement(self):
        facts = self.scan("""module d;
wire broken = f(x,
assign ok = x;
endmodule
module valid;
wire q = x;
endmodule""")
        self.assertIn(("driver", "d", "ok", "assign", "x", 3, 3), facts)
        self.assertIn(("driver", "valid", "q", "assign", "x", 6, 6), facts)

    def test_legacy_call_without_lines(self):
        tokens, _ = tokenize("`define W 8\nmodule m; assign q = 0; endmodule")
        self.assertEqual([r[2] for r in extract(tokens) if r[0] == "driver"], ["q"])


if __name__ == "__main__":
    unittest.main()
