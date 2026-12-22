"""The same transaction evidence must survive both public review paths."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import answer_audit
import evidence
import test_submission31


_LINE = "ns=10 READ scope=m clock=ck sample=pre valid=1 ready=1 n=8\n"
_BASE = "base=0x200，base+16/+20 对应 0x210/0x214"
_BAD = _BASE.replace("0x210/0x214", "0x208/0x20c") + "\n地址=0x10=15"


class WorkflowTests(unittest.TestCase):
    def test_replacing_correct_addresses_and_adding_conversion(self):
        check = test_submission31.Submission().ask
        reply = check(raw=_LINE, draft=_BAD, previous_draft=_BASE)
        for name in ("field_ownership", "revision_integrity"):
            self.assertIn(name, reply["submission"]["conflicts"])
        self.assertEqual(reply["revision"]["introduced"], 2)
        # Reformatting does not cure either defect.
        moved = check(raw=_LINE, draft="说明\n" + _BAD, previous_draft=_BAD)
        self.assertEqual(moved["revision"]["introduced"], 0)
        self.assertEqual(moved["revision"]["retained"], 2)
        clean = check(raw=_LINE, draft=_BASE, previous_draft=_BAD)
        self.assertEqual(clean["revision"]["no_longer_reported"], 2)

    def test_unavailable_index_still_checks_arithmetic(self):
        with TemporaryDirectory() as folder:
            p = Path(folder, "trace.log")
            p.write_text(_LINE, encoding="utf8")
            for db in (None, Path(folder, "missing.db")):
                result = answer_audit.audit(_BAD, evidence.Source(p), previous=_BASE, checker_db=db)
                self.assertEqual(result["conflicts"], 2)
                self.assertEqual(result["revision"]["introduced"], 2)
                self.assertEqual(result["edit_plan"]["check_lines"], [1, 2])

    def test_first_failure_without_prose(self):
        from test_first_edge42 import _TRACE, _ARGS
        raw = "\n".join(row["text"] for row in _TRACE) + "\n"
        reply = test_submission31.Submission().ask(raw=raw, **_ARGS)
        first = reply["assertion_edge"]["first_sampled"]
        self.assertEqual((first["evaluation_line"], first["evaluation_time"]), (2, "110"))

    def test_readback_syntax_does_not_assert_conversion(self):
        check = test_submission31.Submission().ask
        for name in ("地址", "PADDR", "addr"):
            reply = check(raw=_LINE, draft="APB 读回" + name + "=0x444=0")
            self.assertNotIn("revision_integrity", reply)
            reply = check(raw=_LINE, draft="APB 读回" + name + "=0x444=十进制 0")
            self.assertEqual(reply["revision_integrity"]["conflicts"], 1)

    def test_lost_transaction_is_not_a_new_contradiction(self):
        check = test_submission31.Submission().ask
        reply = check(raw=_LINE, previous_draft="L1 READ pre 已握手", draft="取值正确")
        self.assertTrue(reply["revision_integrity"]["missing"][0]["accepted"])
        self.assertEqual(reply["revision"]["status"], "inspect")
        self.assertEqual(reply["revision"]["introduced"], 0)
        self.assertNotEqual(reply["status"], "contradicted")
