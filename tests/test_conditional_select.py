"""Exercise clocked conditional updates through the public answer_review tool."""

import unittest

import test_submission31


_TRACE = (
    "ns=2 PULSE scope=u clock=clk edge=posedge sample=pre cycle=1 req=1 take=1 bank=0 id=2\n"
    "ns=4 PULSE scope=u clock=clk edge=posedge sample=pre cycle=2 req=0 take=0 bank=1 id=1\n"
)
_PINNED = "buf0[$past(bank)][$past(id)]"
_PROP = ("@(posedge clk) req |=> " + _PINNED +
         " == ($past(take) ? ($past(pos) + 4'd1) : $past(buf0[bank][id]))")
_OLD = "buf0[0][2]"


def _sample(take, pos, result, decoy):
    # Reverse both the selector and the branch at the evaluation edge.
    return {
        "pre": {"req": 1, "take": take, "bank": 0, "id": 2, "pos": f"4'd{pos}", _OLD: "4'd5"},
        "next": {"req": 0, "take": 1 - take, "bank": 1, "id": 1, "pos": "4'd8",
                 _OLD: f"4'd{result}", "buf0[1][1]": f"4'd{decoy}",
                 "buf0[1][2]": f"4'd{decoy}", "buf0[0][1]": f"4'd{decoy}"},
    }


def _review(sample, prop=_PROP, *, explicit=False):
    if explicit:
        args = dict(assertion=dict(line=1, operator="|=>", property_text=prop))
    else:
        args = dict(draft=f"~~~sv\nassert property ({prop});\n~~~")
    return test_submission31.Submission().ask(_TRACE, healthy=sample, **args)


class ConditionalSelect(unittest.TestCase):
    def test_accept_wrap_and_block_with_opposite_branch_as_control(self):
        for take, pos, correct, wrong in ((1, 15, 0, 5), (1, 6, 7, 5), (0, 6, 5, 7)):
            with self.subTest(take=take, pos=pos):
                out = _review(_sample(take, pos, correct, wrong))
                self.assertEqual(out["inputs"]["status"], "complete")
                self.assertEqual(out["semantics"]["healthy"], "satisfied")
                self.assertNotIn("index_check", out["semantics"])
                self.assertEqual(out["candidates"]["items"][0]["healthy"], "satisfied")
                self.assertNotIn("first_sampled", out["assertion_edge"])
                # A new slot happens to contain the expected value. The old one is wrong.
                bad = _review(_sample(take, pos, wrong, correct))
                self.assertEqual(bad["semantics"]["healthy"], "violated")
                self.assertEqual(bad["status"], "contradicted")
                self.assertEqual(bad["candidates"]["conflicts"], 1)

    def test_reselecting_either_dimension_changes_the_check(self):
        sample = _sample(0, 6, 5, 7)
        for target, selected in (("buf0[bank][$past(id)]", "buf0[1][2]"),
                                 ("buf0[$past(bank)][id]", "buf0[0][1]"),
                                 ("buf0[bank][id]", "buf0[1][1]")):
            with self.subTest(target=target):
                sem = _review(sample, _PROP.replace(_PINNED, target))["semantics"]
                self.assertEqual(sem["healthy"], "violated")
                self.assertEqual(sem["index_check"], dict(
                    status="changed", prior="pre." + _OLD, current="next." + selected))

    def test_unselected_arm_does_not_create_a_selector_conflict(self):
        # The comparison uses the prior cell only on a stall.
        moving = _PROP.replace(_PINNED, "buf0[bank][id]")
        out = _review(_sample(1, 6, 5, 7), moving)
        self.assertEqual(out["semantics"]["healthy"], "satisfied")
        self.assertNotIn("index_check", out["semantics"])

    def test_wider_hold_arm_preserves_the_update_carry(self):
        sample = _sample(1, 15, 0, 5)
        # Widen only the inactive arm. The selected sum now yields 16, not zero.
        hold = "$past(buf0[bank][id])"
        wide = _PROP.replace(hold, f"5'({hold})")
        self.assertEqual(_review(sample, wide)["semantics"]["healthy"], "violated")
        sample["pre"][_OLD] = "5'd5"
        for value, verdict in (("5'd16", "satisfied"), ("5'd0", "violated")):
            sample["next"] = {_OLD: value}
            self.assertEqual(_review(sample)["semantics"]["healthy"], verdict)

    def test_explicit_property_needs_no_live_selector(self):
        sample = _sample(1, 15, 0, 5)
        sample["next"] = {_OLD: "4'd0"}
        out = _review(sample, explicit=True)
        self.assertEqual(out["inputs"]["missing"], [])
        self.assertEqual(out["semantics"]["healthy"], "satisfied")

    def test_missing_required_fields_cannot_be_filled_from_other_edges_or_the_log(self):
        for take, phase, name in ((1, "pre", "take"), (1, "pre", "pos"), (1, "pre", "bank"),
                                  (0, "pre", "id"), (0, "pre", _OLD), (0, "next", _OLD),
                                  (1, "pre", _OLD), (0, "pre", "pos")):
            with self.subTest(take=take, phase=phase, name=name):
                sample = _sample(take, 6, 7 if take else 5, 5)
                del sample[phase][name]
                out = _review(sample)
                self.assertEqual(out["semantics"]["healthy"], "unknown")
                self.assertIn(f"{phase}.{name}", out["inputs"]["missing"])
                self.assertEqual(out["candidates"]["conflicts"], 0)

    def test_unsized_data_is_not_a_width_for_either_branch(self):
        # Even a numerically plausible answer needs the result type of both arms.
        for take in (0, 1):
            sample = _sample(take, 6, 7 if take else 5, 5)
            sample["next"] = {_OLD: sample["next"][_OLD]}
            sample["pre"]["pos"] = 6
            self.assertEqual(_review(sample)["semantics"]["healthy"], "unknown")
            sample["pre"]["pos"] = "4'd6"
            sample["pre"][_OLD] = 5
            sample["next"] = {_OLD: 7 if take else 5}
            self.assertEqual(_review(sample)["semantics"]["healthy"], "unknown")

    def test_no_request_is_vacuous_even_with_a_bad_result(self):
        sample = _sample(1, 15, 5, 0)
        sample["pre"]["req"] = 0
        self.assertEqual(_review(sample)["semantics"]["healthy"], "vacuous")
