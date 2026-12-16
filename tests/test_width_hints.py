"""Standalone source windows with no index or source tree."""

import json
import unittest

from width_hints import analyze


class WidthHints(unittest.TestCase):
    def test_one_continuous_intermediate(self):
        for prefix in ("wire [11:0]", "assign", "wire"):
            with self.subTest(prefix=prefix):
                h = analyze(
                    {
                        3: "wire [63:0] sample_bus;",
                        4: f"{prefix} piece =",
                        5: "    sample_bus[19:8];",
                        6: "// This comment contains a dummy assignment to piece.",
                        7: "assign channel = piece",
                        8: "    >> (index * 8);",
                    }
                )
                self.assertEqual((h["line"], h["shift_line"]), (5, 8))
                self.assertEqual(
                    (h["source"], h["via"], h["target"]), ("sample_bus", "piece", "channel")
                )
                self.assertEqual(h["slice_bits"], 12)
                self.assertEqual(h["shift_bits_per_unit"], 8)
                self.assertIn("connectivity", h["check"])
                self.assertLessEqual(len(json.dumps(h).encode()), 1700)

    def test_one_hop_exclusions(self):
        first = "wire [7:0] part = sample_in[7:0];"
        second = "assign channel = part >> pos;"
        for rows in [
            {1: first, 3: second},
            {1: first, 2: "clipped…", 3: second},
            {1: second, 2: first},
            {1: first, 2: "endmodule module m;", 3: second},
            {1: first, 2: "assign alias_net = part;", 3: "assign channel = alias_net >> pos;"},
            {1: "logic [7:0] part = sample_in[7:0];", 2: second},
            {1: "always_ff @(posedge clk) part <= sample_in[7:0];", 2: second},
            {1: "assign part = valid ? sample_in[7:0] : '0;", 2: second},
            {1: first, 2: "always_comb channel = part >> pos;"},
            {1: first, 2: "if (en) assign channel = part >> pos;"},
            {1: first, 2: "assign channel = en ? part >> pos : '0;"},
            {1: first, 2: "assign channel = part << pos;"},
            {1: first, 2: "assign channel = part >> 0;"},
            {1: "wire [7:0] sample_in;", 2: first, 3: second},
            {1: "reg [7:0] part; assign part = sample_in[7:0];", 2: second},
            {1: "if (en) begin wire v;", 2: first, 3: second, 4: "end"},
            {1: first, 2: "always_comb value = a;", 3: second},
            {1: first, 2: second, 3: "assign part = value;"},
            {1: first, 2: second, 3: "assign part = value"},
            {1: first, 2: second, 3: "assign channel[0] = 1'b1;"},
            {1: first, 2: second, 10: "part <= '0;"},
            {1: first, 2: second, 3: "assign {v, part} = backup;"},
        ]:
            with self.subTest(rows=rows):
                self.assertEqual(analyze(rows), {})

    def test_direct_slice_has_priority(self):
        h = analyze(
            {
                1: "assign lane = packet[7:0];",
                2: "assign x = lane >> (k*8);",
                3: "assign y = packet[15:0] >> k;",
            }
        )
        self.assertEqual(h["line"], 3)
        self.assertNotIn("via", h)
        self.assertNotIn("shift_line", h)

    def test_offset_and_direction(self):
        for select, width in [
            ("15:0", 16),
            ("35:12", 24),
            ("3:67", 65),
            ("5:-2", 8),
            ("ptr+:40", 40),
            ("ptr-:11", 11),
        ]:
            with self.subTest(select=select):
                h = analyze({31: f"assign ch = word[{select}] >> offset;"})
                self.assertEqual(h["kind"], "slice_before_right_shift")
                self.assertEqual(h["line"], 31)
                self.assertEqual(h["slice"], f"[{select}]")
                self.assertEqual(h["slice_bits"], width)
                self.assertEqual(h.get("slice_bytes"), None if width % 8 else width // 8)
                self.assertNotIn("shift_bits_per_unit", h)
                self.assertIn("slice LSB", h["check"])

    def test_related_windows_and_variable_count_width(self):
        rows = {
            1: "logic [95:0] series;",
            2: "wire [STEP_W-1:0] skip = (pos < stop) ? pos : stop;",
            7: "wire [6:0] span = pos - stop;",
            10: "wire [MAX-1:0] suffix =",
            11: "  (series /* bits */ [39:8])",
            12: "  >> {skip, 3'b0};",
            90: "if (load) series <= {head, suffix};",
        }
        h = analyze(rows)
        self.assertEqual(h, analyze(dict(reversed(list(rows.items())))))
        self.assertEqual((h["source"], h["target"], h["line"]), ("series", "suffix", 11))
        self.assertEqual(h["shift"], "{skip,3'b0}")
        self.assertEqual(h["shift_bits_per_unit"], 8)
        self.assertEqual([r["line"] for r in h["related"]], [2, 90, 7])
        src, dest, count = h["declarations"]
        self.assertEqual(src["bits"], 96)
        self.assertEqual(dest["range"], "[MAX-1:0]")
        self.assertEqual(count["range"], "[STEP_W-1:0]")
        self.assertNotIn("bits", count)

    def test_byte_scale_is_conditional(self):
        for shift in ("n*8", "8*n", "(n<<3)", "{n,3'd0}", "({n,3'b000})", "{n[3:0],3'b0}"):
            with self.subTest(shift=shift):
                h = analyze({3: f"y = x[0+:N] >> {shift};"})
                self.assertEqual(h["shift_bits_per_unit"], 8)
                self.assertNotIn("slice_bits", h)
        for shift in ("n*7", "{n,3'b001}", "{n,4'b0}", "(n<<4)", "31"):
            with self.subTest(shift=shift):
                h = analyze({3: f"y = x[7:0] >> {shift};"})
                self.assertEqual(h["shift"], shift)
                self.assertNotIn("shift_bits_per_unit", h)

    def test_declarations_count_and_nearby_subtraction(self):
        h = analyze(
            {
                8: "input logic [3:0] amount;",
                19: "wire [9:0] rem = size - amount;",
                20: "always_ff @(posedge clk) part <= ((blob[23:0]) >>> (amount * 8));",
            }
        )
        self.assertEqual(h["operator"], ">>>")
        self.assertEqual(h["declarations"][0]["bits"], 4)
        self.assertEqual(h["related"][0]["role"], "nearby subtraction")
        self.assertIn("textual clues", h["check"])

    def test_same_name_in_adjacent_units(self):
        for other, local in ((31, 15), (15, 31)):
            rows = {
                1: f"module a(input [{other}:0] x);",
                2: "endmodule",
                3: f"module b(input [{local}:0] y,x);",
                4: "assign q = x[15:0] >> n;",
                5: "endmodule",
            }
            h = analyze(rows)
            if local == 15:
                self.assertEqual(h, {})
            else:
                self.assertEqual(h["line"], 4)
                self.assertEqual(
                    h["declarations"], [{"line": 3, "name": "x", "range": "[31:0]", "bits": 32}]
                )

    def test_gaps_and_unit_boundaries(self):
        for edge in (
            "module b;",
            "endmodule",
            "interface bus;",
            "endinterface",
            "program p;",
            "endprogram",
            "package pkg;",
            "endpackage",
        ):
            with self.subTest(edge=edge):
                rows = {
                    1: "logic [7:0] source;",
                    2: "wire [2:0] n = other;",
                    3: "wire [3:0] remaining = num - n;",
                    5: edge,
                    7: "wire [15:0] q = source[7:0] >> (n*8);",
                    9: "endmodule module c; logic [31:0] source;",
                    10: "assign source = {high, q};",
                }
                h = analyze(dict(reversed(list(rows.items()))))
                self.assertEqual(h["line"], 7)
                self.assertEqual([d["name"] for d in h["declarations"]], ["q"])
                self.assertNotIn("related", h)

    def test_nested_scope_and_parameterized_ports(self):
        rows = {
            1: "module sample #(parameter N=4) (input logic [47:0] a,",
            2: "  b, c, input [N-1:0] n, output [11:0] d);",
            3: "function automatic int f(input logic [11:0] c);",
            4: "  n = 2; f = c[11:0] >> n;",
            5: "endfunction",
            6: '/* endmodule */ string tag = "module task;";',
            8: "assign d = c[11:0] >> n;",
            9: "endmodule",
        }
        h = analyze(rows)
        self.assertEqual(h["line"], 8)
        self.assertEqual(
            [(d["name"], d["line"], d["range"]) for d in h["declarations"]],
            [("c", 2, "[47:0]"), ("d", 2, "[11:0]"), ("n", 2, "[N-1:0]")],
        )
        self.assertNotIn("related", h)

    def test_typed_list_stops_at_port_change(self):
        h = analyze(
            {
                1: "module m(input [7:0] a, b, input c, output d);",
                2: "assign d = c[7:0] >> n;",
                3: "endmodule",
            }
        )
        self.assertNotIn("declarations", h)
        self.assertEqual(h["line"], 2)
        self.assertEqual(analyze({1: "logic [15:0] a,b,c; q = c[15:0] >> n;"}), {})

    def test_qualified_names_are_not_local_uses(self):
        h = analyze(
            {
                1: "wire [2:0] n = idx;",
                2: "wire [5:0] q = packet[5:0] >> n;",
                3: "wire [9:0] other = bus.q;",
                4: "assign diff = settings::idx - k;",
                5: "assign hit = settings::q;",
                6: "assign actual = q;",
            }
        )
        self.assertEqual([item["line"] for item in h["related"]], [1, 6])

    def test_quiet_cases(self):
        for line in [
            "assign q = x >> k;",
            "assign q = (x >> k)[15:0];",
            "assign q = x[4] >> k;",
            "assign q = x[15:0] << k;",
            "assign q = x[15:0] >> 5'd0;",
            "q = x[15:0] >> k << 3;",
            "logic [15:0] x; assign q = x[15:0] >> k;",
            "wire [B-1:0] x; assign q = x[B-1:0] >> k;",
            "assign q = x[15:0] >> k",
            "q = x[15:0] >> k;…",
            "if (q <= x[15:0] >> k) r = 1;",
            "if (a + q <= x[15:0] >> k) r = 1;",
            "assign q = size - 4;",
            "// 跳过 x = y[15:0] >> k;",
            "/* q = x[15:0] >> k;",
            'string message = "中文 q = x[15:0] >> k;";',
            'string message = "q = x[15:0] >> k;',
            r'$display("quoted \" q = x[15:0] >> k;");',
            "输入队列为空，暂时没有可用数据。",
        ]:
            with self.subTest(line=line):
                self.assertEqual(analyze({1: line}), {})

    def test_partial_windows(self):
        self.assertEqual(analyze({1: "d = vec[8:1]", 3: ">> n;"}), {})
        self.assertEqual(analyze({1: "/*", 2: "d = vec[8:1] >> n;", 3: "*/"}), {})
        h = analyze({7: "d = vec[8:1] >> n;", 8: "*/ q = wave[MSB:LSB] >> z;"})
        self.assertEqual(h["line"], 8)
        self.assertNotIn("slice_bits", h)

    def test_nested_and_incomplete_expressions(self):
        wrapped = "(" * 20 + "word[15:2]" + ")" * 20
        h = analyze({2: f"q = (({wrapped} >> (step + (skip*8))));"})
        self.assertEqual(h["shift"], "(step+(skip*8))")
        self.assertNotIn("shift_bits_per_unit", h)
        for fragment in [
            "wire [",
            "logic [3:0]",
            "input signed [W-1:",
            "wire [31:0] word?",
            "logic [(5:0] word",
            "q = (word[5:2]) >>",
            "q = word[5:2] >> {n,3'b0)",
            "q = word[5:2] >> n unused",
            "q = word[5:2] >> (n))",
            "q = word[5:2] >> ()",
            "q = word[5:2] >> n +",
            "q = word[0 +: 0] >> 1",
            "q = word[5:2] >> " + "n" * 81,
            "q = word[" + "9" * 10000 + ":0] >> 1",
            "q = " + "(" * 500 + "word[5:2]" + ")" * 500 + " >> 1",
        ]:
            with self.subTest(fragment=fragment[:80]):
                self.assertEqual(analyze({1: fragment + ";"}), {})
                h = analyze({1: fragment + ";", 9: "q = word[5:2] >> n;"})
                self.assertEqual(h["line"], 9)
                self.assertNotIn("declarations", h)

    def test_multiline_strings_and_range_evidence(self):
        h = analyze(
            {
                1: 'string s = "escaped \\',
                2: 'q = word[3:0] >> n;";',
                3: "/* comment",
                4: "x = y[0+:4] >> 1;",
                5: "*/ localparam integer SIZE = big ? 48 : 24;",
                6: "logic [SIZE-1:0] word;",
                7: "q = word[23:0] >> amt;",
            }
        )
        self.assertEqual(h["line"], 7)
        self.assertEqual(h["related"][0]["line"], 5)
        self.assertEqual(h["related"][0]["role"], "range expression")
        self.assertNotIn("bits", h["declarations"][0])

    def test_byte_budget(self):
        src, dst, count = (c * 64 for c in "abc")
        rows = {
            5: f"logic [{'W' * 72}-1:0] {src};",
            6: f"wire [{'V' * 72}-1:0] {dst};",
            7: f"logic [{'Z' * 72}-1:0] {count};",
            8: f"assign {dst} = {src}[{'N' * 72}-1:0] >> ({count}*8);",
        }
        rows.update({i: f"wire {'d' * 40}{i} = {dst};" for i in range(10, 80)})
        h = analyze(rows)
        self.assertEqual(h["line"], 8)
        self.assertLessEqual(len(json.dumps(h, ensure_ascii=False).encode("utf8")), 1700)
        self.assertEqual(analyze({1: "[" * 20000}), {})
        self.assertEqual(analyze({n: "" for n in range(1, 1030)}), {})
