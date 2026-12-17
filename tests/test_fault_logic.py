"""Drive status candidate analysis with real scanner facts and bounded callbacks."""

import json
import unittest
from collections import defaultdict
from unittest.mock import Mock

from fault_logic import describe
from lex_sv import tokenize
from rtl_scan import extract


def candidates(body, **options):
    tokens, lines = tokenize("module example;\n" + body + "\nendmodule")
    rows = defaultdict(list)
    constants = {}
    for kind, _, name, target, detail, first, last in extract(tokens, lines):
        if kind == "driver":
            rows[name].append(
                {
                    "line": lines[first],
                    "end": lines[last],
                    "target": target,
                    "name": name,
                    "detail": detail,
                    "controls": [],
                }
            )
        elif kind == "guard":
            rows[name][-1]["controls"].append([target, detail])
        elif kind == "localparam":
            constants[name] = {"line": lines[first], "value": detail}
    return describe("q", rows["q"], rows.get, constants.get, **options)


class FaultLogic(unittest.TestCase):
    def test_source_order_and_else_exclusions_survive_shared_encoding(self):
        body = """
            localparam logic [7:0] ABORTED = 8'h0B, CANCELLED = 8'd11;
            always_ff @(posedge clk or negedge reset_n)
                if (!reset_n) q <= '0;
                else if (clear) q <= 0;
                else if (q == 0) begin
                    if (abort_req) q <= ABORTED;
                    else if (cancel_req && ready) q <= CANCELLED;
                    else q <= next_value;
                end
        """
        result = candidates(body, observed="0xb")
        self.assertFalse(result["partial"])
        routes = result["routes"]
        self.assertEqual(
            [r["match"] for r in routes], ["different", "different", "same", "same", "unknown"]
        )
        self.assertEqual(routes[0]["value"], "'0")
        self.assertEqual(routes[0]["event"], "posedge clk or negedge reset_n")
        self.assertEqual(routes[0]["guards"], [["if", "! reset_n"]])
        self.assertEqual(routes[2]["constant_line"], 3)
        self.assertEqual(routes[2]["literal"], "8'h0B")
        self.assertEqual(
            routes[3]["guards"],
            [
                ["else", "!( ! reset_n )"],
                ["else", "!( clear )"],
                ["if", "q == 0"],
                ["else", "!( abort_req )"],
                ["if", "cancel_req && ready"],
            ],
        )
        self.assertEqual(routes[4]["guards"][-1], ["else", "!( cancel_req && ready )"])
        selected = candidates(body, observed="11", limit=2)
        self.assertEqual(selected["routes"], routes[2:4])
        self.assertTrue(selected["partial"])
        self.assertIn("route_limit", selected["stops"])
        self.assertNotIn("match", candidates(body)["routes"][0])

    def test_distinct_writes_on_same_line(self):
        result = candidates("always_comb if (a) q = 1; else q = 1;", observed="1")
        self.assertEqual([r["match"] for r in result["routes"]], ["same", "same"])
        self.assertNotEqual(result["routes"][0]["guards"], result["routes"][1]["guards"])

    def test_two_levels_of_continuous_definitions_only(self):
        result = candidates("""
            always_ff @(posedge clk) if (permit && (left || right)) q <= item;
            wire left = miss && (v || busy);
            assign right = denied || held;
            assign item = tag;
            assign miss = lost;
            assign lost = stale;
            always_ff @(posedge clk) permit <= in_valid;
            always_comb busy = load;
            assign denied = permit;
            assign denied = miss;
            if (enable) assign held = bad;
        """)
        self.assertEqual([e["name"] for e in result["evidence"]], ["left", "right", "item", "miss"])
        self.assertEqual(
            result["evidence"][0], {"name": "left", "line": 4, "rhs": "miss && ( v || busy )"}
        )

    def test_single_assignment_and_cycles(self):
        result = candidates(
            """
            assign q = a || b;
            assign a = c && q;
            assign b = b || c;
            assign c = a;
        """,
            observed="1",
        )
        self.assertEqual(
            result["routes"], [{"line": 3, "value": "a || b", "guards": [], "match": "unknown"}]
        )
        self.assertEqual([e["name"] for e in result["evidence"]], ["a", "b", "c"])

    def test_unsigned_whole_values_only(self):
        for value in ("3'b110", "4'o6", "8'H0_6", "6", "8'd6"):
            with self.subTest(value=value):
                result = candidates(f"assign q = {value};", observed="0X06")
                self.assertEqual(result["routes"][0]["match"], "same")
        for value in (
            "3'hE",
            "2'd6",
            "8'sh06",
            "-6",
            "'1",
            "'x",
            "4'b0z10",
            "3 + 3",
            "missing",
            "8'b6",
            "8'b0b110",
            "A",
            "B",
        ):
            with self.subTest(value=value):
                result = candidates(
                    f"localparam A = 1 + 5, B = 2'h6; assign q = {value};", observed="6"
                )
                self.assertEqual(result["routes"][0]["match"], "unknown")
                self.assertNotIn("literal", result["routes"][0])

    def test_invalid_observations_are_explicit(self):
        for observed in ("", "0x3?", "6x", "3'hf", "4'sd3", "+3", "9" * 5000):
            with self.subTest(observed=observed[:10]):
                result = candidates("assign q = 3;", observed=observed)
                self.assertTrue(result["partial"])
                self.assertIn("invalid_observed", result["stops"])
                self.assertEqual(result["routes"][0]["match"], "unknown")

    def test_clipped_condition_and_large_output(self):
        condition = " || ".join(f"i{n}" for n in range(100))
        body = f"always_comb if ({condition}) q = invalid;\n" * 24
        result = candidates(body, limit=24)
        self.assertTrue(result["partial"])
        self.assertIn("clipped_expression", result["stops"])
        self.assertIn("output_limit", result["stops"])
        self.assertLess(len(json.dumps(result)), 8000)
        self.assertEqual(result["evidence"], [])

    def test_guard_capacity_is_ambiguous(self):
        nested = "".join(f"if (a{n}) " for n in range(9))
        result = candidates(f"always_comb {nested}q = 1;")
        self.assertTrue(result["partial"])
        self.assertIn("guard_limit", result["stops"])

    def test_matching_guard_has_evidence_space_even_when_late(self):
        names = [f"x{n}" for n in range(20)]
        body = "\n".join(f"wire {name} = a && b;" for name in names)
        body += f"\nalways_comb if ({' || '.join(names)}) q = 0; else if (chosen) q = 1;"
        body += "\nassign chosen = a || b;"
        result = candidates(body, observed="1")
        self.assertEqual([r["value"] for r in result["routes"]], ["0", "1"])
        self.assertEqual(result["evidence"][0]["name"], "chosen")
        self.assertIn("evidence_limit", result["stops"])
        self.assertTrue(result["partial"])
        self.assertEqual(len(result["evidence"]), 16)

    def test_limits_on_driver_and_constant_callbacks(self):
        rows = [
            {"line": n, "detail": f"C{n}", "controls": [["if", f"a{n} || b{n}"]]}
            for n in range(1, 1001)
        ]
        lookup = Mock(return_value=[])
        constant = Mock(return_value=None)
        result = describe("q", rows, lookup, constant, limit=1000)
        self.assertTrue(result["partial"])
        self.assertIn("lookup_limit", result["stops"])
        self.assertLessEqual(lookup.call_count, 32)
        self.assertLessEqual(constant.call_count, 24)
        self.assertLess(len(json.dumps(result)), 8000)
