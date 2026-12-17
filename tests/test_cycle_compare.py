"""Exercise cycle comparisons with the same token and guard facts as the catalog."""

import json
import unittest

from cycle_compare import analyze
from lex_sv import tokenize
from rtl_scan import extract


EXAMPLE = """module example;
    assign x[j] = map[j][p[j]];
    wire [2:0] d = x[sel];
    always @(posedge ck) if (copy) y[j] <= d;
    always_ff @(posedge ck) if (step) p[j] <= p[j] + 1'b1;
    always_comb begin
        a = ~b;
        if (e[j]) a[x[j]] = 1'b1;
    end
    always_ff @(posedge ck)
        if (clear) b <= '0;
        else if (e[j]) b[y[j]] <= 1'b0;
endmodule"""


DIRECT = """module direct(input clk, go, input [2:0] id);
    logic [2:0] idx;
    logic [7:0] free, busy;
    assign idx = (id);
    always_comb begin
        free = ~busy;
        if (go) free[idx] = 1'b1;
    end
    always_ff @(posedge clk) if (go) busy[id] <= 1'b0;
endmodule"""


def drivers(text):
    source = text.splitlines()
    tokens, lines = tokenize(text)
    rows = []
    for kind, _, name, target, detail, i, _ in extract(tokens, lines):
        if kind == "driver":
            rows.append(
                dict(
                    name=name,
                    target=target,
                    detail=detail,
                    line=lines[i],
                    source=source[lines[i] - 1],
                    controls=[],
                )
            )
        elif kind == "guard":
            rows[-1]["controls"].append([target, detail])
    return rows


class CycleCompare(unittest.TestCase):
    def test_direct_index_requires_width_check_in_both_directions(self):
        reverse = DIRECT.replace("free[idx]", "free[id]").replace("busy[id]", "busy[idx]")
        # Standalone declarations are not included in driver evidence.
        narrower = DIRECT.replace("logic [2:0] idx", "logic signed [1:0] idx")
        for text in (DIRECT, reverse, narrower):
            with self.subTest(text=text):
                rows = drivers(text)
                (item,) = analyze(reversed(rows))
                self.assertEqual(item["kind"], "mask_index_alias_check")
                self.assertEqual(item["trace"], ["alias L4 idx = id"])
                self.assertEqual(item["lines"], [4, 6, 7, 9])
                self.assertIn("width", item["check"])
                self.assertIn("signedness", item["check"])
                self.assertIn("truncation", item["check"])
                self.assertLessEqual(len(json.dumps(item)), 1100)
                self.assertEqual(analyze(rows, [(4, "idx")]), [item])
                self.assertEqual(analyze(rows, [(4, "id")]), [])

    def test_long_alias_names_keep_assignment_evidence_within_budget(self):
        text = DIRECT.replace("idx", "a" * 150).replace("id", "b" * 150)
        (item,) = analyze(drivers(text), [4])
        self.assertEqual(item["kind"], "mask_index_alias_check")
        self.assertEqual(item["trace"], ["alias L4 drives comb_index"])
        self.assertLessEqual(len(json.dumps(item)), 1100)

    def test_alias_requires_one_unconditional_undelayed_whole_name_assignment(self):
        for driver in (
            "assign idx = id[1:0];",
            "assign idx[1:0] = id;",
            "assign idx = id + 1;",
            "assign idx = en ? id : other;",
            "assign #1 idx = id;",
            "if (USE) assign idx = id;",
            "always_comb if (en) idx = id;",
            "always_ff @(posedge clk) idx <= id;",
            "assign idx = id; assign idx = 0;",
            "assign idx = id; assign idx[lane] = 0;",
            "assign idx = id; always_ff @(posedge other) idx <= next;",
            "assign idx = id; always_ff @(posedge other) id <= next;",
            "assign idx = id; assign id = idx;",
        ):
            with self.subTest(driver=driver):
                rows = drivers(DIRECT.replace("assign idx = (id);", driver))
                (item,) = analyze(rows)
                self.assertEqual(item["kind"], "mask_index_mismatch")

    def test_alias_requires_exact_indices_clock_and_complete_driver_sample(self):
        for text in (
            DIRECT.replace("posedge clk", "posedge clk or posedge other"),
            DIRECT.replace("free[idx]", "free[idx[1:0]]"),
            DIRECT.replace("busy[id]", "busy[id[1:0]]"),
            DIRECT.replace("free[idx]", "free[idx[j]]").replace("busy[id]", "busy[id[k]]"),
        ):
            with self.subTest(text=text):
                (item,) = analyze(drivers(text))
                self.assertEqual(item["kind"], "mask_index_mismatch")
        rows = drivers(DIRECT)
        for extra in (rows[0], dict(rows[0], source=""), dict(rows[0], detail="...")):
            for sample in (rows + [extra], [extra] + rows):
                (item,) = analyze(sample)
                self.assertEqual(item["kind"], "mask_index_mismatch")
        (item,) = analyze(rows, allow_alias=False)
        self.assertEqual(item["kind"], "mask_index_mismatch")

    def test_capture_ranks_ahead_of_direct_alias(self):
        text = DIRECT.replace(
            "endmodule",
            """always_ff @(posedge clk) if (load) saved <= id;
    always_comb begin
        available = ~occupied;
        if (go) available[id] = 1'b1;
    end
    always_ff @(posedge clk) if (go) occupied[saved] <= 1'b0;
endmodule""",
        )
        strong, weak = analyze(drivers(text))
        self.assertEqual(strong["kind"], "mask_index_mismatch")
        self.assertEqual(strong["trace"], ["capture L10 saved <= id if load"])
        self.assertEqual(weak["kind"], "mask_index_alias_check")
        self.assertEqual(analyze(drivers(text), [7]), [weak])

    def test_index_and_dependencies(self):
        rows = drivers(EXAMPLE)
        (item,) = analyze(reversed(rows))
        self.assertEqual(item["kind"], "mask_index_mismatch")
        self.assertEqual(item["line"], 8)
        self.assertEqual(item["lines"], [2, 3, 4, 5, 7, 8, 12])
        self.assertEqual(item["condition"], "e[j]")
        self.assertEqual(item["state_requires"], "!(clear)")
        self.assertEqual((item["comb_index"], item["state_index"]), ("x[j]", "y[j]"))
        self.assertIn("pre-edge", item["check"])
        self.assertLessEqual(len(json.dumps(item)), 1100)
        for line in item["lines"]:
            self.assertEqual(analyze(rows, [line]), [item])
        self.assertEqual(analyze(rows, [1, 10, 11]), [])

    def test_require_direct_complement_opposite_bits_and_same_guard(self):
        for before, after in [
            ("~b", "~other"),
            ("~b", "b"),
            ("~b", "~b | c"),
            ("b[y[j]]", "b[( x [ j ] )]"),
            ("if (e[j]) b", "if (e[k]) b"),
            ("if (e[j]) b", "if (other) if (e[j]) b"),
            ("1'b0", "1'b1"),
            ("1'b0", "1'bx"),
            ("1'b0", "1'b0 | c"),
            ("always_ff @(posedge ck)", "always_comb"),
        ]:
            with self.subTest(after=after):
                self.assertEqual(analyze(drivers(EXAMPLE.replace(before, after))), [])

    def test_exact_driver_focus_excludes_unrelated_same_line_write(self):
        text = EXAMPLE.replace("a = ~b;", "a = ~b; unrelated = 0;")
        rows = drivers(text)
        self.assertEqual(analyze(rows, [(7, "unrelated"), (8, "x"), (12, "y")]), [])
        for point in [(7, "a"), (8, "a"), (12, "b"), (4, "y"), (5, "p")]:
            self.assertEqual(analyze(rows, [point]), analyze(rows))

    def test_nested_index_reversed_bits_and_multiple_writes_on_one_line(self):
        rows = drivers(
            """module top;
            always @* begin
                m = ~q;
                if (go) m[tab[i][n[k]+1]] = 0; else m[j] = 1;
            end
            always @(posedge c) if (go) q[z[t][r]] <= '1;
            endmodule"""
        )
        (item,) = analyze(rows)
        self.assertEqual((item["comb_index"], item["state_index"]), ("tab[i][n[k]+1]", "z[t][r]"))
        self.assertNotIn("trace", item)
        rows[-1]["source"] = ""
        self.assertEqual(analyze(rows), [])

    def test_large_repeated_group_has_no_cross_product(self):
        base, comb, _, state = drivers(EXAMPLE)[-4:]
        rows = [base]
        rows.extend(dict(comb, line=i + 8) for i in range(2047))
        rows.extend(dict(state, line=i + 2055) for i in range(2048))
        self.assertEqual(analyze(rows), [])

    def test_trace_does_not_reuse_other_lane_or_clock(self):
        text = EXAMPLE.replace("copy) y[j]", "copy) y[k]")
        text = text.replace("posedge ck) if (step", "negedge ck) if (step")
        (item,) = analyze(drivers(text))
        self.assertEqual(item["lines"], [2, 7, 8, 12])

    def test_leading_else_is_not_a_dont_care(self):
        text = EXAMPLE.replace("if (e[j]) a", "if (clear) a = 0; else if (e[j]) a")
        self.assertEqual(analyze(drivers(text.replace("if (clear) b", "if (!clear) b"))), [])
        self.assertEqual(analyze(drivers(text.replace("if (clear) b", "if (other) b"))), [])
        (item,) = analyze(drivers(text))
        self.assertIn("!(clear)", item["condition"])
        self.assertNotIn("state_requires", item)
        self.assertEqual(analyze(drivers(EXAMPLE.replace("if (clear)", "if (e[j])"))), [])
        compound = EXAMPLE.replace("e[j]", "clear && enabled")
        self.assertEqual(analyze(drivers(compound)), [])
        repeated = compound.replace("if (clear)", "if (clear && enabled)")
        self.assertEqual(analyze(drivers(repeated)), [])

    def test_reset_first_clock_and_unknown_events(self):
        text = EXAMPLE.replace("posedge ck", "negedge rst_n or posedge ck")
        (item,) = analyze(drivers(text))
        self.assertIn(4, item["lines"])
        self.assertIn(5, item["lines"])
        other = text.replace("posedge ck", "posedge other", 2)
        unknown = text.replace("rst_n", "aux")
        for case in (other, unknown):
            (item,) = analyze(drivers(case))
            self.assertEqual(item["lines"], [2, 7, 8, 12])
            self.assertEqual(analyze(drivers(case), [4, 5]), [])

    def test_missing_ambiguous_and_clipped_evidence(self):
        rows = drivers(EXAMPLE.replace("= 1'b1;", "= 1'b1; a[h] = 1'b1;"))
        self.assertEqual(analyze(rows), [])
        rows = drivers(EXAMPLE)
        for row in rows:
            if row["line"] in (8, 12):
                row["controls"] = [["if", "en && ..."]]
        self.assertEqual(analyze(rows), [])

    def test_auxiliary_trace_and_report_size(self):
        text = EXAMPLE.replace("map", "t" * 230)
        text = text.replace("e[j]", "enable" * 38 + "[j]")
        text = text.replace("copy", "copy" * 50)
        rows = drivers(text)
        (item,) = analyze(rows)
        self.assertLessEqual(len(json.dumps(item)), 1100)
        omitted = {2, 3, 4, 5}.difference(item["lines"])
        self.assertTrue(omitted)
        self.assertEqual(analyze(rows, omitted), [])
        skipped = [(row["line"], row["name"]) for row in rows if row["line"] in omitted]
        self.assertEqual(analyze(rows, skipped), [])


if __name__ == "__main__":
    unittest.main()
