"""A sampled bus word may be visible while the FIFO still advertises empty."""

import json
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

import answer_audit
import causal_segments
import chain_coverage
import evidence
import reverse_transaction
import test_submission31
from test_reverse_transaction import STALL, read, rows, write
from test_sampled_cdc import crossing


EMPTY = "valid=0 ready=1 empty=1"
FULL = ("L2-L4 读端数据可见，empty=1、valid=0，尚未接纳。\n"
        "L5 data=0x1c，ready=0 仍未消费。\nL6 valid=1 ready=1 接纳。")


def review(draft, samples=None, **args):
    samples = crossing() if samples is None else samples
    original = deepcopy(samples)
    result = causal_segments.review(samples, dict(args, draft=draft), {}, samples)
    if samples != original:
        raise AssertionError("Review changed the capture")
    return result.get("visibility", {})


def gaps(draft, samples=None):
    return [(g["code"], g["line"]) for g in review(draft, samples)["gaps"]]


class Visibility(unittest.TestCase):
    def test_negated_transfers_and_separate_markdown_columns(self):
        samples = rows(write(1, 0), read(2, 0, EMPTY), read(3, 0))
        table = ("|日志行|rdata|valid|ready|empty|说明|\n|---|---|---|---|---|---|\n"
                 "|L2|0x21|0|1|1|数据可见，未握手|\n|L3|0x21|1|1|—|握手|")
        drafts = [f"L2 rdata=0x21 已可见，empty=1，故{phrase}。\nL3 valid=1 ready=1 已握手。"
                  for phrase in ("不能消费", "不构成握手", "未产生握手", "握手失败")]
        with TemporaryDirectory() as folder:
            path = Path(folder, "fifo.log")
            path.write_text("\n".join(p["text"] for p in samples) + "\n", encoding="utf8")
            for draft in [table, *drafts]:
                with self.subTest(draft=draft):
                    out = answer_audit.audit(draft, evidence.Source(path))
                    self.assertEqual(out["segments"]["visibility"]["gaps"], [])
                    self.assertNotIn("decision", answer_audit._hook(out, True, True))
        self.assertEqual(gaps(table.replace("|0|1|1|", "|1|1|1|"), samples),
                         [("conflicting_wait", 2)])
        expected = table.replace("|valid|ready|empty|", "|预期 valid|ready|预期 empty|")
        self.assertEqual(gaps(expected, samples), [("unexplained_wait", 2)])

    def test_empty_then_backpressure_then_accept(self):
        result = review("L6 接纳")
        self.assertEqual(result["sample"], "pre")
        self.assertEqual(result["waits"], [
            dict(line=2, through=4, count=3, data="0x1c", blocked_by=["valid", "empty"],
                 gates=dict(valid=0, ready=1, empty=1)),
            dict(line=5, through=5, count=1, data="0x1c", blocked_by=["ready"],
                 gates=dict(valid=1, ready=0, empty=0)),
        ])
        self.assertEqual(result["accept"],
                         dict(line=6, data="0x1c", gates=dict(valid=1, ready=1, empty=0)))
        self.assertEqual(gaps("L6 接纳"), [("missing_wait", 2), ("missing_wait", 5)])
        self.assertEqual(gaps("L1 写入，L2-L4 指针同步中 empty=1，L6 已接纳"),
                         [("unexplained_wait", 2), ("missing_wait", 5)])
        self.assertEqual(gaps("L1-L6"),
                         [("unexplained_wait", 2), ("unexplained_wait", 5),
                          ("unexplained_accept", 6)])
        self.assertEqual(gaps(FULL), [])
        self.assertEqual(gaps(FULL.replace("L2-L4", "L3")), [])
        self.assertEqual(gaps(FULL.replace("\n", " ")), [])
        self.assertEqual(gaps("L2 读口已可见 0x1c，empty=1，握手未发生。\n"
                              "L5 payload visible, ready=0.\nL6 valid=ready=1."), [])
        self.assertEqual(gaps("L2 数据已到读口，valid=0，尚未发生有效握手。"
                              "L5 data=28 ready=0 等待消费。L6 已消费。"), [])

    def test_extra_prose_does_not_reselect_physical_stages(self):
        samples = crossing()
        refs = chain_coverage._mentions("L1 写入\nL3 empty=1\nL6 已消费")
        contexts = chain_coverage._mentions("L1 写入\nL3 empty=1\n" + FULL)
        args = (samples, {}, {}, samples)
        baseline = causal_segments.review(*args, references=refs)
        extended = causal_segments.review(*args, references=refs, contexts=contexts)
        self.assertEqual(extended["stages"], baseline["stages"])
        self.assertEqual(extended["missing"], [5])
        self.assertEqual(extended["visibility"]["gaps"], [])
        self.assertNotIn("unexplained_waits", extended)
        self.assertEqual(baseline["unexplained_waits"], [3])

    def test_no_fabricated_visibility_or_borrowed_control(self):
        for text in ("empty=1，等待同步", "数据待查，empty=1", "数据可见，未消费",
                     "valid=0", "若数据可见，empty=1", "指针可见，empty=1",
                     "无有效数据，empty=1", "payload visible but blocked"):
            with self.subTest(text=text):
                self.assertEqual(gaps("L1 写入\nL2 " + text + "\nL5-L6 data=28 ready=0")[0],
                                 ("unexplained_wait", 2))
        self.assertEqual(gaps("L2 empty=1，L3 读口数据可见。L6 消费")[0],
                         ("unexplained_wait", 2))
        self.assertEqual(gaps(FULL.replace("L6 valid=1 ready=1 接纳。", "")),
                         [("missing_accept", 6)])

    def test_explicit_conflicts_survive_other_correct_statements(self):
        for text in ("数据未到读口，empty=1，未接纳", "数据不可见，valid=0", "数据还没到，valid=0",
                     "总线值已可见，empty=0", "data=0x1d empty=1", "读口已可见 0x1d，empty=1",
                     "读口已经消费，valid=0", "data not visible, empty=1",
                     "payload has not yet arrived at the read port", "accepted"):
            with self.subTest(text=text):
                self.assertEqual(gaps(FULL + "\nL3 " + text), [("conflicting_wait", 3)])
        for text in ("未接纳", "ready=0", "payload=0x10", "not consumed"):
            with self.subTest(text=text):
                self.assertEqual(gaps(FULL + "\nL6 " + text), [("conflicting_accept", 6)])
        self.assertEqual(gaps(FULL.replace("data=0x1c，ready=0", "data=0x1c，valid=0")),
                         [("conflicting_wait", 5)])

    def test_actual_aliases_pop_and_fire(self):
        for stall, take, blocked in (
            ("r_valid=1 r_ready=0", "r_valid=1 r_ready=1", "r_ready"),
            ("rvalid=0 rready=1", "rvalid=1 rready=1", "rvalid"),
            ("pop=0 empty=0", "pop=1 empty=0", "pop"),
            ("fire=0", "fire=1", "fire"),
        ):
            with self.subTest(stall=stall):
                samples = rows(write(1, 2), read(2, 2, stall), read(3, 2, take))
                result = review(f"L2 rdata=33 {stall}\nL3 {take}", samples)
                self.assertEqual(result["gaps"], [])
                self.assertEqual(result["waits"][0]["blocked_by"], [blocked])
                self.assertEqual(result["waits"][0]["gates"][blocked], 0)

    def test_cannot_impute_payload_or_cross_unknown_boundaries(self):
        for probe in (
            read(2, 2, EMPTY, "X"), read(2, 2, EMPTY, "0x2z"), read(2, 2, EMPTY, 32),
            read(2, 2, EMPTY).replace(" rdata=33", ""), read(2, 2, EMPTY) + " data=33",
            read(2, 2, EMPTY).replace("pre", "post"), read(2, 2, EMPTY) + " id=X",
            read(2, 2, EMPTY) + " fire=1", read(2, 2, EMPTY) + " ready=0",
            read(2, 2, "valid=1 ready=1 fire=0"), read(2, 2, "empty=1 valid=1 ready=1"),
            read(2, 2, EMPTY).replace("valid=0", "valid=z"),
            read(2, 2, EMPTY).replace("dst", "elsewhere"),
            read(2, 2, EMPTY).replace("node.rx", "node.other"),
            read(2, 2, EMPTY).replace("rp=2", "rp=1"), "ns=2 RESET", "ns=2 reset=X",
        ):
            with self.subTest(probe=probe):
                self.assertFalse(review("L1-L3", rows(write(1, 2), probe, read(3, 2))))
        for insert in (read(2, 2, STALL), read(2, 2), "ns=2 FLUSH", "ns=2 reset=1",
                       "ns=2 broken broken", write(2, 2)):
            data = rows(write(1, 2), read(2, 2, EMPTY), insert, read(3, 2))
            self.assertFalse(review("L1-L4", data), insert)
        other = read(2, 2, EMPTY).replace("node.rx", "node.other")
        data = rows(write(1, 2), read(2, 2, EMPTY), other, read(3, 2))
        self.assertEqual(gaps("L1 L3 data=33 empty=1 L4 接纳", data), [("missing_wait", 2)])

    def test_one_citation_per_run_in_public_and_standalone_coverage(self):
        samples = crossing()
        raw = "\n".join(s["text"] for s in samples) + "\n"
        draft = ("|日志行|事件|\n|---|---|\n|L1|写入|\n|L3|data=28 empty=1|\n"
                 "|L5|payload visible, ready=0|\n|L6|accepted|")
        response = test_submission31.Submission().ask(raw, draft=draft, anchor=6)
        self.assertEqual(response["segments"]["visibility"]["gaps"], [])
        self.assertNotIn("unexplained_waits", response["segments"])
        path = reverse_transaction.trace(samples, [], anchor=6)
        coverage = chain_coverage.review(samples, dict(draft=draft), dict(reverse=path))
        self.assertEqual(coverage["stages"]["wait"], dict(mentioned=[3, 5], missing=[]))
        self.assertNotIn("visible_without_accept", coverage["unresolved"])
        weaker = draft.replace("data=28 ", "")
        coverage = chain_coverage.review(samples, dict(draft=weaker), dict(reverse=path))
        self.assertIn("visible_without_accept", coverage["unresolved"])

    def test_runs_beyond_the_reverse_example_budget(self):
        large = "0x" + "a" * 64
        samples = rows(write(1, 3, data=large), *(
            read(i, 3, STALL if i == 123 else EMPTY, large) for i in range(2, 511)),
            read(511, 3, data=large))
        result = review("L511 接纳", samples)
        self.assertEqual([s["line"] for s in result["waits"]], [2, 123, 124])
        self.assertEqual(sum(s["count"] for s in result["waits"]), 509)
        for p in samples[1:-1]:
            p["text"] = read(p["line"], 3, EMPTY if p["line"] % 2 else STALL, large)
        result = review("L511 接纳", samples)
        self.assertEqual(result["omitted_gaps"] + len(result["gaps"]), 509)
        self.assertEqual(result["omitted_waits"] + len(result["waits"]), 509)
        self.assertLess(len(json.dumps(result)), 2048)
        self.assertEqual(result, review("L511 接纳", samples))
        contrary = review("L510 数据未到读口，L511 没有握手。", samples)
        self.assertEqual(contrary["waits"][-1]["line"], 510)
        self.assertEqual(contrary["gaps"][-2:],
                         [dict(code="conflicting_wait", line=510),
                          dict(code="conflicting_accept", line=511)])
