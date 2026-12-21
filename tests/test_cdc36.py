"""Clock-phase claims use a single physical record and never interpolate an NBA."""

import json
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

import answer_audit
import causal_segments
import cdc_edges
import evidence
import test_submission31
from test_sampled_cdc import crossing, samples


POST = ("ns=9 FIFO scope=io.q domain=per sample=post valid=1 ready=0 "
        "wg_r1=3 wg_r2=3 empty=0 data=28")


def insert(*more):
    text = [s["text"] for s in crossing()]
    return samples(*text[:4], *more, *text[4:])


def route(rows):
    cited = dict(draft="L" + str(len(rows)))
    return causal_segments.review(rows, cited, {}, rows).get("cdc_edges", {})


class CdcEdges(unittest.TestCase):
    def test_pre_and_post_are_separate_from_the_accepted_edge(self):
        rows = insert(POST)
        saved = deepcopy(rows)
        result = route(rows)
        self.assertEqual(rows, saved)
        self.assertEqual((result["clock"], result["unit"]), ("per", "ns"))
        edges = result["edges"]
        self.assertEqual([p["line"] for p in edges], [2, 3, 4, 6, 7])
        self.assertEqual([p["accepted"] for p in edges], [False]*4+[True])
        self.assertEqual([p["pre"]["wg_r2"] for p in edges], [1, 1, 3, 3, 3])
        self.assertEqual(edges[2]["pre"]["empty"], 1)
        self.assertEqual(edges[2]["post"]["empty"], 0)
        self.assertEqual(edges[2]["post_line"], 5)
        self.assertEqual(edges[3]["pre"]["ready"], 0)
        good = cdc_edges.review("L4 沿前 empty=1。\nL5 沿后 empty=0", rows)
        self.assertEqual((good["checked"], good["conflicts"]), (2, 0))
        bad = cdc_edges.review("L4 沿后 empty=0。\nL5 沿前 empty=1", rows)
        self.assertEqual((bad["unchecked"], bad["conflicts"]), (2, 0))
        self.assertEqual(cdc_edges.review("L5 post empty=1", rows)["issues"][0]["phase"], "post")

    def test_no_post_from_next_pre_later_probe_or_ambiguous_phase(self):
        for extra in ((), (POST.replace("9", "9.1"),), (POST, POST),
                      (POST.replace("io.q", "other"),), (POST.replace("per", "sys"),)):
            with self.subTest(extra=extra):
                edges = route(insert(*extra))["edges"]
                self.assertFalse(any("post" in edge for edge in edges))
        self.assertEqual(cdc_edges.review("L5 沿后 empty=1", insert(POST, POST))["checked"], 0)

    def test_duplicate_reset_missing_and_unknown(self):
        for marker in ("ns=9 RESET", "ns=9 rst_n=0", "ns=9 reset=X", "ns=9 FLUSH",
                       POST.replace("post", "pre"), "ns=9 malformed extra",
                       POST.replace("post", "pre").replace("9", "9.0")):
            with self.subTest(marker=marker):
                rows = insert(marker)
                self.assertFalse(route(rows))
                self.assertEqual(cdc_edges.review("L4 wg_r2=1", rows)["checked"], 0)
        for state in ("wg_r2=x", "wg_r2=0xz", "", "wg_r2=1 wg_r2=3"):
            rows = crossing()
            rows[3]["text"] = rows[3]["text"].replace("wg_r2=3", state)
            self.assertEqual(cdc_edges.review("L4 wg_r2=1", rows)["checked"], 0)
        for key in ("clipped", "weak_time_field", "unterminated", "truncated"):
            rows = crossing()
            rows[3][key] = True
            self.assertEqual(cdc_edges.review("L4 wg_r2=1", rows)["checked"], 0)
        rows = crossing()
        rows[3]["line"] = 5
        self.assertFalse(route(rows))

    def test_decision_does_not_follow_a_conflicting_prose_explanation(self):
        draft = (
            "|日志行|读口|门控|消费|\n|---|---|---|---|\n"
            "|**L4**|数据可见|empty=1，空标志还用沿前 \x60wg_r2=1\x60 算出，要到下一沿更新|否|\n"
            "|L5|可见|ready=0|否|\n|L6|可见|ready=1|是|"
        )
        self.assertEqual(cdc_edges.review(draft, crossing())["issues"], [dict(
            kind="cdc_edge", line=3, log_lines=[4], phase="pre",
            field="wg_r2", claimed="1", actual="3")])
        good = draft.replace("wg_r2=1", "wg_r2=0x3")
        self.assertEqual(cdc_edges.review(good, crossing())["conflicts"], 0)
        self.assertEqual(cdc_edges.review("L3 wg_r2=1，L4 wg_r2=3", crossing())["checked"], 2)

    def test_no_claim_for_conditional_range_rtl_expression_or_example(self):
        for draft in ("L2-L4 wg_r2=0", "L4 如期望 wg_r2=0", "L4 wg_r2=1+2", "若 L4 wg_r2=1",
                      "L4 沿后 wg_r2=1", "L4 下一拍 wg_r2=1", "L4 wg_r2=1？", "L4 wg_r2=1'b0",
                      "L4 沿前/沿后 wg_r2=1", "L4 wg_r2=10'h0", "L4 不应 wg_r2=1",
                      "L4 wg_r2=1.5", "L4 wg_r2=1_0 + 1", "top.sv:L4 wg_r2=0",
                      "L4 wg_r2=1|2", "L4 wg_r2=1 | 2", "L4 假使 wg_r2=0",
                      "L4 数据可见。消费需要等到 valid=1。",
                      "|日志行|预期|\n|---|---|\n|L4|wg_r2=0|",
                      "|日志行|沿后|\n|---|---|\n|L4|wg_r2=0|",
                      "|L4|\x60wg_r2=1|2\x60|",
                      "\x60\x60\x60sv\nL4 wg_r2=0\n\x60\x60\x60", "> L4 wg_r2=0",
                      "|源码|行号|事件|\n|---|---|---|\n|top.sv|L4|wg_r2=0|"):
            with self.subTest(draft=draft):
                self.assertEqual(cdc_edges.review(draft, crossing()).get("checked", 0), 0)

    def test_alternative_synchronizer_names_and_unknowns(self):
        rows = crossing()
        for p in rows:
            p["text"] = p["text"].replace("wg_r2", "head_sync_ff2")
        self.assertEqual(cdc_edges.review("L4 head_sync_ff2=1", rows)["conflicts"], 1)
        self.assertEqual(cdc_edges.review("L4 wg_r2=1", rows)["checked"], 0)
        self.assertEqual(cdc_edges.review("L4 head_sync_ff2=3", rows)["conflicts"], 0)

    def test_acceptance_needs_coherent_pre_gates(self):
        rows = insert(POST)
        good = cdc_edges.review("L4 未消费，L6 仍未接纳，L7 已出队", rows)
        self.assertEqual((good["checked"], good["conflicts"]), (3, 0))
        bad = cdc_edges.review("L4 已消费。\nL6 accepted。\nL7 尚未握手", rows)
        self.assertEqual([issue["actual"] for issue in bad["issues"]], ["0", "0", "1"])
        self.assertEqual(cdc_edges.review("L5 已消费", rows)["checked"], 0)
        for marker in ("valid=1 ready=1 empty=1", "valid=0 ready=1 fire=1", "valid=1 ready=X"):
            unknown = samples("ns=1 FIFO scope=io.q domain=per sample=pre " + marker)
            self.assertEqual(cdc_edges.review("L1 已消费", unknown)["checked"], 0)

    def test_diagnostics_bounded_and_public_route(self):
        raw = "\n".join(p["text"] for p in crossing()) + "\n"
        result = test_submission31.Submission().ask(raw, draft="L6 已消费", anchor=6)
        self.assertEqual(result["segments"]["cdc_edges"]["edges"][-1]["line"], 6)
        repeated = cdc_edges.review("L3 wg_r2=9\n"*120, crossing())
        self.assertEqual(repeated["conflicts"], 120)
        self.assertEqual(repeated["omitted_issues"]+len(repeated["issues"]), 120)
        self.assertLess(len(json.dumps(repeated)), 1600)
        rows = [p["text"] for p in crossing()]
        stalled = [rows[4].replace("ns=11", "ns=" + str(i)) for i in range(11, 518)]
        many = samples(*rows[:4], *stalled, rows[-1].replace("ns=13", "ns=518"))
        result = route(many)
        self.assertEqual(len(result["edges"])+result["omitted"], 511)
        self.assertEqual([p["line"] for p in result["edges"]], [2, 508, 509, 510, 511, 512])
        self.assertLess(len(json.dumps(result)), 1800)

    def test_observed_blocking_condition_is_not_a_hypothesis(self):
        text = ("|行|数据是否可见|阻塞条件|是否真正消费|\n|---|---|---|---|\n"
                "|**L4**|是|`empty=1`，用沿前 `wg_r2=1` 计算|否|")
        out = cdc_edges.review(text, crossing())
        self.assertEqual(out["conflicts"], 1)
        self.assertEqual(out["issues"][0]["actual"], "3")
        for label in ("预期阻塞条件", "假设条件", "条件"):
            self.assertFalse(cdc_edges.review(text.replace("阻塞条件", label),
                                              crossing()).get("conflicts"))

    def test_prior_and_uncommitted_values_are_not_current_claims(self):
        for statement in ("L4 的上个时钟沿 wg_r2=1", "L4 wg_r2=1 或者 3",
                          "L4 wg_r2=1 是误判", "L4 举例 wg_r2=1"):
            with self.subTest(statement=statement):
                self.assertFalse(cdc_edges.review(statement, crossing()).get("conflicts"))

    def test_new_pre_state_conflict_in_revision_and_stop(self):
        raw = "\n".join(p["text"] for p in crossing()) + "\n"
        good = "L4 沿前 wg_r2=3，empty=1，仍未消费"
        bad = good.replace("wg_r2=3", "wg_r2=1")
        reply = test_submission31.Submission().ask(raw, draft=bad, previous_draft=good)
        self.assertEqual(reply["status"], "contradicted")
        self.assertIn("cdc_edges", reply["submission"]["conflicts"])
        self.assertEqual(reply["revision"]["introduced"], 1)
        self.assertEqual(reply["revision"]["new_issues"][0]["log_lines"], [4])
        with TemporaryDirectory() as work:
            target = Path(work, "trace.log")
            target.write_text(raw, encoding="utf8")
            report = answer_audit.audit("a"*4060 + "\n下一段\n" + bad, evidence.Source(target))
            self.assertEqual(report["issues"][0]["line"], 3)
            self.assertIn("L4", answer_audit._hook(report, True, True)["reason"])
