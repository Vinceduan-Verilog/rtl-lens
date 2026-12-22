"""Registered lookahead candidates from bounded, owner-consistent samples."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import answer_audit
import evidence
from test_segments33 import ask


def row(n, data, scope="m.s", domain="k", phase="pre"):
    return f"ns={n} PIPE scope={scope} clock={domain} sample={phase} {data}"


def pipeline(rows, **args):
    return (ask(rows, **args) or {}).get("precompute", {})


def route():
    return [
        row(5, "start=1 active=0 pitch=8"),
        row(6, "active=1 next_delta=8 column_delta=2 init=0 load=0"),
        row(7, "active=1 column_delta=8 init=1 init_cursor=16 next_init=24 output_cursor=0"),
        row(8, "active=1 column_delta=8 load=1 init_cursor=24 output_cursor=16"),
        row(9, "active=1 output_cursor=16 valid=1 ready=1"),
        row(10, "active=1 output_cursor=20 valid=1 ready=1 fence=1 overlap=1"),
        row(11, "awvalid=1 awready=1 awaddr=20", "m.bus"),
        row(12, "active=1 init=1 init_cursor=24 output_cursor=24 valid=1 ready=0"),
        row(13, "active=1 load=1 init_cursor=32 output_cursor=24 valid=1 ready=0"),
        row(14, "active=1 output_cursor=24 valid=1 ready=1"),
        row(15, "awvalid=1 awready=1 awaddr=24", "m.bus"),
    ]


class Precompute(unittest.TestCase):
    def test_early_words_then_current_output(self):
        result = pipeline(route(), draft="L1 L5 L10 L11")
        self.assertEqual(result["status"], "inspect")
        self.assertTrue(result["partial"])
        self.assertEqual(result["missing"], [2, 3, 4, 6, 8, 9])
        self.assertEqual(result["matches"], [
            {"source": [2, "next_delta"], "later": [3, "column_delta"]},
            {"source": [3, "next_init"], "later": [4, "init_cursor"]},
        ])
        self.assertEqual(result["unsigned_equalities"], [
            {"line": 3, "terms": ["init_cursor", "column_delta"], "sum": "next_init"}
        ])
        by_line = {s["line"]: s for s in result["steps"]}
        self.assertEqual(by_line[3]["fields"]["next_init"], "0x18")
        self.assertEqual(by_line[3]["fields"]["init_cursor"], "0x10")
        self.assertEqual(by_line[4]["fields"]["init_cursor"], "0x18")
        self.assertEqual(by_line[4]["fields"]["output_cursor"], "0x10")
        self.assertEqual(by_line[6]["fields"]["fence"], 1)
        self.assertIn("transfer", by_line[6]["roles"])
        self.assertNotIn("transfer", by_line[9]["roles"])
        self.assertIn("transfer", by_line[10]["roles"])
        self.assertNotIn(11, by_line)

    def test_no_sum_inferred_from_two_independent_links(self):
        rows = route()
        rows[2] = rows[2].replace("init_cursor=16", "init_cursor=15")
        out = pipeline(rows, anchor=3)
        self.assertEqual(len(out["matches"]), 2)
        self.assertEqual(out["unsigned_equalities"], [])

    def test_prefer_word_observed_on_selected_transfer(self):
        data = [
            row(i, f"output_ptr={word} next_output_ptr={ahead} fire={take} load={load}")
            for i, (word, ahead, take, load) in enumerate(
                [(6, 8, 1, 0), (8, 10, 1, 0), (10, 20, 1, 0),
                 (20, 22, 0, 1), (20, 22, 1, 0)], 1
            )
        ]
        result = pipeline(data, anchor=5)
        self.assertEqual(result["matches"], [
            {"source": [3, "next_output_ptr"], "later": [4, "output_ptr"]}
        ])
        self.assertIn("transfer", result["steps"][-1]["roles"])
        self.assertNotIn("transfer", result["steps"][-2]["roles"])

    def test_later_update_cannot_explain_an_earlier_acceptance(self):
        data = [row(1, "valid=1 ready=1 next_ptr=9 ptr=6"),
                row(2, "valid=0 ready=1 ptr=9 next_init=1"),
                row(3, "valid=1 ready=1 ptr=9")]
        self.assertFalse(pipeline(data, draft="L1"))
        result = pipeline(data, draft="L3")
        self.assertEqual(result["matches"], [{"source": [1, "next_ptr"], "later": [2, "ptr"]}])
        self.assertNotIn("control", result["steps"][1]["roles"])

    def test_live_and_final_text_and_citation_ranges(self):
        data = route()
        answer = "日志行 | 事件\n---|---\n1 | 启动\n10 | 已消费\n"
        with TemporaryDirectory() as tmp:
            p = Path(tmp) / "a.log"
            p.write_text("\n".join(data) + "\n", encoding="utf8")
            out = answer_audit.audit(answer, evidence.Source(p))
            self.assertEqual(out["segments"]["precompute"], pipeline(data, draft=answer))
        self.assertEqual(pipeline(data, draft="L1-L11")["missing"], [])
        self.assertFalse(pipeline(data, draft="L11 总线"))

    def test_numeric_word_without_gate_is_an_observation(self):
        wide = (1 << 203) + 5
        samples = [row(3, f"credit_d={wide} credit_q=17"), row(4, f"credit_q={hex(wide)}")]
        out = pipeline(samples, anchor=2)
        self.assertEqual(out["lines"], [1, 2])
        self.assertEqual(out["steps"][0]["fields"]["credit_d"], hex(wide))
        self.assertEqual(out["steps"][1]["roles"], ["later_state"])
        self.assertFalse(pipeline(samples, draft="src.sv:L1"))

    def test_boundaries(self):
        a = row(1, "next_ptr=17 rd_ptr=5")
        b = row(3, "rd_ptr=17")
        for mid in ("ns=2 RESET rst_n=0", "ns=2 malformed row", "ns=2 START start=1",
                    row(2, "flush=x"), row(2, "start=1"), row(2, "active=0"),
                    row(2, "abort=1"), row(2, "active=x"), row(2, "rd_ptr=x"),
                    row(3, "rd_ptr=17"), row(0, "rd_ptr=5"), row(2, "task=other", phase="post")):
            with self.subTest(mid=mid):
                self.assertFalse(pipeline([a, mid, b], draft="L1 L3"))
        for prefix, suffix in [("edge=rise", "edge=fall"), ("txn=2", "txn=3"),
                               ("slot=2", ""), ("cycle=4", "cycle=6"),
                               ("cfg3=9", "cfg3=8"), ("id=x", "id=x")]:
            with self.subTest(prefix=prefix, suffix=suffix):
                self.assertFalse(pipeline([a + " " + prefix, b + " " + suffix], anchor=1))
        for changed in (row(3, "rd_ptr=17", scope="m.n"), row(3, "rd_ptr=17", domain="c"),
                        row(3, "rd_ptr=17", phase="post")):
            self.assertFalse(pipeline([a, changed], draft="L1 L2"))

    def test_reject_coincidences_and_ambiguity(self):
        for a, b in [("next_pos=7 count=4", "count=7"), ("pos_d=7 pos_q=7", "pos_q=7"),
                     ("next_pos=1 pos=0", "pos=1"), ("next_pos=9 pos=4", "pos=x"),
                     ("next_pos=0x4 pos=7 pos_q=8", "pos=4 pos_q=4"),
                     ("next_pos=9 pos_next=9 pos=4", "pos=9"),
                     ("next_pos=x pos=4", "pos=x"), ("next_id=9 id=2", "id=9")]:
            with self.subTest(a=a):
                self.assertFalse(pipeline([row(2, a), row(3, b)], anchor=1))

    def test_ambiguity_and_scope_selection(self):
        samples = [row(1, "valid=1 ready=1", "sink"),
                   row(2, "next_ptr=12 ptr=7"), row(3, "ptr=12"),
                   row(4, "next_word=77 word=5", "other"), row(5, "word=77", "other")]
        self.assertFalse(pipeline(samples, draft="L1 L3 L5"))
        self.assertEqual(pipeline(samples, draft="L1 L3 L5", anchor=3)["lines"], [2, 3])

    def test_json_and_limits(self):
        fields = dict(scope="scan", clock="c", sample="pre")
        pairs = [dict(ns=1, **fields), dict(ns=2, **fields)]
        for j in range(12):
            pairs[0][f"next_word{j}"] = 20 + j
            pairs[0][f"word{j}"] = 9
            pairs[1][f"word{j}"] = 20 + j
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "capture.jsonl"
            path.write_text("".join(json.dumps(p) + "\n" for p in pairs), encoding="utf8")
            result = answer_audit.audit("L2", evidence.Source(path))["segments"]["precompute"]
        self.assertEqual(len(result["matches"]), 3)
        self.assertEqual(result["omitted"], 9)
        self.assertTrue(all(len(s["fields"]) <= 8 for s in result["steps"]))
