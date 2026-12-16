"""Exercise the cycle walk on driver and guard facts from the real scanner."""

from collections import defaultdict
import json
import unittest

from cycle_walk import trace
from lex_sv import tokenize
from rtl_scan import extract


def drivers(body):
    text = "module demo;\n" + body + "\nendmodule"
    tokens, lines = tokenize(text)
    rows = defaultdict(list)
    for kind, _, name, target, detail, first, _ in extract(tokens, lines):
        if kind == "driver":
            line = lines[first]
            rows[name].append(
                dict(
                    file="demo.sv",
                    name=name,
                    target=target,
                    line=line,
                    source=text.splitlines()[line - 1],
                    detail=detail,
                    controls=[],
                )
            )
        elif kind == "guard":
            rows[name][-1]["controls"].append([target, detail])
    return rows


class CycleWalk(unittest.TestCase):
    def test_enable_and_data_use_pre_edge_inputs(self):
        rows = drivers("""
            always_ff @(posedge clk or negedge rst_n)
                if (!rst_n) q <= '0;
                else if (take) q <= selected;
            assign selected = mem[rd];
            assign take = fire && !busy;
            always_ff @(posedge clk) fire <= valid && ready;
            always_ff @(posedge clk) if (take) rd <= rd + 1'b1;
        """)
        result = trace("q", rows.__getitem__, depth=5)
        self.assertEqual(result["stops"], [])
        reset, load = result["steps"][:2]
        self.assertEqual(reset["rhs"], "'0")
        self.assertEqual(reset["line"], 4)
        self.assertEqual(load["file"], "demo.sv")
        self.assertEqual(load["controls"], rows["q"][1]["controls"])
        self.assertEqual(load["timing"], "NBA E0- -> E0+")
        by_name = {s["name"]: s for s in reversed(result["steps"])}
        self.assertEqual(by_name["selected"]["reads"]["index"], ["rd"])
        self.assertEqual(by_name["take"]["timing"], "comb E0-")
        self.assertEqual(by_name["fire"]["timing"], "NBA E-1- -> E-1+")
        self.assertEqual(result["steps"][-2]["timing"], "comb E-1-")
        self.assertEqual(result["steps"][-1]["timing"], "NBA E-2- -> E-2+")
        self.assertEqual(by_name["rd"]["feedback"]["rd"], "old value")
        self.assertEqual(by_name["rd"]["via"], ["selected", 6, "index"])

    def test_write_index_and_multiple_writes_on_one_line(self):
        rows = drivers("""
            always @(posedge clk) begin
                if (a) mem[wr] <= x; else mem[ptr[i]] <= y;
            end
        """)
        a, b = trace("mem", rows.__getitem__)["steps"]
        self.assertEqual(a["reads"]["write_index"], ["wr"])
        self.assertEqual(b["reads"]["write_index"], ["ptr", "i"])
        self.assertEqual(b["lhs"], "mem [ ptr [ i ] ]")
        self.assertEqual(b["controls"][-1][0], "else")

    def test_foreign_edge_cannot_be_numbered(self):
        rows = drivers("""
            always_ff @(posedge clk) q <= d;
            assign d = x;
            always_ff @(negedge clk) x <= y;
            always_ff @(posedge other) y <= z;
        """)
        _, _, x, y = trace("q", rows.__getitem__)["steps"]
        for step in [x, y]:
            self.assertEqual(step["boundary"], "clock_change")
            self.assertEqual(step["timing"], "NBA, edge unaligned")

    def test_rhs_requires_a_unique_complete_statement(self):
        rows = drivers("always_ff @(posedge clk) q <= d;")
        for line in (
            "q <= d + offset;",
            "q <= d // continued on the next line",
            "check(q <= d, ok);",
            "if (en) q <= d; else q = d;",
        ):
            with self.subTest(line=line):
                rows["q"][0]["source"] = line
                step = trace("q", rows.__getitem__)["steps"][0]
                self.assertNotIn("op", step)
                self.assertEqual(step["timing"], "capture unknown")
        rows["q"][0]["source"] = "if (en) q <= d + offset; else q = d;"
        self.assertEqual(trace("q", rows.__getitem__)["steps"][0]["op"], "=")

    def test_generate_and_procedural_indices_are_local(self):
        rows = drivers("""
            generate for (genvar g=0; g<N; ++g) begin : lane
                always_ff @(posedge clk)
                    for (int i=0; i<4; i++) begin
                        if (gate[g][i]) q[g][i][wr] <= data[g][i][rd] + i;
                    end
            end endgenerate
            genvar j;
            for (j=0; j<K; j++) begin : banks
                assign y[j] = x[j];
            end
            always_comb foreach (a[k]) b[k] = a[k];
        """)
        q = trace("q", rows.__getitem__)["steps"][0]
        self.assertEqual(q["controls"], rows["q"][0]["controls"])
        self.assertEqual(
            q["reads"],
            dict(data=["data"], gate=["gate"], index=["rd"], write_index=["wr"]),
        )
        for name, signal in [("y", "x"), ("b", "a")]:
            out = trace(name, rows.__getitem__)
            self.assertEqual(out["steps"][0]["reads"], {"data": [signal]})
            self.assertEqual(out["lookups"], 2)

    def test_unknown_order_and_ambiguous_events(self):
        rows = drivers("""
            always @(posedge clk) q = d;
            always @(posedge clk) d <= x;
            always @(posedge a or posedge b) x <= y;
        """)
        q, d, x = trace("q", rows.__getitem__)["steps"]
        self.assertEqual(q["timing"], "blocking order")
        self.assertNotIn("E-1", d["timing"])
        self.assertNotIn("edge", x)
        rows["q"][0]["source"] = ""
        q = trace("q", rows.__getitem__)["steps"][0]
        self.assertEqual(q["timing"], "capture unknown")

    def test_multi_hop_feedback_and_comb_loop(self):
        rows = drivers("""
            always_ff @(posedge clk) state <= n;
            always_comb n = sel ? val : state;
            assign a = b;
            assign b = a;
            always_ff @(posedge clk) q <= a;
        """)
        state = trace("state", rows.__getitem__)["steps"]
        self.assertEqual(state[-1]["feedback"], {"state": "old value"})
        loop = trace("a", rows.__getitem__)["steps"]
        self.assertEqual(loop[-1]["feedback"], {"a": "revisit"})
        loop = trace("q", rows.__getitem__)["steps"]
        self.assertEqual(loop[-1]["feedback"], {"a": "revisit"})

    def test_stops_and_budgets(self):
        rows = drivers("assign q = x; assign x = y;")
        self.assertEqual(trace("q", rows.__getitem__, depth=0)["stops"], ["depth"])
        self.assertEqual(trace("q", rows.__getitem__, limit=1)["stops"], ["limit"])
        self.assertEqual(trace("z", rows.__getitem__)["stops"], ["no_local_driver"])
        rows["q"][0]["detail"] = " ".join("x%d" % i for i in range(150))
        out = trace("q", rows.__getitem__)
        self.assertEqual(out["lookups"], 48)
        self.assertIn("lookup_limit", out["stops"])
        rows["q"][0]["detail"] = "1"
        rows["q"][0]["file"] = "例" * 100
        rows["q"] *= 100
        out = trace("q", rows.__getitem__, limit=100)
        self.assertIn("output_limit", out["stops"])
        self.assertLessEqual(len(json.dumps(out).encode()), 6500)
