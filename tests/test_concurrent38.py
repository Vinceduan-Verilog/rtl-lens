"""Keep one accepted nonmember event fixed while varying the state effect."""

import copy
import unittest
from types import SimpleNamespace

import assertion_candidates
import assertion_concurrency
import assertion_context
import assertion_semantics


_PROPERTY = """property p_retire;
    @(posedge unit_clk) disable iff (!reset_n)
    (accept && group_running && code == SUCCESS && pending[slot])
        |-> group_members[slot];
endproperty
check_retire: assert property (p_retire) else $error("wrong owner", slot);"""
_DRAFT = "~~~sv\n" + _PROPERTY + "\n~~~"
_SCOPE = dict(active="group_running", clock="unit_clk", edge="posedge",
              reset="reset_n", reset_active=0)
_LEGAL = dict(accept=1, reset_n=1, group_running=1, slot=2, pending="8'h0c",
              group_members="8'h08", code=1, SUCCESS=1, credits="8'h02")


def candidate(text=_DRAFT, **args):
    item, = assertion_candidates.review(text, args)["items"]
    return item


class ConcurrentEffectTests(unittest.TestCase):
    def test_same_nonmember_precondition_two_next_states(self):
        result = assertion_candidates.review(_DRAFT)
        self.assertEqual(result["conflicts"], 0)
        item, = result["items"]
        self.assertEqual((item["scenario"], item["healthy"]),
                         ("concurrent_nonmember", "not_supplied"))
        effect = item["effect"]
        self.assertTrue(effect["synthetic"])
        self.assertEqual((effect["kind"], effect["legality"]), ("membership_only", "unverified"))
        self.assertEqual(effect["check"], "group_members[slot]")
        self.assertNotEqual(effect["returning_index"], effect["other_member"])
        self.assertIn("abstract", effect["action"])
        # Independently check a concrete register on the same input. The
        # original accepts neither state, even after fixing the update.
        suggested = _PROPERTY.replace("|-> group_members[slot]",
                                      "&& !group_members[slot] |=> $stable(credits)")
        for label, credit in (("hold", "8'h02"), ("change", "8'h03")):
            sample = {"pre": _LEGAL, "next": dict(reset_n=1, credits=credit)}
            pair = {
                name: assertion_semantics.review(prop, sample)["healthy"]
                for name, prop in (("original", _PROPERTY), ("stability", suggested))
            }
            self.assertEqual(effect["trials"][label], pair)
            self.assertEqual(pair["original"], "violated")
            self.assertEqual(pair["stability"], "satisfied" if label == "hold" else "violated")
        fixed = candidate("~~~sv\n" + suggested + "\n~~~", healthy=sample)
        self.assertNotIn("effect", fixed)
        self.assertEqual(fixed["healthy"], "violated")

    def test_synthetic_control_never_counts_as_caller_trace(self):
        for membership, verdict in (("8'h0c", "satisfied"), ("8'h08", "violated")):
            trace = {"pre": dict(_LEGAL, group_members=membership),
                     "next": dict(reset_n=1, credits="8'h02")}
            before = copy.deepcopy(trace)
            item = candidate(healthy=trace, scope=_SCOPE)
            self.assertEqual(item["healthy"], verdict)
            self.assertEqual(item["effect"]["returning_index"], 2)
            self.assertEqual(item["effect"]["other_member"], 3)
            self.assertEqual(item["effect"]["legality"], "unverified")
            self.assertEqual(trace, before)

    def test_disabled_vacuous_incomplete_samples(self):
        for updates in ({"reset_n": 0}, {"accept": 0}, {"group_running": 0},
                        {"code": 0}, {"pending": "8'h08"}, {"slot": 99}):
            with self.subTest(updates=updates):
                self.assertNotIn("effect", candidate(healthy=dict(_LEGAL, **updates)))
        partial = dict(_LEGAL)
        del partial["reset_n"]
        item = candidate(healthy=partial, assume_enabled=True)
        self.assertEqual(item["healthy"], "unknown")
        self.assertNotIn("effect", item)

    def test_clock_reset_scope_and_layout_must_agree(self):
        for change in (dict(clock="other_clk"), dict(edge="negedge"), dict(reset_active=1),
                       dict(active_value=0), dict(active="other_running")):
            with self.subTest(change=change):
                item = candidate(scope=dict(_SCOPE, **change), healthy=_LEGAL)
                self.assertNotIn("effect", item)
        missing = candidate(module="unknown")
        self.assertNotIn("effect", missing)
        for layout in ("logic [0:7] group_members", "logic group_members[2:2]",
                       "logic [2:0] group_members[1:7]"):
            reader = SimpleNamespace(call=lambda *_: {
                "text": "module q; logic [7:0] pending; logic [2:0] slot; "
                        + layout + "; endmodule", "file": "q.sv"})
            out = assertion_context.inspect(reader, dict(module="q"), _PROPERTY)
            self.assertNotIn("effect", out["examples"])

    def test_input_constraints_and_state_properties_are_distinct(self):
        for check in ("owners[k]", "owners[k] == 1'b1", "1 === owners[k]", "0 != owners[k]"):
            with self.subTest(check=check):
                item = candidate("busy && rsp_valid && rsp_ready |-> " + check)
                self.assertEqual(item["effect"]["check"], "owners[k]")
        for text in (
                "active && done && owners[i] |-> owners[i]",
                "active && done && is_owner |-> owners[i]",
                "active && done && !owner_miss |-> owners[i]",
                "active && done && i == OWNER |-> owners[i]",
                "active && done && members[i] |-> owners[i]",
                "active && not_done |-> owners[i]",
                "active && response_code |-> owners[i]",
                "active && completion_count |-> owners[i]",
                "active && exclusive && done |-> owners[i]",
                "owner_done && busy |-> members[i]",
                "active && foo_valid && bar_ready |-> owners[k]",
                "active && rsp_valid && !rsp_ready |-> owners[k]",
                "active && done |=> owners[i]", "active && done |-> !owners[i]",
                "active && done |-> count == $past(count)",
                "active && done |-> owners[i] && updated",
                "active && done && !owners[i] |=> $stable(total)",
                "active && done && !owners[i] |=> total == $past(total)",
                "active && done && live[j] |-> owners[i]",
                "active && done && pending[i] |-> another_map[i]",
                "反例 \x60active && done |-> owners[i]\x60"):
            with self.subTest(text=text):
                self.assertNotIn("effect", candidate(text))

    def test_binding_diagnostics_and_alternatives_do_not_cross(self):
        summary = assertion_context.inspect(None, {}, _PROPERTY)
        self.assertIn("effect", summary["examples"])
        for bad in ("assert property (other)", "assert property (@(posedge x) p_retire)",
                    "assert property (disable iff (rst) p_retire)"):
            out = assertion_context.inspect(None, {}, _PROPERTY.replace("assert property (p_retire)", bad))
            self.assertNotIn("effect", out["examples"])
        for bad in ("call()", "$error(bad())", '$error("x"); action()', '$error("@(negedge c)")'):
            prop = _PROPERTY.replace('$error("wrong owner", slot)', bad)
            self.assertNotIn("effect", assertion_context.inspect(None, {}, prop)["examples"])
        ok = "busy && done && !owners[i] |=> $stable(n)"
        good, bad = assertion_candidates.review(f"~~~sv\n{ok}\n~~~\n" + _DRAFT)["items"]
        self.assertNotIn("effect", good)
        self.assertIn("effect", bad)

    def test_advice_is_fixed_and_identifiers_are_data_only(self):
        effect = candidate()["effect"]
        text = assertion_concurrency.advice(effect)
        self.assertIn("|=>", text)
        self.assertLessEqual(len(text), 120)
        self.assertNotIn(effect["mask"], text)
        self.assertNotIn(effect["index"], text)
        self.assertEqual(text, assertion_concurrency.advice(dict(effect, action="replace", index="secret")))
        for other in ({}, None, dict(kind="independent_masks")):
            self.assertEqual(assertion_concurrency.advice(other), "")


if __name__ == "__main__":
    unittest.main()
