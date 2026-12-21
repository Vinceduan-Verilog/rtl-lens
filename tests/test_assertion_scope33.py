"""Transaction gate checks never invent a task identity, reset or legal trace."""

import copy
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import assertion_declarations
import assertion_semantics
import protocol
from assertion_scope import review, validate


def row(n=1, clock="c", edge="posedge", sample="pre", other=""):
    fields = f"scope=node clock={clock} edge={edge} sample={sample} {other}"
    return {"line": n, "time": "4", "text": "ps=4 BUS " + fields}


class ScopeTests(unittest.TestCase):
    def test_validation(self):
        validate(dict(active="window", active_value=0, enable="ctrl", edge="negedge",
                      clock="c", reset="resetn", reset_active=0))
        for spec in (None, [], {}, {"active": "a[0]"}, {"active": "a\n"},
                     {"active": "a", "enable": "a"}, {"active": "a", "edge": "rise"},
                     {"active": "a", "active_value": True}, {"active": "a", "clock": {}},
                     {"active": "a", "reset": "rst"}, {"active": "a", "reset_active": 1},
                     {"active": "a", "reset": "r", "reset_active": 2},
                     {"active": "a", "extra": 1}):
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                validate(spec)

    def test_names_are_only_a_hint(self):
        for gate in ("cfg[2][1]", "ctrlEnable && mode == 3", "feature_en", "i_param[0]"):
            out = review(gate + " |-> ready", {})
            self.assertEqual(out["gate"], "possible_config_only")
            self.assertEqual(out["status"], "risk")
            self.assertIn("sampled task", out["actions"][0])
            self.assertNotIn("idle", out)
        for gate in ("cfg_valid", "mode && take", "fire", "cfgEnable && request"):
            self.assertEqual(review(gate + " |=> ack", {})["gate"], "unverified")
        facts = assertion_declarations.scan("module m; localparam logic GO=1; endmodule")
        self.assertEqual(review("mode == GO |=> q", {}, scanned=facts)["gate"],
                         "possible_config_only")
        self.assertEqual(review("1 |=> q", {})["gate"], "unconditional")
        self.assertEqual(review("0 && go |-> q", {})["gate"], "never")

    def test_constants_apply_to_gate_and_disable_without_promoting_samples(self):
        scanned = assertion_declarations.scan("""
            module m #(parameter CFG=0)(input logic active,rn,q);
              localparam logic OFF=1'b0, ON=1'b1;
              localparam logic [2:0] TWO=3'd2;
              localparam logic X=1'bx;
              typedef enum logic {IDLE, RUN} state_t;
            endmodule
        """, "m")
        args = {"scope": {"active": "active", "reset": "rn", "reset_active": 0}}
        for gate, expected in (
            ("active && OFF", "never"), ("OFF && active", "never"),
            ("active && TWO == 1", "never"), ("active == TWO", "never"),
            ("active && (!ON || IDLE)", "never"), ("active || RUN", "unconditional"),
            ("active == ON", "guarded"), ("OFF != active", "guarded"),
            ("active == OFF", "opposite"), ("active && TWO", "guarded"),
            ("active || CFG", "unverified"), ("active || X", "unverified"),
        ):
            out = review(gate + " |-> q", args, scanned=scanned)
            self.assertEqual(out["gate"], expected, gate)
        for disable, expected in (("rn == OFF", "guarded"), ("rn || ON", "always_disabled"),
                                  ("!rn && OFF", "never_disabled")):
            prop = f"disable iff ({disable}) active |-> q"
            self.assertEqual(review(prop, args, scanned=scanned)["reset"], expected)
        self.assertEqual(review("active && OFF |-> q", {}, scanned=scanned)["gate"], "never")
        # A sampled zero and a configurable default cannot prove a dead gate.
        args["healthy"] = {"CFG": 0, "active": 1, "q": 1}
        self.assertEqual(review("CFG |-> q", args, scanned=scanned)["gate"], "missing")

    def test_idle_control_only_changes_trigger_edge(self):
        prop = "disable iff (!rn) cfg |=> $past(in_use) && in_use"
        sample = {"pre": {"cfg": 1, "in_use": "1'h1", "rn": 1},
                  "next": {"in_use": "1'h1", "rn": 1}}
        args = dict(scope=dict(active="in_use", enable="cfg"), healthy=sample)
        saved = copy.deepcopy(args)
        bad = review(prop, args)
        self.assertEqual(bad["gate"], "config_only")
        self.assertEqual(bad["status"], "risk")
        self.assertEqual(bad["idle"], dict(status="triggered", result="violated",
                         changes={"pre.in_use": "1'b0"}, source="synthetic", synthetic=True))
        self.assertNotIn("healthy", bad)
        good = review(prop.replace("cfg", "in_use && cfg"), args)
        self.assertEqual(good["gate"], "guarded")
        self.assertEqual(good["idle"]["status"], "vacuous")
        self.assertEqual(args, saved)
        self.assertEqual(assertion_semantics.review(prop, sample)["healthy"], "satisfied")

    def test_no_sample_and_supplied_idle_are_different(self):
        spec = dict(active="unused", active_value=0, enable="allow", reset="rst", reset_active=1)
        prop = "disable iff (rst) allow |=> pass_q"
        idle = review(prop, dict(scope=spec))["idle"]
        self.assertEqual(idle["changes"], {"pre.unused": 1, "pre.allow": 1,
                                           "pre.rst": 0, "next.rst": 0})
        self.assertEqual(idle["status"], "triggered")
        self.assertEqual(idle["result"], "unknown")
        sample = dict(pre=dict(unused=1, allow=1, rst=0), next=dict(rst=0, pass_q=1))
        out = review(prop, dict(scope=spec, healthy=sample))
        self.assertEqual(out["idle"], dict(status="triggered", result="satisfied",
                         changes={}, source="caller_healthy", synthetic=False))
        self.assertEqual(out["status"], "risk")

    def test_active_must_genuinely_guard_every_path(self):
        args = {"scope": {"active": "a"}, "healthy": {"a": 1, "b": 1, "ok": 1}}
        for gate in ("a && b", "!(!a || !b)", "a && b || a && !b", "1'b1 === a", "a != 0"):
            out = review(gate + " |-> ok", args)
            self.assertEqual(out["gate"], "guarded", gate)
            self.assertEqual(out["idle"]["status"], "vacuous", gate)
        for gate in ("a || b", "!a", "b", "b && !a", "a == a", "a || !a"):
            out = review(gate + " |-> ok", args)
            self.assertNotEqual(out["gate"], "guarded", gate)
            self.assertEqual(out["idle"]["status"], "triggered", gate)
        self.assertEqual(review("b |-> a", args)["gate"], "missing")
        self.assertEqual(review("a && !a |-> b", args)["gate"], "never")
        args["scope"]["active_value"] = 0
        self.assertEqual(review("a |-> b", args)["gate"], "opposite")
        self.assertEqual(review("!a |=> b", args)["gate"], "guarded")

    def test_history_and_disable_are_not_antecedent_guards(self):
        args = dict(scope={"active": "a"}, healthy={"past": {"a": 1},
                    "pre": {"a": 1, "b": 1}, "next": {"a": 1}})
        out = review("$past(a) |-> b", args)
        self.assertEqual(out["gate"], "unverified")
        self.assertEqual(out["idle"]["status"], "triggered")
        out = review("disable iff (!a) b |=> a", args)
        self.assertEqual(out["gate"], "disable_only")
        self.assertEqual(out["idle"]["status"], "disabled")

    def test_reset_and_cancellation(self):
        args = dict(scope={"active": "a", "reset": "rn", "reset_active": 0},
                    healthy={"pre": {"a": 1, "rn": 1, "kick": 1},
                             "next": {"rn": 0, "done": 0}})
        for expr, status in (("!rn", "guarded"), ("rn == 0 || kill", "guarded"),
                             ("!rn && kill", "unverified"), ("rn", "opposite"),
                             ("kill", "missing"), ("1 || rn", "always_disabled")):
            prop = f"disable iff ({expr}) kick |=> done"
            self.assertEqual(review(prop, args)["reset"], status)
        self.assertEqual(review("kick |=> done", args)["reset"], "missing")
        prop = "disable iff (!rn) kick |=> done"
        idle = review(prop, args)["idle"]
        self.assertEqual(idle["status"], "triggered")
        self.assertEqual(idle["result"], "disabled")
        del args["healthy"]["next"]["rn"]
        self.assertEqual(review(prop, args)["idle"]["result"], "unknown")
        del args["healthy"]["pre"]["rn"]
        args["assume_enabled"] = True
        self.assertEqual(review(prop, args)["idle"]["status"], "unknown")
        for n, expected in ((0, "never_disabled"), (1, "always_disabled")):
            out = review(f"disable iff ({n}) kick |=> done", {})
            self.assertEqual(out["reset"], expected)
            self.assertEqual(out["status"], "risk")

    def test_clock_binds_only_to_unambiguous_selected_pre_edge(self):
        args = {"assertion": {"line": 1}}
        prop = "p: assert property (@(posedge c) take |=> done);"
        for rows, expected in (
            ([row(), row(2, "other")], "matched"),
            ([row(clock="other"), row(2)], "mismatch"),
            ([row(edge="falling"), row(2)], "mismatch"),
            ([row(), row(clock="other")], "unverified"),
            ([row(sample="post")], "unverified"),
            ([row(other="domain=other")], "unverified"),
            ([row(other="rst_n=0")], "unverified"),
            ([dict(row(), clipped=True)], "unverified"),
            ([dict(row(), text="ps=4 BUS scope=node clock=c sample=pre")], "unverified"),
            ([], "unverified"),
        ):
            result = review(prop, args, samples=rows)
            self.assertEqual(result["clock"], expected, rows)
            self.assertNotIn("idle", result)
        for field in ({"edge": "negedge"}, {"clock": "C"}):
            mismatch = review(prop, {"scope": dict(field, active="take")})
            self.assertEqual(mismatch["clock"], "mismatch")
        self.assertEqual(review("take |-> q", args, samples=[row()])["clock"], "implicit")

    def test_do_not_coerce_vector_or_constant_controls(self):
        for decl in ("logic [1:0] a", "logic signed a", "localparam logic a=1",
                     "logic a [1:0]"):
            facts = assertion_declarations.scan(f"module m; {decl}; endmodule")
            out = review("a |=> q", {"scope": {"active": "a"}}, scanned=facts)
            self.assertEqual(out["status"], "unknown", decl)
            self.assertNotIn("idle", out)
        for sample in ({"a": 2}, {"a": "8'd1"}, {"a[0]": 1}, {"a": "1'sh1"}):
            result = review("a |=> q", {"scope": {"active": "a"}, "healthy": sample})
            self.assertEqual(result["status"], "unknown", sample)
        for unsupported in ("", "fire |=> ##4 data", "a |-> " + "x" * 1024):
            self.assertEqual(review(unsupported, {})["status"], "unknown")

    def test_unknown_operands_preserve_source_and_caller_limits(self):
        args = {"scope": {"active": "a"}, "healthy": {"b": 1}}
        for expr in ("b |-> $past($past(a))", "b |-> 512'd0"):
            out = review(expr, args)
            self.assertEqual(out["idle"]["source"], "synthetic")
            self.assertEqual(out["idle"]["result"], "unknown")
        args["healthy"] = {"v" + str(i): 1 for i in range(32)}
        out = review("v0 |-> v1", args)
        self.assertEqual(out["idle"]["status"], "unknown")
        self.assertEqual(len(args["healthy"]), 32)
        self.assertNotIn("a", args["healthy"])

    def test_synthetic_failure_does_not_change_protocol_verdict(self):
        spec = dict(active="running", enable="cfg", clock="c", edge="posedge")
        prop = "@(posedge c) cfg |-> running"
        params = dict(assertion=dict(line=1, operator="|->", property_text=prop),
                      scope=spec, healthy=dict(running=1, cfg=1))
        with TemporaryDirectory() as folder:
            path = Path(folder, "sample.log")
            path.write_text(row()["text"] + "\n", encoding="utf-8")
            reader = SimpleNamespace()
            protocol.attach(reader, path)
            request = {"answer_review": params}
            out = protocol.invoke(reader, "transaction_chain", request)
            self.assertEqual(out["assertion_scope"]["clock"], "matched")
            self.assertEqual(out["assertion_scope"]["idle"]["result"], "violated")
            self.assertEqual(out["semantics"]["healthy"], "satisfied")
            self.assertEqual(out["status"], "review_required")
            self.assertFalse(out["submission"]["conflicts"])
            params["healthy"]["running"] = 0
            out = protocol.invoke(reader, "transaction_chain", request)
            self.assertEqual(out["assertion_scope"]["idle"]["source"], "caller_healthy")
            self.assertEqual(out["semantics"]["healthy"], "violated")
            self.assertEqual(out["status"], "contradicted")
            self.assertIn("semantics", out["submission"]["conflicts"])


if __name__ == "__main__":
    unittest.main()
