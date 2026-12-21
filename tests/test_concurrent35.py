"""A legal non-owner completion can coexist with an active member task."""

import copy
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import assertion_context
import assertion_declarations
import assertion_examples
import assertion_inputs
import assertion_semantics
import assertion_timing
import answer_audit
import evidence
import protocol


PROP = ("assert property (@(posedge clk) disable iff (!rst_n) "
        "(accept_fire && group_busy && kind == FINISHED && !launch) |-> members[tag])")
CAPTURE = "ps=1 BUS scope=u clock=clk edge=posedge sample=pre\n"
RTL = """module unit;
logic rst_n, accept_fire, group_busy, launch;
logic [1:0] kind;
localparam logic [1:0] FINISHED = 2'd2;
logic [5:0] tag;
logic [63:0] members;
endmodule"""


class ConcurrentTests(unittest.TestCase):
    def pair(self, prop, **kwargs):
        out = assertion_examples.review(prop, **kwargs)
        self.assertTrue(out["synthetic"])
        self.assertEqual(out["status"], "candidate", out)
        self.assertEqual(out["scenario"], "concurrent_nonmember")
        self.assertEqual((out["triggered"], out["tried"]), (2, 2))
        example, = out["examples"]
        self.assertEqual(example["kind"], out["scenario"])
        self.assertTrue(example["assumption"])
        bad = example["sample"]
        change = example["counterfactual"]["replace_pre"]
        self.assertEqual(len(change), 1)
        good = {"pre": dict(bad["pre"], **change)}
        self.assertEqual(assertion_semantics.review(prop, bad)["healthy"], "violated")
        self.assertEqual(assertion_semantics.review(prop, good)["healthy"], "satisfied")
        self.assertNotEqual(example["index"], example["other_member"])
        return example

    def test_declaration_width_and_activation_are_replayed(self):
        scan = assertion_declarations.scan(RTL)
        probe = self.pair(PROP, declarations=scan)
        pre = probe["sample"]["pre"]
        self.assertEqual(probe["basis"], "constructed")
        self.assertNotIn("assumed_equal", probe)
        self.assertEqual(pre["members"], "64'h1")
        self.assertEqual(pre["tag"], "6'h1")
        self.assertEqual(pre["FINISHED"], "2'h2")
        self.assertEqual(pre["kind"], "2'h2")
        self.assertEqual(pre["rst_n"], "1'h1")
        self.assertEqual(pre["launch"], "1'h0")
        replay, info = assertion_inputs.complete(PROP, probe["sample"], scanned=scan)
        self.assertEqual(info["status"], "complete")
        self.assertEqual(replay, probe["sample"])

    def test_bounded_diagnostic_only(self):
        probe = self.pair('credit: ' + PROP + ' else $error("非法成员 %d", tag);')
        self.assertEqual(probe["assumed_equal"], ["kind==FINISHED"])
        for suffix in (' else $error(call());', ' else act();', ' else $error("@(posedge c)");',
                       ' else $error("why", tag); x=0;', ' else $error("unterminated);',
                       ' else $error("x", tag);' * 2, ' ' * 1100):
            self.assertFalse(assertion_examples.review(PROP + suffix)["examples"])
        self.assertFalse(assertion_examples.review(
            'group_busy && accept_fire |-> (members[tag]) else $error("bad");'
        )["examples"])
        text = PROP + ' else $error("missing member %0d", tag);'
        row = dict(line=1, time="7", text="ps=7 BUS scope=u clock=clk edge=posedge sample=pre")
        spec = dict(line=1, operator="|->", property_text=text)
        timing = assertion_timing.derive([row], spec, "ps")
        self.assertTrue(timing["operator_matches"])
        self.assertEqual(timing["evaluation_time"], "7")

    def test_reuse_caller_index_insulates_health_result(self):
        for mask in ("64'h4000000000020002", "0x4000000000020002", 0x20002):
            pre = dict(accept_fire=1, group_busy=1, kind=2, FINISHED=2,
                       launch=0, rst_n=1, tag=17, members=mask)
            healthy = {"pre": pre}
            saved = copy.deepcopy(healthy)
            probe = self.pair(PROP, healthy=healthy)
            self.assertEqual(probe["basis"], "caller_pre")
            self.assertEqual(probe["index"], 17)
            self.assertEqual(probe["other_member"], 1)
            self.assertEqual(healthy, saved)
            new = probe["sample"]["pre"]
            self.assertEqual(new["kind"], pre["kind"])
            self.assertEqual(new["tag"], pre["tag"])
            self.assertEqual(assertion_examples.review(PROP, healthy)["supplied_result"],
                             "satisfied")
            self.assertEqual(assertion_semantics._observation(mask).bits ^
                             assertion_semantics._observation(new["members"]).bits, 1 << 17)

    def test_same_index_guard_and_nonmember_stability(self):
        body = "running && done"
        for prop in (body + " && members[i] |-> members[i]",
                     body + " && !members[i] |-> members[i]",
                     body + " |=> members[i]", body + " |-> members[4]",
                     body + " |-> ready[i]", body + " |-> members[i] == 0",
                     body + " |-> !members[i]", "done |-> members[i]",
                     "done && !running |-> members[i]", "running && !done |-> members[i]",
                     "running && tx_valid && rx_ready |-> members[i]",
                     "active && response_valid && !response_ready |-> members[i]",
                     "active && response_valid |-> members[i]",
                     "busy && member_done |-> members[i]",
                     "done && busy && is_member |-> members[i]",
                     "active && done && flags[j] |-> members[i]",
                     "running && done |-> member_done[i]"):
            self.assertNotIn("scenario", assertion_examples.review(prop), prop)
        fixed = body + " && !members[i] |=> $stable(counter)"
        result = assertion_examples.review(fixed)
        self.assertNotIn("scenario", result)
        self.assertEqual(result["examples"][0]["result"], "satisfied")

    def test_handshake_and_comparison_forms(self):
        for check in ("batch_members[n] == 1'b1", "1 === batchMembers[n]",
                      "owners[n] !== 1'd0", "0 != group_mask[n]"):
            self.pair("busy && rsp_valid && rsp_ready |-> " + check)
        self.pair("!idle && finished |-> participants[i]",
                  scope={"active": "idle", "active_value": 0})
        self.pair("occupied && bvalid_i && bready_o |-> owners[tag]")

    def test_other_busy_bit_and_preservation_of_selected_busy(self):
        for name in ("queuedBusy", "in_flight"):
            text = "done && " + name + "[slot] |-> members[slot]"
            pre = self.pair(text)["sample"]["pre"]
            self.assertEqual(pre[name], "4'h3")
            self.assertEqual(pre["members"], "4'h1")
            healthy = dict(slot=0, done=1, members="8'h21", **{name: "8'h01"})
            probe = self.pair(text, healthy=healthy)
            self.assertEqual(probe["sample"]["pre"][name], "8'h21")
            self.assertEqual(healthy[name], "8'h01")

    def test_preselected_packed_bit_does_not_imply_layout(self):
        row = {"fire": 1, "active": 1, "tag": 17, "members[17]": 1}
        text = "active && fire |-> members[tag]"
        self.assertNotIn("scenario", assertion_examples.review(text, row))
        probe = self.pair(text, healthy=row, declarations=assertion_declarations.scan(RTL))
        self.assertEqual(probe["sample"]["pre"]["members[17]"], "1'h0")
        self.assertEqual(probe["sample"]["pre"]["members[0]"], "1'h1")
        self.assertNotIn("members", probe["sample"]["pre"])

    def test_inactive_disabled_and_out_of_range(self):
        prop = "disable iff (!rn) running && done |-> members[i]"
        row = dict(rn=1, running=1, done=1, i=1, members="8'hff")
        self.pair(prop, healthy=row)
        for change in [dict(rn=0), dict(done=0), dict(running=0), dict(i=8),
                       dict(i=2 ** 52), dict(i="1'sb1"), dict(members="1'b1")]:
            out = assertion_examples.review(prop, dict(row, **change))
            self.assertNotIn("scenario", out, change)
        for scope in ({"active": "running", "active_value": 0},
                      {"active": "running", "reset": "rn", "reset_active": 1}):
            self.assertNotIn("scenario", assertion_examples.review(prop, row, scope=scope))

    def test_unpacked_owners_require_single_bit_and_valid_index(self):
        prop = "busy && fire |-> owners[id]"
        for size in ("", "[1:0] "):
            rtl = f"module unit; logic [2:0] id; logic {size}owners[3:7]; endmodule"
            scan = assertion_declarations.scan(rtl)
            if size:
                self.assertNotIn("scenario", assertion_examples.review(prop, declarations=scan))
                continue
            ex = self.pair(prop, declarations=scan)
            pre = ex["sample"]["pre"]
            self.assertEqual(pre["id"], "3'h4")
            self.assertEqual(pre["owners[4]"], "1'h0")
            self.assertEqual(pre["owners[3]"], "1'h1")
            self.assertEqual(assertion_inputs.complete(prop, ex["sample"], rtl)[1]["status"],
                             "complete")

    def test_static_limits(self):
        prop = "busy && fire |-> members[i]"
        for decl in ("logic members", "logic members[3:3]", "localparam [3:0] members=2",
                     "logic [7:0] members; localparam i=3"):
            scan = assertion_declarations.scan(f"module q; {decl}; endmodule")
            self.assertNotIn("scenario", assertion_examples.review(prop, declarations=scan))
        enormous = " && ".join("g" + ("x" * 27) + str(i) for i in range(28))
        self.assertNotIn("scenario", assertion_examples.review(enormous + " && " + prop))
        args = {"module": "u"}
        bad_layout = assertion_declarations.scan("module u; logic [0:3] members; endmodule")
        self.assertNotIn("scenario", assertion_examples.review(prop, declarations=bad_layout))
        unresolved_busy = "busy[tag] && done |-> members[tag]"
        self.assertNotIn("scenario", assertion_examples.review(
            unresolved_busy, declarations=assertion_declarations.scan(RTL)))
        reader = SimpleNamespace(call=lambda *_: {
            "text": "module u; logic [0:7] members; endmodule", "file": "u.sv"})
        checked = assertion_context.inspect(reader, args, prop)
        self.assertEqual(checked["inputs"]["unresolved_layout"], ["members"])
        self.assertNotIn("scenario", checked["examples"])

    def test_stop_checks_a_formatted_primary_once(self):
        with TemporaryDirectory() as folder:
            path = Path(folder, "sample.log")
            path.write_text(CAPTURE, encoding="utf-8")
            body = PROP + ' else $error("SENTINEL %0d", tag);'
            text = "## 断言\n~~~systemverilog\n// 中文注释。\n" + body + "\n~~~"
            result = answer_audit.audit(text, evidence.Source(path))
            self.assertEqual(result["conflicts"], 0)
            self.assertTrue(result["primary"]["concurrency"]["synthetic"])
            retry = answer_audit._hook(result, True, True)
            self.assertEqual(retry["decision"], "block")
            self.assertNotIn("SENTINEL", retry["reason"])
            fixed = text.replace("|-> members[tag]", "&& !members[tag] |=> $stable(total)")
            result = answer_audit.audit(fixed, evidence.Source(path))
            self.assertNotIn("concurrency", result["primary"])
            self.assertNotIn("decision", answer_audit._hook(result, True, True))

    def test_only_supplied_counterexample_changes_actual_verdict(self):
        prop = "@(posedge clk) disable iff (!rn) busy && fire |-> members[id]"
        params = dict(assertion=dict(line=1, operator="|->", property_text=prop),
                      scope={"active": "busy", "reset": "rn", "reset_active": 0},
                      healthy=dict(rn=1, busy=1, fire=1, id=3, members="8'h09"))
        with TemporaryDirectory() as folder:
            path = Path(folder, "sample.log")
            path.write_text(CAPTURE, encoding="utf-8")
            reader = SimpleNamespace()
            protocol.attach(reader, path)
            for mask, verdict, status in (("8'h09", "satisfied", "review_required"),
                                          ("8'h01", "violated", "contradicted")):
                params["healthy"]["members"] = mask
                out = protocol.invoke(reader, "transaction_chain", {"answer_review": params})
                self.assertEqual(out["examples"]["scenario"], "concurrent_nonmember")
                self.assertEqual(out["semantics"]["healthy"], verdict)
                self.assertEqual(out["status"], status)
                self.assertEqual("semantics" in out["submission"]["conflicts"],
                                 verdict == "violated")


if __name__ == "__main__":
    unittest.main()
