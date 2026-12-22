"""Ground port-name suggestions in a single indexed module and trusted log rows."""

import json
import unittest

import signal_mapping as mapping
import test_debug_selection as fixture
import test_review38 as cli_fixture
import protocol


UNIT = """module rx(
 input logic clk, arst_n,
 input logic [3:0] i_count,
 input logic launch_i,
 output logic done_o
);
 logic active;
endmodule
"""
TOP = """module wrapper;
 rx u_rx(.clk(clk), .arst_n(arst_n),
         .launch_i(issue), .i_count(credits), .done_o(retired));
endmodule
"""
SVA = "assert property (@(posedge clk) disable iff (!arst_n) launch && active |=> done);"


def sample(label="launch=1 active=1", scope="top.cluster.0.u_rx", line=9, **extras):
    path = " scope=" + scope if scope else ""
    return dict(line=line, time="20", text="ns=20 XFER clock=clk sample=pre" + path + " " + label,
                **extras)


class PortMapping(unittest.TestCase):
    project = fixture.Selection.project

    def review(self, *rows, draft=SVA, **args):
        return mapping.review(self.reader, draft, list(rows), args)

    def test_signal_location_and_static_confidence(self):
        self.project({"core.sv": UNIT, "shell.sv": TOP})
        result = self.review(sample())
        self.assertTrue(result["partial"])
        self.assertEqual(result["status"], "review_required")
        item, = result["items"]
        self.assertEqual((item["module"], item["scope"]), ("rx", "top.cluster.0.u_rx"))
        self.assertEqual((item["line"], item["sample_line"], item["file"]), (4, 9, "core.sv"))
        self.assertEqual((item["field"], item["signal"]), ("launch", "launch_i"))
        self.assertEqual((item["width"], item["confidence"]), (1, "spelling_only"))
        self.assertEqual((item["instance_file"], item["instance_line"]), ("shell.sv", 2))
        self.assertIn("launch_i", mapping.hint(result))
        self.assertNotIn("core.sv", mapping.hint(result))

    def test_arbitrary_label_from_exact_named_binding(self):
        self.project({"core.sv": UNIT, "shell.sv": TOP})
        row = sample("credits=12 retired=0")
        item, = self.review(row, draft="credits == 4'd12 |-> active")["items"]
        self.assertEqual((item["width"], item["confidence"]), (4, "named_connection"))
        self.assertEqual((item["signal"], item["connection_line"]), ("i_count", 3))
        self.assertEqual({x["signal"] for x in mapping.trace(self.reader, [row])["items"]},
                         {"i_count", "done_o"})

    def test_new_field_keeps_its_own_earliest_row(self):
        self.project({"core.sv": UNIT, "shell.sv": TOP})
        items = self.review(sample("launch=1"), sample("launch=1 done=0", line=10))["items"]
        self.assertEqual({x["field"]: x["sample_line"] for x in items}, {"launch": 9, "done": 10})

    def test_constant_port_cannot_explain_a_log_field(self):
        self.project({"core.sv": UNIT, "shell.sv": TOP.replace("issue", "1'b0")})
        self.assertFalse(self.review(sample("launch=1")))

    def test_clock_name_needs_a_direct_connection(self):
        self.project({"core.sv": UNIT, "shell.sv": TOP.replace(".clk(clk)", ".clk(fast)")})
        self.assertFalse(self.review(sample(), draft=SVA.replace("posedge clk", "posedge slow")))
        row = sample()
        row["text"] = row["text"].replace("clock=clk", "clock=fast")
        self.assertEqual(self.review(row)["items"][0]["signal"], "launch_i")

    def test_named_property_only_and_comment_mask(self):
        self.project({"core.sv": UNIT})
        draft = """
~~~sv
property p;
  @(posedge clk) disable iff (!arst_n)
  (launch || active) && count |-> (active == 1'b1); // done
endproperty
check_lanes: assert property (p) else $error("done");
~~~
"""
        result = self.review(sample("launch=1 count=3 done=1 b1=1", scope="rx"), draft=draft)
        self.assertEqual([p["signal"] for p in result["items"]], ["launch_i", "i_count"])
        self.assertEqual([p["draft_line"] for p in result["items"]], [3, 3])

    def test_explicit_module_for_units_or_unscoped(self):
        self.project({"core.sv": UNIT}, "units")
        row = sample(scope="")
        self.assertFalse(self.review(row))
        out = self.review(row, draft="", module="rx", assertion={"line": 9, "property_text": SVA})
        self.assertEqual(out["items"][0]["signal"], "launch_i")
        self.assertEqual(self.review(sample(scope="rx"))["items"][0]["line"], 4)
        self.assertFalse(self.review(sample(scope="rx"), module="other"))

    def test_same_label_different_scope_or_clock(self):
        self.project({"core.sv": UNIT + "module tx(input launch_i); endmodule"})
        a, b = sample(scope="rx"), sample(scope="tx", line=10)
        self.assertEqual(self.review(a, b)["status"], "ambiguous")
        self.assertFalse(mapping.hint(self.review(a, b)))
        self.assertEqual(self.review(a, b, module="rx")["items"][0]["sample_line"], 9)
        b = dict(a, line=11, text=a["text"].replace("clock=clk", "clock=slow"))
        self.assertFalse(mapping.hint(self.review(a, b)))
        self.assertFalse(mapping.trace(self.reader, [a, b]))

    def test_never_redirect_a_real_local_or_unparsed_declaration(self):
        for decl in ("reg launch;", "imported_t launch;", "wire [W-1:0] launch;"):
            with self.subTest(decl=decl):
                self.project({"core.sv": UNIT.replace("logic active;", decl)})
                self.assertFalse(self.review(sample(scope="rx")))

    def test_direction_ambiguity_and_width(self):
        self.project({"core.sv": UNIT.replace("done_o", "launch_o")})
        row = sample(scope="rx")
        result = self.review(row)
        self.assertEqual(result["status"], "ambiguous")
        self.assertFalse(mapping.hint(result))
        self.assertNotIn("signal", result["items"][0])
        self.assertFalse(self.review(sample("launch=1", "rx"), sample("launch=2", "rx", 10)))
        self.project({"core.sv": UNIT.replace("launch_i", "launch_o")})
        self.assertFalse(self.review(row))

    def test_skip_expressions_and_nonunique_definitions(self):
        for port in ("!launch", "launch && req", "launch[2]", "{launch, 1'b0}"):
            with self.subTest(port=port):
                self.project({"core.sv": UNIT, "shell.sv": TOP.replace("issue", port)})
                self.assertFalse(self.review(sample()))
        self.project({"one.v": UNIT, "two.v": UNIT})
        self.assertFalse(self.review(sample(scope="rx")))
        self.project({"one.v": UNIT + TOP, "two.v": TOP.replace("wrapper", "peer")})
        self.assertFalse(mapping.hint(self.review(sample())))

    def test_never_trust_stale_module_or_instance_file(self):
        for name in ("core.sv", "shell.sv"):
            with self.subTest(file=name):
                self.project({"core.sv": UNIT, "shell.sv": TOP})
                (self.reader.root / name).write_text("module rx(input launch_i); endmodule")
                self.assertFalse(self.review(sample()))

    def test_use_indexed_parent_instead_of_a_different_branch(self):
        self.project({"core.sv": UNIT + TOP + "module other; endmodule"})
        self.assertFalse(self.review(sample(scope="other.u_rx")))
        self.project({"core.sv": UNIT + TOP + TOP.replace("wrapper", "peer"),
                      "shell.sv": "module root; wrapper receiver(); endmodule"})
        for scope in ("wrapper.u_rx", "root.receiver.u_rx"):
            out = self.review(sample(scope=scope))
            self.assertEqual(out["items"][0]["signal"], "launch_i")
        self.assertFalse(self.review(sample(scope="ambiguous.u_rx")))

    def test_real_mcp_and_cli_same_mapping(self):
        self.project({"core.sv": UNIT, "shell.sv": TOP})
        self.root = self.reader.root
        self.log = self.root / "test.log"
        self.log.write_text(sample()["text"] + "\n", encoding="utf8")
        self.db = self.root / "index.db"
        protocol.attach(self.reader, self.log)
        out = protocol.invoke(self.reader, "transaction_chain", {"answer_review": {"draft": SVA}})
        result = cli_fixture.ReviewIntegration.review(self, SVA)
        self.assertEqual(out["signal_mapping"], result["signal_mapping"])
        self.assertIn("launch_i", result["mapping_hint"])
        trace = protocol.invoke(self.reader, "transaction_chain", {"answer_review": {"lines": [1]}})
        self.assertEqual(trace["signal_mapping"]["items"][0]["signal"], "launch_i")
        args = {"line": 1, "operator": "|->", "property_text": "active |-> done_o"}
        out = protocol.invoke(self.reader, "transaction_chain", {"answer_review": {"assertion": args}})
        self.assertNotIn("signal_mapping", out)
        self.assertNotIn("signal_mapping", cli_fixture.ReviewIntegration.review(self, SVA, db=False))
        stop = cli_fixture.ReviewIntegration.review(self, SVA, "--remaining-calls", "0", active=False)
        self.assertIn("launch_i", stop["reason"])
        self.assertNotIn("decision", cli_fixture.ReviewIntegration.review(self, SVA, active=True))

    def test_never_merge_two_observed_keys(self):
        self.project({"core.sv": UNIT})
        self.assertFalse(self.review(sample("launch=1 launch_i=0", "rx")))
        self.assertFalse(self.review(sample("launch=1", "rx"), sample("launch_i=x", "rx", 11)))

    def test_multimodule_large_body_uses_actual_declaration_line(self):
        unit = "module pad; wire launch; endmodule\n" + UNIT.replace(
            "endmodule", "".join(f"wire tie{n}=0;\n" for n in range(2400)) + "endmodule"
        )
        self.project({"core.sv": unit}, "units")
        self.assertEqual(self.review(sample(scope="rx"))["items"][0]["line"], 5)

    def test_managed_reader_not_ready(self):
        class Busy:
            def call(self, name, args, callback):
                return {"state": "running"}

        self.assertFalse(mapping.review(Busy(), SVA, [sample()]))

    def test_never_redirect_examples_or_args_in_report(self):
        self.project({"core.sv": UNIT})
        row = sample(scope="rx")
        for draft in ("反例：\n~~~sv\n" + SVA + "\n~~~", "不要使用：" + chr(96) + SVA + chr(96),
                      "assert property (@(posedge clk) active |-> done) else $error(\"launch\");",
                      "assert property (@(posedge clk) active |-> done) else $error(\"go\", launch);",
                      "dut.launch |-> done", "active |-> launch_i"):
            with self.subTest(draft=draft):
                self.assertFalse(self.review(row, draft=draft))

    def test_reject_unreliable_and_malformed_rows(self):
        self.project({"core.sv": UNIT})
        row = sample(scope="rx")
        for key in ("clipped", "truncated", "weak_time_field", "unterminated"):
            self.assertFalse(self.review(dict(row, **{key: True})))
        for bad in ("launch=x", "launch=1 launch=0", "launch=0.3", "launch=1 sample=post"):
            self.assertFalse(self.review(sample(bad, "rx")))
        for scope in ("x/../rx", "rx{}", [], 0, None, {"id": 2}):
            record = dict(row, text=json.dumps(dict(scope=scope, launch=1)))
            self.assertFalse(self.review(record, module="rx"))
        for event in ("ASSERTION", "UVM_ERROR"):
            self.assertFalse(self.review(dict(row, text=row["text"].replace("XFER", event))))

    def test_size_limits_and_no_unbounded_log_iterators(self):
        self.project({"core.sv": UNIT + "//" + "x" * (256 * 1024)})
        row = sample(scope="rx")
        self.assertFalse(self.review(row))

        def tail():
            for _ in range(513):
                yield row
            self.fail("read beyond the sample cap")

        self.assertFalse(mapping.trace(self.reader, tail()))
        self.project({"unit.sv": "module rx(input a_i, b_i, c_i, d_i);endmodule"})
        result = mapping.trace(self.reader, [sample("a=1 b=1 c=1 d=1", "rx")])
        self.assertEqual(len(result["items"]), 3)
        self.assertLessEqual(len(json.dumps(result).encode()), 2304)
