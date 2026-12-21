"""Final text audit, including real stdio subprocess and an ambiguous assertion."""
import hashlib
import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import answer_audit
import evidence


class FinalText(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "sample.log"
        self.path.write_bytes(b"ns=1 BUS scope=u clock=clk phase=pre valid=1 ready=1 data=1\n")

    def audit(self, text):
        return answer_audit.audit(text, evidence.Source(self.path))

    def test_preserve_table_across_long_drafts(self):
        text = ("| 日志行 | 时间(ns) | 事件 |\r\n|---|---|---|\r\n" +
                "| L1 | 1 | " + "观" * 4000 + " |\r\n" + "| L1 | 1 | 当前总数为 32+2=66 字节 |\r\n" * 2)
        result = self.audit(text)
        self.assertEqual(result["draft_sha256"], hashlib.sha256(text.encode()).hexdigest())
        self.assertIn(5, {i["line"] for i in result["issues"]})
        self.assertEqual(result["skipped_lines"], [])
        self.assertEqual(self.audit("a"*4097)["skipped_lines"], [1])
        with self.assertRaises(ValueError):
            self.audit("a"*32769)

    def test_examples_comments_and_code(self):
        text = ("反例：\n1 ns = 1 ps\n\n> 1 ns = 1 ps\n    1 ns = 1 ps\n"
                "~~~\n" + "a"*4090 + "\n1 ns = 1 ps\n~~~\n0x62=0110_0010")
        self.assertFalse(self.audit(text)["conflicts"])
        result = self.audit(text+"\n1 ns = 1 ps\n~~~")
        self.assertTrue(result["unclosed_fence"])
        self.assertTrue(result["conflicts"])
        self.assertEqual(result["issues"][0]["line"], 11)

    def test_explicit_property_and_uncertain_binding(self):
        code = ("```sv\nproperty ignored; active |-> ok; endproperty\n"
                "property actual; cfg_en |-> ok; endproperty\n// assert property(ignored);\n")
        primary = self.audit(code+"assert property(actual);\n```")["primary"]
        self.assertEqual(primary["assertion_scope"]["gate"], "possible_config_only")
        self.assertEqual(self.audit(code+"```")["primary"]["assertion_scope"]["status"], "unknown")

    def test_stop(self):
        def run(raw, *flags):
            tool = str(Path(__file__).resolve().parents[1] / "lens.py")
            result = subprocess.run(
                [sys.executable, "-I", "-B", "-X", "utf8", tool, "review-answer",
                 "--capture", str(self.path), "--claude-stop", *flags],
                input=raw.encode(), capture_output=True, check=True, timeout=20)
            self.assertNotIn(b"SENTINEL", result.stdout)
            return json.loads(result.stdout)

        def event(active):
            return json.dumps(dict(hook_event_name="Stop", stop_hook_active=active,
                                   last_assistant_message="SENTINEL\n当前总数为 32+2=66 字节"))

        self.assertIn("systemMessage", run(event(False)))
        self.assertEqual(run(event(False), "--retry")["decision"], "block")
        self.assertIn("systemMessage", run(event(True), "--retry"))
        self.assertIn("systemMessage", run(event(False)[:-1]+',"stop_hook_active":false}', "--retry"))
        self.assertIn("systemMessage", run(json.dumps(dict(hook_event_name="Stop",
                      last_assistant_message="日志行 L999", stop_hook_active=False)), "--retry"))
