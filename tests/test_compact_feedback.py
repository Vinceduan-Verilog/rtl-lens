"""Physical coordinates and selective feedback under a short review allowance."""
import unittest
import time

import final_review
import review_focus
import review_time
import test_budget38
from test_precompute37 import row
from test_time39 import decide


def repeated(first="advance=1 fire=0 payload=9", second=None, *, release=False,
             cycle=True, owner=True, active=True):
    # Only L3 is cited. The raw payload is deliberately absent from the step summary.
    gate = "active=1 " if active else ""
    data = ["start=1 active=0 next_delta=8 column_delta=2", "active=1 column_delta=8",
            gate + first]
    if release:
        data.append("active=1 advance=0 fire=0 payload=9")
    data.append(gate + (first if second is None else second))
    # A load within three rows of the transfer would independently be a prior_control gap.
    data.extend(["active=1"] * 3 + ["active=1 valid=1 ready=1"])
    rows = [row(i, f + (f" cycle={i}" if cycle else "") + (" txn=7" if owner else ""))
            for i, f in enumerate(data, 1)]
    draft = f"L1 L2 L3 L{len(rows)}。核对 checker.sv:17 检查器。\n" + "说明。\n" * 400
    report = test_budget38.audit(draft, *rows)
    report["final_checks"] = test_budget38.site()
    return report


class CompactFeedback(unittest.TestCase):
    def test_short_turn_does_not_mutate_audit_or_require_new_hook_options(self):
        def hook(report, retry, close_loop, *, remaining):
            return {"decision": "block", "reason": final_review.feedback(report, remaining=remaining)}

        report = repeated()
        report["segments"]["precompute"]["missing"] = [2]
        view = dict(report)
        before = final_review.feedback(report)
        for seconds in (120, 180):
            revised = review_time.decide(report, retry=True, remaining=2, seconds=seconds,
                                         started=time.monotonic(), hook=hook)
            self.assertEqual("records.svh" in revised["reason"], seconds == 180)
            self.assertEqual(report, view)
            self.assertEqual(final_review.feedback(report), before)

    def test_table_conflicts_pin_each_observed_time_in_both_turns(self):
        draft = "|日志行|时刻(ps)|\n|---|---|\n|L1,L2|999|"
        report = test_budget38.audit(draft,
            "ps=312 EVENT scope=a clock=k sample=pre tag=2",
            "ps=313 EVENT scope=a clock=k sample=post tag=2")
        self.assertEqual(report["conflicts"], 1)
        for retry, key in ((True, "reason"), (False, "systemMessage")):
            text = decide(report, 120, retry=retry)[key]
            self.assertIn("L1=312ps", text)
            self.assertIn("L2=313ps", text)
            self.assertNotIn("999", text)

    def test_never_echo_claims_or_untrusted_strings(self):
        def tip(**spec):
            issue = dict(kind="time", check="table", log_lines=[8], actual=["4.2ns"])
            issue.update(spec)
            return review_focus.conflict_times(dict(issues=[issue]))
        self.assertIn("L8=4.2ns", tip())
        for bad in ("4.2ns\n", "4.2ns execute", "0.1ps x", "1" * 80 + "fs",
                    "1MHz", "0.0", None, False, "９ns"):
            self.assertFalse(tip(actual=[bad]))
        for invalid in ([True], [-1], [0], [2**54], ["3"], [8, 9]):
            self.assertFalse(tip(log_lines=invalid))
        self.assertFalse(tip(check="fields"))
        self.assertFalse(tip(kind="field"))
        self.assertFalse(tip(actual="4.2ns"))
        self.assertLessEqual(len(tip(log_lines=list(range(1, 18)), actual=["4.2ns"]*17)), 128)

    def test_repeated_control_alone_does_not_spend_tight_window(self):
        for with_site in (True, False):
            report = repeated()
            if not with_site:
                report.pop("final_checks")
            later = report["segments"]["precompute"]["steps"][3]
            self.assertEqual(later["same_fields_as"], 3)
            self.assertEqual(decide(report, 190)["decision"], "block")
            out = decide(report, 120)
            self.assertNotIn("decision", out)
            self.assertIn("L4", out["systemMessage"])
            self.assertIn("保留首稿", out["systemMessage"])
            later.pop("same_fields_as")
            self.assertEqual(decide(report, 120)["decision"], "block")

    def test_projected_fields_cannot_certify_a_repeat(self):
        for options in (dict(second="advance=1 fire=0 payload=10"), dict(release=True),
                        dict(second="advance=1 fire=0 payload=0x9"),
                        dict(owner=False), dict(cycle=False), dict(active=False),
                        dict(first="advance=1"), dict(first="advance=1 fire=x"),
                        dict(first="advance=1 fire=0 payload=x"),
                        dict(first="advance=1 fire=0 awvalid=1 awready=1"),
                        dict(first="advance=1 fire=0 last=1")):
            report = repeated(**options)
            pre = report["segments"]["precompute"]
            self.assertEqual(pre["steps"][2]["fields"], pre["steps"][3]["fields"], options)
            self.assertNotIn("same_fields_as", pre["steps"][3], options)
            self.assertEqual(pre["missing"], [5 if options.get("release") else 4])
            self.assertEqual(decide(report, 120)["decision"], "block", options)

    def test_distinct_actions_cannot_be_compressed_as_a_level(self):
        for key in ("load", "init", "launch", "preload", "capture", "commit", "fence"):
            report = repeated(f"{key}=1 fire=0")
            self.assertEqual(report["segments"]["precompute"]["missing"], [4])
            self.assertEqual(decide(report, 120)["decision"], "block", key)

    def test_real_gap_or_critical_claim_is_still_actionable(self):
        for role in ("start", "lookahead", "later_state", "transfer", "future_role"):
            report = repeated()
            report["segments"]["precompute"]["steps"][3]["roles"] = [role]
            self.assertEqual(decide(report, 120)["decision"], "block")
        for key, value in (("checker_anchors", {}), ("conflicts", 1),
                           ("handoffs", {"check_lines": [3]}), ("packed_hint", "核实位宽")):
            report = repeated()
            report[key] = value
            self.assertEqual(decide(report, 120)["decision"], "block")
        for key in ("load", "fence", "commit", "init"):
            report = repeated()
            report["segments"]["precompute"]["steps"][3]["fields"] = {key: 1}
            self.assertEqual(decide(report, 120)["decision"], "block")
        report = repeated()
        report["segments"]["stages"] = [{"stage": "transfers", "missing": [31]}]
        reason = decide(report, 120)["reason"]
        self.assertIn("L31", reason)
        self.assertNotIn("records.svh", reason)
        self.assertIn("records.svh", decide(report, 180)["reason"])

    def test_no_overbroad_checker_suppression(self):
        report = repeated()
        report["segments"]["precompute"]["missing"] = [2]
        report["checker_anchors"] = {}
        self.assertIn("records.svh", decide(report, 120)["reason"])
        self.assertNotIn("INERT_SENTINEL", final_review.feedback(report))
