"""Line-level checks for conservative unsigned status comparisons."""

import unittest

from fault_width import local_width, port_width, whole_write


class FaultWidth(unittest.TestCase):
    def test_ansi_output_type_and_comma_list(self):
        source = (
            "module example(input logic clk, output logic [3:0] code, copy, "
            "output wire bit unsigned [4:9] detail, output reg flag);"
        )
        self.assertEqual(port_width("code", source, 7), 4)
        self.assertEqual(port_width("copy", source, 7), 4)
        self.assertEqual(port_width("detail", source, 7), 6)
        self.assertEqual(port_width("flag", source, 7), 1)
        self.assertIsNone(port_width("clk", source, 7))
        self.assertEqual(port_width("q", "output wire a, q, // lane", 3), 1)
        self.assertEqual(port_width("q", "output bit [2:2] q);", 4), 1)

    def test_uncertain_port_type_does_not_default_to_scalar(self):
        for source in (
            "input logic q,",
            "output q,",
            "output logic signed [3:0] q,",
            "output wire [N-1:0] q,",
            "output logic [-1:0] q,",
            "output logic [7:0][3:0] q,",
            "output logic q [0:2],",
            "output logic q = 0,",
            "output status_t q,",
            "output logic q, output bit q,",
            "output logic x, input q,",
            "output logic x, output reg signed q,",
            "output logic [7:0]\nq,",
            "output logic q;",
            "task update(output logic q);",
            "output logic signed q); function f(output logic q);",
            "/* output logic q, */",
            "output logic q, */",
            "// output logic q,",
            "output logic `RANGE q,",
            "a" * 5000 + ", output logic q,",
        ):
            with self.subTest(source=source[:80]):
                self.assertIsNone(port_width("q", source, 2))

    def test_localparam_type_includes_later_declarators(self):
        source = "localparam logic [3:0] A = 8'h11, B = 8'h12, C = 8'h13;"
        for name in ("A", "B", "C"):
            self.assertEqual(local_width(name, source), 4)
        self.assertEqual(local_width("A", "localparam bit A = 1;"), 1)
        self.assertEqual(
            local_width("C", "localparam logic [7:0] A = 1, // comment\n B = 2,\n C = 3,"), 8
        )
        self.assertEqual(local_width("C", "localparam logic A=1; localparam reg [2:1] C=2;"), 2)

    def test_localparam_unknowns(self):
        for source in (
            "localparam A = 8'd11;",
            "localparam int A = 3;",
            "localparam logic signed A = '0;",
            "localparam logic [W:0] A = 2;",
            "localparam logic [1:0] A [7:0] = 2;",
            "localparam logic [1:0] B = 1; A = 2;",
            "localparam logic B = 0, localparam A = 1;",
            "localparam logic B = f(x, A), C=1;",
            "localparam logic B = 0; // localparam logic A=1;",
            "parameter logic A=1;",
        ):
            with self.subTest(source=source):
                self.assertIsNone(local_width("A", source))

    def test_plain_assignment_matches_exact_rhs_and_statement_boundary(self):
        row = {"name": "q", "line": 4, "end": 4, "detail": "K"}
        for source in (
            "q <= K;",
            "assign q = K;",
            "always_ff @(posedge clk) if (q == 0) q <= K; // q <= K;",
            "if (test) q <= A; else q <= K;",
            "other <= K; q <= K;",
            "default: q /* code */ <= K;",
            "if (active) begin q <= K; end",
        ):
            with self.subTest(source=source):
                self.assertTrue(whole_write("q", row, source))
        expr = {"line": 1, "end": 1, "detail": "bad || ( a && b )"}
        self.assertTrue(whole_write("q", expr, "assign q=bad||(a&&b);"))

    def test_unknown_lvalue_or_ambiguous_location(self):
        row = {"name": "q", "line": 4, "end": 4, "detail": "K"}
        for source in (
            "q[0] <= K;",
            "q[1+:2] <= K;",
            "obj.q <= K;",
            "pkg::q = K;",
            "q.field = K;",
            "{q, other} = K;",
            "q += K;",
            "q <= K + 1;",
            "q <= OTHER;",
            "q <= K",
            "q <=\nK;",
            "q <= K; q <= K;",
            "q[0] <= K; q <= K;",
            "{q, other} = K; q = K;",
            "assign q[0]=K, x=J; assign q=K;",
            "q=K; q[0]=K",
            "x = q <= K;",
            "x = flag ? 0 : q <= K;",
            "// q <= K;",
            "/* q <= K; */",
            "q <= K; */",
            '$display("q <= K;");',
            "`WRITE q <= K;",
        ):
            with self.subTest(source=source):
                self.assertFalse(whole_write("q", row, source))
        for change in ({"end": 5}, {"name": "other"}, {"detail": "K..."}, {"detail": ""}):
            self.assertFalse(whole_write("q", {**row, **change}, "q <= K;"))
