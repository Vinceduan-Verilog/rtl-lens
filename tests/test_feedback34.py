"""A real CLI round trip, including proof that a corrected reply is allowed to stop."""
import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import answer_audit
import evidence
import test_submission31
from test_reverse_transaction import read, write


class Feedback(unittest.TestCase):
    def setUp(self):
        home = TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.path = Path(home.name) / "capture.log"
        self.path.write_text("\n".join([
            write(1, 0),
            read(2, 0, "valid=0 ready=1 empty=1"),
            read(3, 0),
            "ns=4 BUS scope=p sample=pre clock=dst start=1 payload=0x0000001700000000",
            "ns=5 BUS scope=p sample=pre clock=dst start=0 payload=0x0000001700000000",
        ]) + "\n", encoding="utf8")

    def cli(self, text, *flags, active=False):
        cmd = [sys.executable, "-I", "-B", "-X", "utf8",
               str(Path(__file__).resolve().parents[1] / "lens.py"),
               "review-answer", "--capture", str(self.path), "--claude-stop", *flags]
        request = json.dumps(dict(hook_event_name="Stop", stop_hook_active=active,
                                  last_assistant_message=text))
        result = subprocess.run(cmd, input=request.encode("utf8"), capture_output=True,
                                check=True, timeout=15)
        return json.loads(result.stdout)

    def test_recheck_without_loop(self):
        draft = ("L1 写入。\nL2 empty=1，等待同步。\nL3 消费。\n"
                 "L5 首次异常 payload=0x0000001700000000。\nSENTINEL")
        out = self.cli(draft, "--close-loop")
        self.assertEqual(out["decision"], "block")
        self.assertIn("L2", out["reason"])
        self.assertIn("L4", out["reason"])
        self.assertNotIn("SENTINEL", out["reason"])
        self.assertNotIn("decision", self.cli(draft, "--retry"))
        self.assertNotIn("decision", self.cli(draft, "--close-loop", active=True))
        self.assertNotIn("decision", self.cli(draft, "--close-loop", active=None))
        fixed = ("L1 写入。\nL2 data=0x21 可见，empty=1 仍未接纳。\n"
                 "L3 valid=1 ready=1 接纳。\nL4 首次异常 payload=0x1700000000。")
        self.assertNotIn("decision", self.cli(fixed, "--close-loop"))

    def test_repeated_citations_and_split_text(self):
        draft = "|日志行|事件|\n|---|---|\n|L1|写入|\n|L2|等待|\n|L3|消费|"
        word = "\nL2 data=0x21 数据可见，empty=1 未接纳。"
        for text in (word+"\n"+draft, draft+"\n"+"a"*4000+word):
            result = answer_audit.audit(text, evidence.Source(self.path))
            self.assertEqual(result["segments"]["visibility"]["gaps"], [])
            self.assertNotIn("decision", answer_audit._hook(result, True, True))

    def test_packed_issue_after_page_break(self):
        text = ("a"*4090+"\n|日志行|时刻(ns)|事件|\n|---|---|---|\n"
                "| L5 | 5 | BUS pre：`payload=0x17_0` |")
        out = answer_audit.audit(text, evidence.Source(self.path))
        self.assertTrue(out["conflicts"])
        self.assertEqual(out["issues"][0]["line"], 4)
        self.assertIn("L5", answer_audit._hook(out, True, True)["reason"])
        corrected = text.replace("0x17_0", "0x17_00000000")
        self.assertFalse(answer_audit.audit(corrected, evidence.Source(self.path))["conflicts"])

    def test_explicit_mismatch_in_mcp(self):
        ask = test_submission31.Submission().ask
        first = dict(field="payload", expected="0x17000000", start=4)
        raw = self.path.read_text("utf8")
        out = ask(raw, draft="L5 首次异常", anchor=5, first=first)
        self.assertEqual(out["first"]["earliest_observed_mismatch"]["line"], 4)
        self.assertIn("first", out["submission"]["conflicts"])
        self.assertEqual(out["status"], "contradicted")
        self.assertEqual(out["followup"]["items"][0]["lines"], [4])
        with self.assertRaises(ValueError):
            ask(raw, first=first)
        for logs in (raw.replace("ns=5", "ps=5"), raw.replace("start=0", "reset=1")):
            self.assertEqual(ask(logs, anchor=5, first=first)["first"]["status"], "unknown")
