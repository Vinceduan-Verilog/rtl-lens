"""Synthetic hypotheses must be reproducible and never certify a legal trace."""

import unittest

import assertion_declarations
import assertion_inputs
import assertion_semantics
from assertion_examples import review


class ExamplesTests(unittest.TestCase):
    def probe(self, text, kind, outcome="violated", **kwargs):
        result = review(text, **kwargs)
        self.assertTrue(result["synthetic"])
        self.assertEqual(result["status"],
                         "candidate" if outcome == "violated" else "no_witness", result)
        self.assertGreater(result["triggered"], 0)
        probe = result["examples"][0]
        self.assertEqual(probe["kind"], kind)
        self.assertEqual(probe["result"], outcome)
        self.assertTrue(probe["assumption"])
        sample = probe["sample"]
        self.assertEqual(assertion_semantics.review(text, sample)["healthy"], outcome)
        return sample

    def test_signed_field(self):
        prefix = "en |-> out == {16'd0,base} + "
        sample = self.probe(prefix + "$signed(params[3][31:16])", "negative_offset")
        self.assertEqual(sample["pre"]["params[3]"], "32'hffff0000")
        self.assertEqual(sample["pre"]["out"], "32'h1")
        good = prefix + "{{16{params[3][31]}},params[3][31:16]}"
        self.assertEqual(assertion_semantics.review(good, sample)["healthy"], "satisfied")
        self.probe(good, "negative_offset", "satisfied")

    def test_carry_vs_context(self):
        text = "en |-> q[63:32] == 0 && a + cfg[2][63:32] == q[31:0]"
        sample = self.probe(text, "carry")
        self.assertEqual(sample["pre"]["q"], "64'h100000000")
        self.assertEqual(sample["pre"]["a"], "32'hffffffff")
        self.assertEqual(sample["pre"]["cfg[2]"], "64'h100000000")
        good = "en |-> q == a + cfg[2][63:32]"
        self.assertEqual(assertion_semantics.review(good, sample)["healthy"], "satisfied")
        self.probe(good, "carry", "satisfied", healthy=sample)

    def test_previous_edge_and_cast_order(self):
        prop = "en |=> q == $past(base) + $signed(16'($past(x)))"
        source = "module m; logic [15:0] q, base; logic [7:0] x; endmodule"
        scan = assertion_declarations.scan(source)
        sample = self.probe(prop, "negative_offset", declarations=scan)
        self.assertEqual(sample["next"], {"q": "16'h1"})
        self.assertEqual(sample["pre"]["x"], "8'hff")
        good = "en |=> q == $past(base) + 16'($signed($past(x)))"
        self.probe(good, "negative_offset", "satisfied", declarations=scan)

    def test_independent_masks(self):
        text = "go && busy[i] |-> member[i]"
        supplied = {"go": 1, "busy": "4'h2", "member": "4'h2", "i": 1}
        sample = self.probe(text, "independent_masks", healthy=supplied)
        self.assertEqual(sample["pre"]["member"], "4'h1")
        self.assertEqual(supplied["member"], "4'h2")
        self.assertEqual(review(text, supplied)["supplied_result"], "satisfied")
        self.assertFalse(review("go && busy[i] |-> busy[i]")["examples"])
        self.assertFalse(review("go && busy[i] |-> member[j]")["examples"])
        self.assertFalse(review("go && busy[i] && member[i] |-> member[i]")["examples"])
        self.probe("v && r |-> a && b", "independent_transfers")
        self.assertFalse(review("v && r |-> flag")["examples"])

    def test_held_state_and_reset(self):
        for check in ("$stable(q)", "q == $past(q)"):
            text = "disable iff (!nrst) go && !mask[i] |=> " + check
            example = self.probe(text, "hold", "satisfied")
            self.assertEqual(example["pre"]["q"], example["next"]["q"])
            self.assertEqual(example["next"]["nrst"], "1'h1")
        for text in ("0 |=> $stable(d)", "disable iff (kill) kill |=> $stable(d)"):
            self.assertFalse(review(text)["triggered"])

    def test_array_and_constants(self):
        src = """module core;
        logic [7:0] base;
        logic [15:0] d;
        logic [23:0] cfg [1:3];
        logic [1:0] mode;
        localparam logic [1:0] ACTIVE = 2'd2;
        endmodule"""
        text = "mode == ACTIVE |-> d == base + $signed(cfg[1][7:0])"
        scan = assertion_declarations.scan(src)
        for facts in (scan, assertion_inputs.declarations(src)):
            sample = self.probe(text, "negative_offset", declarations=facts)
            self.assertEqual(sample["pre"]["cfg[1]"], "24'hff")
            self.assertEqual(sample["pre"]["mode"], "2'h2")
            self.assertEqual(sample["pre"]["ACTIVE"], "2'h2")
            replay, info = assertion_inputs.complete(text, sample, src)
            self.assertEqual(info["status"], "complete")
            self.assertEqual(sample, replay)
        self.assertFalse(review(text.replace("cfg[1]", "cfg[0]"), declarations=scan)["examples"])
        self.assertFalse(review("ACTIVE == 0 |=> $stable(d)", declarations=scan)["examples"])

    def test_unsupported_and_limits(self):
        for text in (None, "", "go |=> ##4 q", "start |-> a == b + d[9999999999:0]",
                     "en |-> out == a + $signed(q[256:0])", "go |-> " + "a" * 1100,
                     "x[999999999] |-> y[999999999]", "en |-> q == a + a"):
            self.assertFalse(review(text)["examples"])
        result = review("go |-> " + " && ".join(["a == b + b"] * 20))
        self.assertEqual(result["tried"], 12)
        large = " && ".join(["g" + "z" * 27 + str(i) for i in range(29)])
        result = review(large + " && request[i] |-> permit[i]")
        self.assertEqual(result.get("omitted_result"), "violated")
        self.assertLess(len(str(result)), 500)


if __name__ == "__main__":
    unittest.main()
