"""Failure claims are not triggers, post-state transitions or simulated reports."""

import unittest

import assertion_witness as witness


def row(n, tick, fields, scope="u", clk="clk", edge="posedge", sample="pre", **flags):
    text = (f"ps={tick} BUS scope={scope} clock={clk} edge={edge} "
            f"sample={sample} {fields}")
    return dict(line=n, time=str(tick), text=text, **flags)


def draft(claim, body="take |=> ack", disable="", clock="@(posedge clk)"):
    return f"~~~sv\nassert property ({clock} {disable} {body});\n~~~\n{claim}"


_TRACE = [row(1, 100, "take=1 ack=1 cycle=7"), row(2, 110, "take=0 ack=0 cycle=8")]
_WRONG = "断言在 100 沿触发、120 ps 评估失败"


class WitnessTests(unittest.TestCase):
    def test_wrong_edge_is_not_a_healthy_counterexample(self):
        out = witness.review(draft(_WRONG), _TRACE)
        self.assertEqual(out["status"], "contradicted")
        self.assertEqual(out["issues"][0]["claimed"], "120")
        self.assertEqual(out["issues"][0]["actual"], "110")
        self.assertEqual(out["issues"][0]["trigger_time"], "100")
        self.assertEqual(out["issues"][0]["trigger_line"], 1)
        self.assertEqual(out["issues"][0]["evaluation_line"], 2)
        self.assertEqual(out["issues"][0]["line"], 4)
        self.assertNotIn("healthy", str(out))

    def test_nba_post_is_not_the_next_sample(self):
        rows = [_TRACE[0], row(2, 101, "cycle=8 ack=0", sample="post"),
                row(3, 110, "take=0 ack=1 cycle=8")]
        out = witness.review(draft("断言在 110 ps 失败"), rows)
        self.assertEqual(out["issues"][0]["kind"], "consequent_holds")
        self.assertNotIn("conditional_failure_time", out["issues"][0])

    def test_overlapping_and_non_overlapping(self):
        d = draft("断言在 100 ps 失败", body="take |-> ack")
        self.assertEqual(witness.review(d, _TRACE)["conflicts"], 1)
        t = draft("断言在 100 ps 失败", body="take |-> !ack")
        self.assertEqual(witness.review(t, _TRACE)["items"][0]["status"], "conditional")
        t = draft("断言在 110 ps 失败", body="take |=> $stable(ack)")
        self.assertEqual(witness.review(t, _TRACE)["items"][0]["status"], "conditional")

    def test_sampled_failure_is_not_always_the_first(self):
        rows = _TRACE + [row(3, 120, "cycle=9 take=1"), row(4, 130, "cycle=10 ack=0")]
        first = witness.review(draft("断言首次在 130 失败"), rows)
        self.assertEqual(first["issues"][0]["actual"], "110")
        self.assertEqual(first["issues"][0]["kind"], "earlier_failure")
        other = witness.review(draft("断言在 130 失败"), rows)
        self.assertEqual(other["items"][0]["conditional_failure_time"], "130")
        # Earlier failure doesn't contradict an unobserved later attempt.
        another = witness.review(draft("断言在 150 失败"), rows)
        self.assertEqual(another["items"][0]["status"], "unknown")

    def test_missing_trigger_or_counter_cannot_certify(self):
        for first in ["take=x", "take=0", "take=1", "take=1 cycle=5",
                      "take=1 cycle=8", "take=1 cycle=7 rst_n=0"]:
            with self.subTest(first=first):
                rows = [row(1, 100, first), _TRACE[1]]
                out = witness.review(draft(_WRONG), rows)
                self.assertEqual(out["items"][0]["status"], "unknown")
                self.assertNotIn("conditional_failure_time", out["items"][0])
        n = witness.review(draft(_WRONG), [row(1, 100, "take=1"), _TRACE[1]])["items"][0]
        self.assertEqual(n["trigger_time"], "100")
        self.assertNotIn("evaluation_time", n)

    def test_explicit_trigger_does_not_imply_failure(self):
        item = witness.review(draft(_WRONG, "take |=> missing"), _TRACE)["items"][0]
        self.assertEqual(item["status"], "unknown")
        self.assertNotIn("conditional_failure_time", item)
        self.assertEqual(item["evaluation_time"], "110")

    def test_reset_and_incomplete_context(self):
        for tick in ("100", "105", "110", None):
            extra = dict(line=2, time=tick, text="RESET scope=u")
            out = witness.review(draft(_WRONG), _TRACE, context=_TRACE + [extra])
            self.assertEqual(out["items"][0]["status"], "unknown")
        for disable in ["disable iff (!rst_n)", "disable iff (flush)"]:
            out = witness.review(draft(_WRONG, disable=disable), _TRACE)
            self.assertEqual(out["items"][0]["status"], "unknown")

    def test_no_cross_scope_or_clock_inheritance(self):
        for kw in (dict(clk="aclk"), dict(scope="v"), dict(edge="negedge"), dict(edge=""),
                   dict(sample="post"), dict(clipped=True), dict(weak_time_field=True),
                   dict(unterminated=True), dict(truncated=True)):
            rows = [_TRACE[0], row(2, 110, "cycle=8 ack=0", **kw)]
            with self.subTest(kw=kw):
                self.assertEqual(witness.review(draft(_WRONG), rows)["checked"], 0)
        for extra in [row(3, 120, "take=1", scope="v"), row(3, 110, "ack=0"),
                      row(3, 120, "cycle=8 ack=1")]:
            self.assertEqual(witness.review(draft(_WRONG), _TRACE + [extra])["checked"], 0)

    def test_convert_units_without_rounding(self):
        d = draft("断言在 0.110 ns 失败")
        self.assertEqual(witness.review(d, _TRACE)["items"][0]["status"], "conditional")
        self.assertEqual(witness.review(d, _TRACE, "mixed")["checked"], 0)
        self.assertEqual(witness.review(d, _TRACE, "ticks")["checked"], 0)
        q = draft("原 RTL 在 `110` 的第一帧尾消费沿即可失败")
        self.assertEqual(witness.review(q, _TRACE)["items"][0]["claimed"], "110")

    def test_recommendations_and_uncertain_prose(self):
        for claim in ("断言不会在 110 ps 报错", "断言在 100 沿触发，下一拍失败",
                      "断言在第 5 拍失败", "例如断言在 110 ps 失败",
                      "断言在 0x100 失败", "> 断言在 120 ps 失败",
                      "~~~txt\n断言在 120 ps 失败\n~~~"):
            self.assertEqual(witness.review(draft(claim), _TRACE), {}, claim)
        proposal = "加入下述 SVA：当前 RTL 在 ps=110 沿报错，修正后静默。\n"
        item = witness.review(proposal + draft(""), _TRACE)["items"][0]
        self.assertEqual((item["claimed"], item["line"]), ("110", 1))

    def test_dual_candidates_require_name(self):
        text = """~~~sv
property check_a; @(posedge clk) take |-> ack; endproperty
property check_b; @(posedge clk) take |=> ack; endproperty
~~~
断言在 110 ps 失败。
断言 check_b 在 110 ps 失败。
断言 check_a 在 100 ps 失败。
"""
        items = witness.review(text, _TRACE)["items"]
        self.assertEqual([x["status"] for x in items],
                         ["unknown", "conditional", "contradicted"])
        self.assertEqual(items[1]["candidate_line"], 3)
        self.assertEqual(items[2]["candidate_line"], 2)
        # The primary's inherited clock must not bind an alternative.
        unclocked = text.replace("check_b; @(posedge clk)", "check_b;")
        args = {"scope": {"edge": "posedge", "clock": "clk"}}
        report = witness.review(unclocked, _TRACE, args=args)
        self.assertEqual(report["items"][1]["status"], "unknown")

    def test_explicit_property_without_draft_sva(self):
        assertion = {"property_text": "@(posedge clk) take |=> ack"}
        out = witness.review(_WRONG, _TRACE, args={"assertion": assertion})
        self.assertEqual(out["conflicts"], 1)
        self.assertIsNone(out["issues"][0]["candidate_line"])

    def test_bounded_unknowns(self):
        d = draft("断言在 100 ps 失败。\n" * 10, body="take |=> pkt.value")
        report = witness.review(d, _TRACE)
        self.assertEqual(report["omitted"], 2)
        self.assertEqual(report["unchecked"], 10)
        self.assertEqual(report["conflicts"], 0)

    def test_untrusted_gap_unknown_clock_and_explicit_edge(self):
        rows = [_TRACE[0], dict(_TRACE[1], line=3)]
        self.assertEqual(witness.review(draft(_WRONG), rows)["checked"], 0)
        bare = draft(_WRONG, clock="")
        self.assertEqual(witness.review(bare, _TRACE)["checked"], 0)
        scope = {"scope": {"clock": "clk", "edge": "posedge"}}
        self.assertEqual(witness.review(bare, _TRACE, args=scope)["conflicts"], 1)
        scope["scope"]["edge"] = "negedge"
        self.assertEqual(witness.review(draft(_WRONG), _TRACE, args=scope)["checked"], 0)

    def test_unknown_bit_is_not_an_observation(self):
        for value in ("x", "z", "1'bx", "1'b10"):
            rows = [_TRACE[0], row(2, 110, f"cycle=8 ack={value}")]
            self.assertEqual(witness.review(draft(_WRONG), rows)["checked"], 0)
        # Unknown acknowledgement at the trigger is immaterial to a next-edge check.
        rows = [row(1, 100, "cycle=7 take=1 ack=x"), _TRACE[1]]
        self.assertEqual(witness.review(draft(_WRONG), rows)["conflicts"], 1)

    def test_dense_window_locates_last_attempt(self):
        samples = [row(i, i, f"cycle={i} take=1 ack={int(i < 512)}")
                   for i in range(1, 513)]
        report = witness.review(draft("断言在 512 ps 失败"), samples)
        self.assertEqual(report["items"][0]["conditional_failure_time"], "512")

    def test_earlier_reset_does_not_cancel_new_attempt(self):
        rows = [row(1, 0, "cycle=0 rst_n=0"), dict(_TRACE[0], line=2),
                dict(_TRACE[1], line=3)]
        self.assertEqual(witness.review(draft(_WRONG), rows)["conflicts"], 1)

    def test_non_absolute_and_hypothetical_failures_are_not_claims(self):
        for claim in (
            "如果断言在 100 ps 失败，就排查驱动", "若断言在 100 ps 报错，应查其他模块",
            "断言不再于 100 ps 失败", "断言在 100 ps 未出现失败",
            "断言延迟 100 ps 后失败", "断言在 100 ps 内失败",
            "当时总线在100 ps报错，断言在下一拍才失败", "“断言在 100 ps 失败”是错误的",
            "当时总线在100 ps报错，断言也失败", "断言首次在 100 ps 之后失败",
            "If assertion fails at 100 ps, inspect the clock.",
        ):
            self.assertFalse(witness.review(draft(claim, "take |-> ack"), _TRACE), claim)
        direct = draft("断言在 100 ps 失败", "take |-> ack")
        self.assertEqual(witness.review(direct, _TRACE)["conflicts"], 1)

    def test_invalid_polarity_cannot_hide_duplicate_cycle(self):
        before = row(1, 100, "take=1 ack=0 cycle=1")
        after = row(3, 110, "take=0 ack=0 cycle=2")
        for kw in (dict(edge="bad"), dict(edge=""), dict(sample="unknown"),
                   dict(weak_time_field=True), dict(truncated=True)):
            with self.subTest(**kw):
                extra = row(2, 105, "take=0 ack=1 cycle=2", **kw)
                all_rows = [before, extra, after]
                for trusted in (all_rows, [before, after]):
                    result = witness.review(draft(_WRONG), trusted, context=all_rows)
                    self.assertEqual(result["items"][0]["status"], "unknown")
                    self.assertNotIn("conditional_failure_time", result["items"][0])
        for kw in (dict(edge="bad", scope="sibling"), dict(sample="post"),
                   dict(edge="negedge"), dict(edge="bad", clk="other")):
            rows = [before, row(2, 105, "take=0 ack=1 cycle=2", **kw), after]
            self.assertEqual(witness.review(draft(_WRONG), rows)["conflicts"], 1)

    def test_first_failure_is_relative_to_reset(self):
        rows = _TRACE + [
            row(3, 120, "reset=1"), row(4, 130, "reset=0 cycle=0 take=1 ack=0"),
            row(5, 140, "reset=0 cycle=1 take=0 ack=0"),
        ]
        result = witness.review(draft("复位后断言首次在 140 ps 失败"), rows)
        self.assertEqual(result["conflicts"], 0)
        self.assertEqual(result["items"][0]["conditional_failure_time"], "140")

    def test_cancel_between_ticks_even_on_other_clock(self):
        d = draft(_WRONG, disable="disable iff (cancel)")
        before = row(1, 100, "take=1 cycle=1 cancel=0")
        after = row(3, 110, "take=0 ack=0 cycle=2 cancel=0")
        for kw in (dict(), dict(clk="other"), dict(clipped=True), dict(weak_time_field=True)):
            extra = row(2, 105, "cancel=1", sample="post", **kw)
            self.assertEqual(witness.review(d, [before, extra, after])["checked"], 0)
        ok = row(2, 105, "cancel=0", sample="post")
        self.assertEqual(witness.review(d, [before, ok, after])["conflicts"], 1)
        for flag in ("clipped", "weak_time_field"):
            extra = dict(ok, **{flag: True})
            result = witness.review(draft(_WRONG), [before, extra, after])
            self.assertEqual(result["checked"], 0)

    def test_explicit_anchor_does_not_borrow_other_scope(self):
        rows = _TRACE + [row(3, 100, "ack=0 cycle=6", scope="b")]
        args = dict(assertion=dict(line=3, operator="|=>",
                                   property_text="@(posedge clk) take |=> ack"))
        self.assertEqual(witness.review(draft(_WRONG), rows, args=args)["checked"], 0)
        args["assertion"]["line"] = 1
        self.assertEqual(witness.review(draft(_WRONG), rows, args=args)["conflicts"], 1)
