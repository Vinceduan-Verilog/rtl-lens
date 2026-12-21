"""Exercise revision evidence retention in both public review paths."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import answer_audit
import evidence
import test_submission31

_READ = "ns=1 APB scope=io clock=c sample=pre valid=1 ready=1 write=0 addr=0xa0 prdata=0"
_DENY = "日志中 APB 的读数据本身未记录。"
_FIRST = "L1 addr=0xa0 prdata=0"
_PROP = "```sv\nassert property (@(posedge clk) fire |=> done);\n```"


class Guard(unittest.TestCase):
    def audit(self, text, previous=None, row=_READ):
        with TemporaryDirectory() as folder:
            path = Path(folder, "events.log")
            path.write_text(row + "\n", encoding="utf8")
            return answer_audit.audit(text, evidence.Source(path), previous=previous)

    def test_rewording_vs_same_reference_with_lost_evidence(self):
        delta = self.audit("L1 `prdata=0x0` addr=160", _FIRST)["revision"]
        self.assertEqual(delta["status"], "compared")
        self.assertEqual(delta["guard"]["retained_matches"], 2)
        delta = self.audit("L1 addr=160", _FIRST)["revision"]
        self.assertEqual(delta["status"], "inspect")
        self.assertFalse(delta["lost_references"])
        self.assertEqual(delta["guard"]["missing_matches"], [dict(line=1, field="prdata")])
        self.assertEqual(delta["recommendation"], "compare_evidence")

    def test_change_only_alternative(self):
        delta = self.audit(_PROP + "\n备选 `ready |-> done`",
                           _PROP + "\n备选 `valid |-> done`")["revision"]
        self.assertEqual(delta["guard"]["added_candidates"], 1)
        self.assertEqual(delta["guard"]["removed_candidates"], 1)
        self.assertEqual(delta["status"], "inspect")

    def test_negative_evidence_on_accepted_read(self):
        result = self.audit(_FIRST + "\n" + _DENY, _FIRST)
        self.assertEqual(result["revision"]["recommendation"], "hold_revision")
        self.assertEqual(result["revision"]["new_issues"][0]["kind"], "read_data_present")
        self.assertIn("日志 L1", answer_audit._hook(result, True, True)["reason"])
        first = self.audit(_FIRST + "\n" + _DENY)
        self.assertIn("有与原稿相符", answer_audit._hook(first, True, True)["reason"])
        self.assertIn("暂缓", answer_audit._hook(result, False, True)["systemMessage"])
        out = test_submission31.Submission().ask(_READ + "\n", draft=_DENY, previous_draft=_FIRST)
        self.assertIn("readback", out["submission"]["conflicts"])
        self.assertEqual(out["revision"]["recommendation"], "hold_revision")

    def test_no_assumption_about_idle_write_data_or_phase(self):
        for before, after in [("ready=1", "ready=0"), ("write=0", "write=1"),
                              ("prdata=0", "data=0"), ("prdata=0", "prdata=x"),
                              ("pre", "post"), ("prdata=0", "pwdata=0"),
                              ("prdata=0", "prdata=0 rdata=1"), ("APB", "BUS"),
                              ("valid=1", "valid=1 psel=0"), ("valid=1", "valid=1 reset=1"),
                              ("valid=1", "valid=1 valid=0"), ("valid=1", "valid=1 error=1")]:
            with self.subTest(after=after):
                self.assertEqual(self.audit(_DENY, row=_READ.replace(before, after))["conflicts"], 0)
        for prefix in ["假设", "不是说", "如果", "在 0x20 ", "L3 ", "示例：\n", "> "]:
            self.assertEqual(self.audit(prefix + _DENY)["conflicts"], 0)

    def test_reset_siblings_and_unrelated_denials(self):
        for tail in (" arst_n=0", " rst=x", " reset_n=0", " flush=1", " fire=0",
                     " direction=write", "\nns=1.0 RESET scope=io"):
            self.assertEqual(self.audit(_DENY, row=_READ + tail)["conflicts"], 0)
        for text in ["APB 日志里有 prdata，AXI 的读数据没有记录。",
                     "APB 日志中读数据没有记录在表格里。"]:
            self.assertEqual(self.audit(text)["conflicts"], 0)
        self.assertEqual(self.audit(_DENY, row=_READ + "\nns=2 RESET scope=io")["conflicts"], 1)

    def test_gaps_are_never_silently_resolved(self):
        result = self.audit(_FIRST + "\n" + _DENY, "z" * 4097)
        delta = result["revision"]
        self.assertEqual(delta["recommendation"], "inconclusive")
        self.assertIsNone(delta["introduced"])

    def test_no_interpolation_or_repeated_retry(self):
        result = self.audit(_DENY, row=_READ.replace("APB", "APB note=DO_NOT_ECHO"))
        first = answer_audit._hook(result, True, True)
        self.assertEqual(first["decision"], "block")
        self.assertNotIn("DO_NOT_ECHO", first["reason"])
        self.assertNotIn("decision", answer_audit._hook(result, False, True))
