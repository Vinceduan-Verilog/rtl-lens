"""Synthetic stalls. A nearby observation is not an inferred clock or cause."""

import json
import unittest
from copy import deepcopy
from unittest.mock import patch

import early_state
import reverse_transaction
import stalled_state
import test_submission31
from test_early_state40 import probe
from test_reverse_transaction import rows


def offer(t, cursor, choice, mask, accept=0):
    return probe(t, f"issue_valid=1 issue_accept={accept} head={cursor} "
                    f"winner_idx={choice} eligible_mask={mask}")


HOLD = offer(1, 4, 2, 4)
SAME = offer(2, 5, 2, 4)
TURN = offer(3, 0, 1, 6)
USE = offer(4, 2, 2, 6, 1)


class StalledState(unittest.TestCase):
    def test_numbered_cursor_and_explicit_waits_not_elapsed_cycles(self):
        samples = [offer(5 * i, (5 - i) % 8, i % 3, 7, int(i == 12))
                   .replace("head=", "cursor_2=") for i in range(1, 13)]
        item = early_state.review(rows(*samples))["items"][0]
        turns = item["turns"]
        self.assertEqual(turns["decrease"], [1, 2])
        self.assertEqual(turns["wait_samples"], [1, 2, 3, 4, 8, 9, 10, 11])
        self.assertEqual(turns["omitted_waits"], 3)
        self.assertEqual(turns["next_accept"], 12)
        self.assertNotIn("cycles", turns)
        samples[7] += " cancel=1"
        first = early_state.review(rows(*samples))["items"][0]["turns"]
        self.assertNotIn("next_accept", first)
        self.assertNotIn(8, first["wait_samples"])

    def test_first_change_and_intermediate_turns(self):
        data = rows(HOLD, SAME, TURN, USE)
        saved = deepcopy(data)
        report = early_state.review(data, "L4 出错")
        self.assertEqual(data, saved)
        item, = report["items"]
        self.assertEqual((item["field"], item["before_line"], item["line"]), ("head", 1, 2))
        self.assertEqual((item["later_line"], report["status"], report["partial"]), (4, "inspect", True))
        turns = item["turns"]
        self.assertEqual(turns["same_choice"], [1, 2])
        for key in ("changed_choice", "single_to_many", "decrease"):
            self.assertEqual(turns[key], [2, 3])
        self.assertEqual(turns["missing"], [1, 2, 3])
        self.assertEqual((turns["mask"], turns["choice"]), ("eligible_mask", "winner_idx"))
        hint = early_state.hint(report)
        self.assertIn("回绕条件", hint)
        self.assertIn("掩盖", hint)
        self.assertNotIn("下一拍", hint)
        self.assertEqual(hint.count("L2/L3"), 1)

    def test_same_candidate_can_precede_the_first_state_change(self):
        report = early_state.review(rows(HOLD, offer(2, 4, 2, 4), TURN, USE), "L4 失败")
        item, = report["items"]
        self.assertEqual((item["before_line"], item["line"]), (2, 3))
        self.assertEqual(item["turns"]["same_choice"], [1, 2])
        self.assertEqual(item["turns"]["changed_choice"], [2, 3])

    def test_post_and_pre_are_independent_no_adjacency_claim(self):
        data = rows(HOLD, probe(1, "head=5", "post"), SAME,
                    probe("2.01", "head=0", "post"), offer(200, 0, 1, 6))
        item, = early_state.review(data, "L5 错值")["items"]
        self.assertEqual((item["sample"], item["timing"]), ("post", "same_tick"))
        turns = item["turns"]
        self.assertEqual(turns["decrease"], [3, 4])
        self.assertEqual(turns["same_choice"], [1, 3])
        self.assertEqual(turns["changed_choice"], [3, 5])
        self.assertNotIn("cycles", turns)

    def test_multifield_ambiguity_and_candidate_mask(self):
        for a, b in [(HOLD, TURN), (HOLD, offer(2, 5, 2, 6))]:
            item, = early_state.review(rows(a, b))["items"]
            self.assertEqual(item["field"], "head")
            self.assertEqual(item["turns"]["single_to_many"], [1, 2])
        for first, last in [("extra=0", "extra=1"), ("other_ptr=0", "other_ptr=1"),
                            ("pick=0", "pick=1")]:
            self.assertFalse(early_state.review(rows(HOLD + " " + first, TURN + " " + last)))
        self.assertFalse(early_state.review(rows(HOLD, offer(2, 4, 2, 6))))

    def test_no_turn_across_boundary_or_ambiguous_sample(self):
        for bad in [TURN.replace("issue_", "peer_"), TURN.replace("accept", "ready"),
                    TURN.replace("winner_idx=1", "winner_idx=x"), TURN + " choice=1",
                    TURN + " issue_fire=1", TURN + " txn=5", TURN + " cycle=9",
                    TURN.replace("clock=k", "clock=j"), TURN + " rst_n=x", TURN + " start=1"]:
            with self.subTest(bad=bad):
                item, = early_state.review(rows(HOLD, SAME, bad, USE), "L1 阻塞")["items"]
                self.assertEqual(item["turns"]["same_choice"], [1, 2])
                self.assertNotIn("changed_choice", item["turns"])
                self.assertNotIn("single_to_many", item["turns"])
        for gap in ("ns=2.1 RESET", "invalid", probe("2.3", "head=x", "post"), SAME):
            result = early_state.review(rows(HOLD, SAME, gap, TURN, USE), "L1 阻塞")
            self.assertFalse(any("changed_choice" in x.get("turns", {}) for x in result.get("items", [])))
        for bad in (TURN.replace("issue_", "other_"), TURN + " issue_fire=1",
                    TURN + " issue_ready=0", TURN.replace("accept=0", "accept=x")):
            self.assertFalse(early_state.review(rows(HOLD, bad)), bad)

    def test_release_then_competition_is_only_a_mask_observation(self):
        data = rows(HOLD, offer(2, 5, 2, 4, 1), offer(3, 0, 1, 6, 1), USE)
        turns = early_state.review(data)["items"][0]["turns"]
        self.assertEqual(turns["single_to_many"], [2, 3])
        self.assertNotIn("changed_choice", turns)
        self.assertNotIn("decrease", turns)
        earlier = early_state.review(data, "L2 失败")["items"][0]["turns"]
        self.assertNotIn("single_to_many", earlier)
        burst = rows(HOLD, offer(2, 5, 2, 4, 1), offer(3, 0, 1, 2, 1), USE)
        turns = early_state.review(burst)["items"][0]["turns"]
        self.assertEqual(turns["single_to_many"], [3, 4])
        self.assertNotIn("changed_choice", turns)

    def test_soft_citation_gaps_and_no_untrusted_feedback(self):
        data = rows(HOLD, SAME, TURN, USE)
        text = "L1 阻塞，L2 阻塞期间状态改变。L4 失败"
        report = early_state.review(data, text)
        self.assertEqual(report["missing_lines"], [])
        self.assertEqual(report["items"][0]["turns"]["missing"], [3])
        self.assertIn("L3", early_state.hint(report))
        self.assertFalse(early_state.hint(early_state.review(data, text + "\nL3 候选变化")))
        for unsafe in ([1, True], [2, 1], [0, 1], ["unsafe", 3], [1, 1], [1, 1 << 55]):
            self.assertFalse(stalled_state.hint(dict(choice="unsafe", same_choice=unsafe)))

    def test_bounded_repeated_observations(self):
        data = rows(*(offer(i, i % 16, i % 2, i % 2 + 2) for i in range(1, 513)))
        result = early_state.review(iter(data), "L512 错误")
        self.assertLess(len(json.dumps(result)), 1300)
        self.assertEqual(result["items"][0]["turns"]["decrease"], [15, 16])
        self.assertEqual(result["items"][0]["turns"]["changed_choice"], [1, 2])

    def test_second_stall_after_many_transfers_keeps_its_own_lines(self):
        data = rows(HOLD, SAME, *(offer(i, 5, 2, 4, 1) for i in range(3, 302)),
                    offer(302, 5, 2, 4), offer(303, 0, 1, 6), offer(304, 1, 1, 6, 1))
        window = reverse_transaction._window(data)
        for text in ("", "L304 失败"):
            with patch("reverse_transaction._window", side_effect=AssertionError):
                result = early_state.review(data, text, window_index=window)
            first, last = result["items"]
            self.assertEqual(first["turns"]["same_choice"], [1, 2])
            self.assertNotIn("decrease", first["turns"])
            self.assertNotIn("single_to_many", first["turns"])
            for name in ("decrease", "changed_choice", "single_to_many"):
                self.assertEqual(last["turns"][name], [302, 303])
            hint = early_state.hint(result)
            self.assertIn("L1/L2", hint)
            self.assertIn("L302/L303", hint)
        early, = early_state.review(data, "L301 失败", window_index=window)["items"]
        self.assertEqual(early["turns"]["missing"], [1, 2])

    def test_prefer_decrease_over_later_routine_stalls_with_linear_work(self):
        samples = []
        for i in range(1, 510, 3):
            samples += [offer(i, 5, 2, 4),
                        offer(i + 1, 0, 1, 6) if i == 301 else offer(i + 1, 6, 2, 4),
                        offer(i + 2, 6, 2, 4, 1)]
        data = rows(*samples)
        with patch("stalled_state._controls", wraps=stalled_state._controls) as controls:
            first, later = early_state.review(data)["items"]
            self.assertLess(controls.call_count, 5 * len(data))
        self.assertEqual(first["before_line"], 1)
        self.assertEqual(later["turns"]["decrease"], [301, 302])
        # Each task begins its own history. Keep sampled results separate.
        tasks = rows(*(s + (" start=1" if n % 3 == 0 else "") for n, s in enumerate(samples)))
        report = early_state.review(tasks)
        self.assertEqual(len(report["items"]), 3)
        self.assertIn(302, [x["line"] for x in report["items"]])
        self.assertGreater(report["omitted"], 100)

    def test_multiple_pointer_moves_and_selection_first(self):
        data = rows(offer(1, 5, 2, 4), offer(2, 4, 2, 4),
                    offer(3, 5, 2, 4), offer(4, 0, 1, 6))
        item, = early_state.review(data)["items"]
        self.assertEqual(item["turns"]["decrease"], [1, 2])
        self.assertEqual(item["turns"]["later_change"], [3, 4])
        data = rows(offer(1, 5, 2, 4), offer(2, 5, 1, 6), offer(3, 0, 0, 7))
        item, = early_state.review(data)["items"]
        self.assertEqual(item["field"], "winner_idx")
        self.assertEqual(item["turns"]["pointer"], "head")
        self.assertEqual(item["turns"]["decrease"], [2, 3])

    def test_instances_and_partial_or_post_gates_do_not_mix(self):
        for key in ("instance", "inst", "instance_id", "inst_id"):
            for a, b in (("u0", "u1"), ("0", "1"), ("x", "x"), ("u0", None)):
                with self.subTest(key=key, a=a, b=b):
                    first = HOLD + f" {key}={a}"
                    last = TURN + (f" {key}={b}" if b else "")
                    self.assertFalse(early_state.review(rows(first, last)))
        for phase, fields in (("pre", "peer_accept=0"), ("post", "peer_valid=1 peer_accept=0"),
                              ("post", "issue_valid=1 peer_accept=0"), ("post", "cancel=1")):
            point = probe("2.1", fields + " head=0", phase)
            self.assertFalse(early_state.review(rows(HOLD, point)))
            lead = early_state.review(rows(HOLD, SAME, point, TURN, USE))["items"][0]
            self.assertNotIn("post_line", lead)
            self.assertNotIn("decrease", lead["turns"])
        same = probe("1.1", "issue_valid=0 issue_accept=1 head=0", "post")
        self.assertEqual(early_state.review(rows(HOLD, same))["items"][0]["value"], "0x0")

    def test_explicit_unknown_mask_and_task_end_are_not_missing_fields(self):
        for flag in ("cancel=1", "abort=1", "done=1"):
            self.assertFalse(early_state.review(rows(HOLD, TURN + " " + flag)))
        for field in ("eligible_mask=x", "eligible_mask=z", "cancel=1"):
            gap = probe("2.1", field, "post")
            lead, = early_state.review(rows(HOLD, SAME, gap, TURN, USE), "L1 阻塞")["items"]
            self.assertNotIn("changed_choice", lead["turns"])
            self.assertNotIn("post_line", lead)
        gap = probe("2.1", "status=1", "post")
        lead, = early_state.review(rows(HOLD, SAME, gap, TURN, USE))["items"]
        self.assertEqual(lead["turns"]["changed_choice"], [2, 4])
        sparse = rows(HOLD, SAME, gap, TURN, USE)
        del sparse[2]
        first, last = early_state.review(sparse)["items"]
        self.assertEqual(first["turns"]["same_choice"], [1, 2])
        self.assertEqual(last["before_line"], 4)

    def test_public_review_retains_leads_without_contradiction(self):
        raw = "\n".join([HOLD, SAME, TURN, USE, ""])
        for brief in (False, True):
            result = test_submission31.Submission.ask(self, raw, draft="L4 失败", brief=brief)
            self.assertNotEqual(result["status"], "contradicted")
            self.assertEqual(result["early_state"]["items"][0]["turns"]["decrease"], [2, 3])
