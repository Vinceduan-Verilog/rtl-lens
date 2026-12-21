"""An explicit citation is weaker than a checked field or a causal link."""

import json
import unittest
from copy import deepcopy

from capture_review import Window
from causal_gaps import audit

PUSH = "ns=4 WRITE scope=io.u.q clock=a phase=pre valid=1 ready=1 wp=2 data=7 ch=3"
STALL = "ns=6 READ scope=io.u.q clock=b phase=pre valid=1 ready=0 rp=2 data=7 ch=3"
POP = "ns=7 READ scope=io.u.q clock=b phase=pre valid=1 ready=1 rp=2 data=7 ch=3"
POST = "ns=7.0 STATE scope=io.u clock=b phase=post data=7"
SETUP = "ns=8 APB scope=io clock=b phase=pre valid=0 write=0 addr=4"
READ = "ns=9 READ scope=io.u clock=b phase=post addr=4 ch=3"
RESP = "ns=10 APB scope=io clock=b phase=pre valid=1 ready=1 write=0 addr=4 data=7"
REPORT = "UVM_ERROR checker.sv(1) @ 11ns: [D] mismatch"
FATAL = "FATAL: tb.sv:2: data mismatch"


def packet(*texts, start=1, suffix=False, provisional=False):
    window = Window()
    offset = 1000 if suffix else 0
    for i, text in enumerate(texts):
        line = None if suffix else start + i
        tick = text.split()[0][3:] if text.startswith("ns=") else None
        row = {"text": text, "line": line, "byte": offset, "time": tick}
        if provisional and i == len(texts) - 1:
            row["unterminated"] = True
        window.visit(row)
        offset += len(text) + 1
    return window.packet(
        {
            "time_unit": "ns",
            "partial": suffix,
            "tail_window_only": suffix,
            "warnings": ["Only the final bytes."] if suffix else [],
            "confidence": {"unterminated": provisional},
        }
    )


class CausalGapTests(unittest.TestCase):
    def test_complete_reference_set_never_proves_ownership(self):
        review = packet(PUSH, STALL, POP, POST, SETUP, READ, RESP, REPORT, FATAL)
        old = deepcopy(review)
        out = audit(review, [1, 3, 7, 6, 7, 9, 10])
        self.assertEqual(out["status"], "gaps")
        groups = out["groups"]
        self.assertEqual(groups["write"]["mentioned"], [1])
        self.assertEqual(groups["wait"]["missing"], [2])
        self.assertEqual(groups["consume"]["mentioned"], [3])
        self.assertEqual(groups["post"]["missing"], [4])
        self.assertEqual(groups["downstream"], {"mentioned": [6, 7], "missing": [5]})
        self.assertEqual(groups["report"]["severity"], "UVM_ERROR")
        self.assertEqual(groups["report"]["missing"], [8])
        self.assertEqual(groups["fatal"]["mentioned"], [9])
        self.assertTrue(1 <= len(out["next"]) <= 3)
        full = audit(review, list(range(1, 10)))
        self.assertEqual(full["status"], "all_mentioned")
        self.assertIn("cannot prove", full["scope"])
        self.assertEqual(old, review)

    def test_every_subset_preserves_exact_references(self):
        review = packet(PUSH, STALL, POP, POST, SETUP, READ, RESP, REPORT, FATAL)
        rows = set(range(1, 10))
        for mask in range(1 << len(rows)):
            lines = {i for i in rows if mask & (1 << (i - 1))}
            out = audit(review, sorted(lines))
            groups = out["groups"].values()
            self.assertEqual({i for g in groups for i in g["mentioned"]}, lines)
            self.assertEqual({i for g in groups for i in g["missing"]}, rows - lines)
            self.assertEqual(out["status"], "all_mentioned" if lines == rows else "gaps")

    def test_a_stall_a_post_or_a_report_cannot_cover_acceptance(self):
        review = packet(PUSH, STALL, POP, POST, REPORT)
        check = {"status": "consistent_on_samples", "timeline": [{"line": 3, "role": "consume"}]}
        out = audit(review, [True, 2, 3.0, 4, 5], check)
        self.assertEqual(out["groups"]["consume"]["missing"], [3])
        self.assertEqual(out["groups"]["write"]["missing"], [1])
        self.assertIn("valid=ready=1", str(out["next"]))
        check["status"] = "contradicted"
        conflict = audit(review, [1, 2, 3, 4, 5], check)
        self.assertEqual(conflict["status"], "partial")
        self.assertEqual(conflict["self_check"], "contradicted")
        self.assertEqual(conflict["groups"]["consume"]["mentioned"], [3])
        self.assertIn("contradicted", str(conflict["next"]))

    def test_unbound_and_ambiguous_samples_remain_candidates(self):
        for last in (STALL, POP.replace("rp=2", "rp=3"), POP.replace("ready=1", "ready=X")):
            with self.subTest(read=last):
                out = audit(packet(PUSH, last), [1, 2])
                self.assertTrue(out["partial"])
                self.assertNotIn("consume", out["groups"])
                self.assertNotIn("wait", out["groups"])
                self.assertNotIn("prior_samples", out["groups"])
                self.assertTrue(out["groups"]["read_candidate"]["partial"])
                self.assertIn("first_cdc_gap", out)
        out = audit(packet(PUSH, STALL, POP.replace("data=7", "data=8")), [1, 3])
        self.assertEqual(out["groups"]["prior_samples"]["missing"], [2])

    def test_later_post_and_incomplete_readback(self):
        out = audit(packet(PUSH, POP, SETUP, READ), [1, 2, 3, 4])
        self.assertEqual(out["status"], "partial")
        self.assertTrue(out["groups"]["post"]["later_tick"])
        self.assertTrue(out["groups"]["downstream"]["partial"])
        self.assertIn("same-edge", str(out["next"]))

    def test_no_fabricated_links_or_reporters(self):
        self.assertEqual(audit(packet("UVM_FATAL : 0", "noise"), []), {})
        self.assertEqual(audit(packet(PUSH, "ns=5 RESET", POP), [1, 3]), {})
        self.assertEqual(audit(packet(FATAL), [1], {"status": "stale"}), {})
        self.assertEqual(audit({"status": "stale"}, []), {})
        report = audit(packet("noise", "noise", FATAL, provisional=True), [1, 2])
        self.assertEqual(set(report["groups"]), {"report"})
        self.assertEqual(report["groups"]["report"]["missing"], [3])
        self.assertTrue(report["groups"]["report"]["provisional"])
        self.assertTrue(report["partial"])

    def test_report_detail_and_reported_source_are_not_severity_lines(self):
        window = Window()
        window.visit({"text": FATAL, "line": 700, "byte": 1234})
        window.visit({"text": "Time: 11ns Scope: tb", "line": 701, "byte": 1300, "time": "11"})
        review = window.packet({"partial": False, "time_unit": "ns"})
        out = audit(review, [2, 11, 701, 1234])
        group = out["groups"]["report"]
        self.assertEqual(group["detail_line"], 701)
        self.assertEqual(group["mentioned"], [])
        self.assertEqual(group["missing"], [700])
        self.assertIn("guard", str(out["next"]))
        self.assertEqual(set(out["groups"]), {"report"})

    def test_partial_summary_and_check_are_not_positive_results(self):
        review = {"sampled_cdc": {"status": "partial", "gaps": ["crossing summary too large"]}}
        out = audit(review, [])
        self.assertTrue(out["partial"])
        self.assertEqual(out["groups"], {})
        self.assertIn("too large", out["first_cdc_gap"])
        out = audit(packet(PUSH, POP), [1, 2], {"status": "inconclusive", "partial": True})
        self.assertEqual(out["status"], "partial")
        self.assertIn("self_check", str(out["next"]))

    def test_byte_only_tail_cannot_match_log_lines(self):
        review = packet(PUSH, POP, FATAL, suffix=True)
        out = audit(review, list(range(1000, 1500)))
        self.assertEqual(out["status"], "partial")
        self.assertNotIn("consume", out["groups"])
        self.assertEqual(out["groups"]["write"]["byte_offsets"], [1000])
        for group in out["groups"].values():
            self.assertEqual((group["mentioned"], group["missing"]), ([], []))
            self.assertTrue(group["partial"])
        self.assertIn("physical line", str(out["next"]))

    def test_summary_cap_and_eviction_are_visible(self):
        waits = [STALL.replace("ns=6", f"ns={i}") for i in range(5, 100)]
        review = packet(PUSH, *waits, POP.replace("ns=7", "ns=100"))
        out = audit(review, list(range(1, 98)))
        self.assertEqual(out["status"], "partial")
        self.assertEqual(out["groups"]["wait"]["mentioned"], [2, 3, 4, 5])
        self.assertEqual(out["groups"]["wait"]["omitted"], 91)
        self.assertEqual(out["groups"]["consume"]["mentioned"], [97])
        self.assertIn("omitted", str(out["next"]))
        review = packet(REPORT, *(["noise"] * 600), PUSH, POP)
        out = audit(review, [1, 602, 603])
        self.assertTrue(out["partial"])
        self.assertEqual(out["window"]["cdc_rows"], 512)
        self.assertEqual(out["window"]["scanned"], 603)
        self.assertIn("unrelated", out["scope"])
        self.assertIn("outside", str(out["next"]))

    def test_response_budget_and_adjacent_probes(self):
        start = (1 << 63) - 100
        review = packet(
            "ns=1 READ scope=io.u.p clock=a phase=pre valid=1 ready=1 ch=3 data=7",
            "ns=2 LAUNCH scope=io.u clock=a phase=pre ch=3",
            "ns=4 PICK scope=io.u clock=a phase=pre ch=3",
            PUSH,
            *(STALL.replace("ns=6", f"ns=5.{i}") for i in range(6)),
            POP,
            "ns=7 PEER scope=io.u.p clock=b phase=pre ch=3",
            POST,
            SETUP,
            READ,
            RESP,
            REPORT,
            FATAL,
            start=start,
            provisional=True,
        )
        lines = list(range(start, start + 18, 2))
        out = audit(review, lines, {"status": "contradicted", "partial": True})
        self.assertIn("upstream", out["groups"])
        self.assertIn("same_read_tick", out["groups"])
        self.assertIn("downstream", out["groups"])
        self.assertLessEqual(len(json.dumps(out).encode()), 2000)
        self.assertEqual(len(out["next"]), 3)


if __name__ == "__main__":
    unittest.main()
