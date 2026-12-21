"""Check revised submissions through the bounded audit, actual CLI, and MCP."""
import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import answer_audit
import evidence
import register_review
import test_submission31

_LOG = "ns=1 BUS clock=c scope=s sample=pre payload=0x100\n"
_RTL = """module regs;
localparam logic [15:0] RUN = 16'h20, ALARM = 16'h24;
endmodule"""
_PROPERTY = """```systemverilog
assert property (@(posedge clk) disable iff (!reset_n)
    (complete && busy && kind == OK && !start) |-> owners[id])
else $error("bad owner %d",id);
```"""


class Revision(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.log = self.base / "events.log"
        self.log.write_text(_LOG, encoding="utf8")

    def compare(self, old, new):
        result = answer_audit.audit(new, evidence.Source(self.log), previous=old, source=_RTL)
        return result["revision"]

    def test_same_count_different_claim(self):
        out = self.compare("1 ns = 3 ps", "1 ns = 2 ps")
        self.assertEqual((out["introduced"], out["retained"], out["no_longer_reported"]), (1, 0, 1))
        self.assertEqual(out["status"], "contradicted")
        shifted = self.compare("1 ns = 3 ps", "说明\n1 ns = 3 ps")
        self.assertEqual((shifted["introduced"], shifted["retained"]), (0, 1))
        repeated = self.compare("1 ns = 3 ps", "1 ns = 3 ps\n1 ns = 3 ps")
        self.assertEqual((repeated["introduced"], repeated["retained"]), (1, 1))

    def test_register_source_is_parsed_once_per_request(self):
        with patch.object(register_review, "_scan", wraps=register_review._scan) as scan:
            self.compare("0x20=RUN", "0x24=RUN")
            self.assertEqual(scan.call_count, 1)
            self.compare("0x24=ALARM", "0x24=RUN")
            self.assertEqual(scan.call_count, 2)
            self.compare("正文", "结论")
            self.assertEqual(scan.call_count, 2)

    def test_register_replacement(self):
        old = "软件轮询 `0x20=0x02, 0x24=0`。"
        out = self.compare(old, "0x24=RUN。")
        self.assertEqual(out["introduced"], 1)
        self.assertEqual(out["no_longer_reported"], 0)
        self.assertEqual(out["new_issues"][0]["kind"], "register_address")
        for draft in [old, "APB 读 0x20=1, 0x24=0", "寄存器读回 0x20=1，0x24=0"]:
            self.assertEqual(answer_audit.audit(draft, evidence.Source(self.log))["conflicts"], 0)
        self.assertGreater(self.compare(old, old + "0x24=0。")["introduced"], 0)

    def test_formatting_and_mixed_readback(self):
        for formatted in ("- `0x24` = RUN", "* RUN @ 0x24", "2. RUN 地址是 0x0024"):
            delta = self.compare("0x24=RUN", formatted)
            self.assertEqual((delta["introduced"], delta["retained"]), (0, 1))
        for draft in ("寄存器地址 0x20，读回 RUN=0x1", "读回 RUN (0x1)",
                      "**寄存器读回**：0x20=1, 0x24=0"):
            self.assertEqual(self.compare("检查", draft)["introduced"], 0)
        out = self.compare("检查", "**寄存器读回**：0x20=1, 0x24=0。1 ns = 1 ps")
        self.assertEqual(out["introduced"], 1)

    def test_dropped_proof_and_untrusted_input(self):
        old = "L1 payload=0x100\n" + _PROPERTY
        out = self.compare(old, "修订")
        self.assertTrue(out["lost_primary"])
        self.assertEqual(out["lost_references"], [1])
        self.assertEqual(out["status"], "inspect")
        plain = "assert property (@(posedge clk) a |-> b);"
        report = answer_audit.audit("结论", evidence.Source(self.log), previous=plain)
        self.assertTrue(report["revision"]["lost_primary"])
        self.assertIn("systemMessage", answer_audit._hook(report, True, True))
        for draft in ["示例：\n0x24=RUN", "0x24=RUN | CTRL", "0x24=RUN % 2"]:
            self.assertFalse(register_review.review(draft, source=_RTL))
        for text in ["x" * 4097, "```sv\n1 ns = 2 ps", "1 ns = 2 ps\n" * 40]:
            result = self.compare(text, "修订")
            self.assertEqual(result["status"], "inconclusive")
            self.assertIsNone(result["introduced"])

    def test_cli_previous_and_hook(self):
        first, source = self.base / "before.md", self.base / "map.sv"
        first.write_text("0x20=RUN", encoding="utf8")
        source.write_text(_RTL, encoding="utf8")
        cli = [sys.executable, "-IB", "-X", "utf8",
               str(Path(__file__).resolve().parents[1] / "lens.py"),
               "review-answer", "--previous", str(first), "--capture", str(self.log),
               "--register-source", str(source), "--register-module", "regs"]
        text = "INERT_SENTINEL\n0x24=RUN"
        report = json.loads(subprocess.check_output(cli, input=text.encode()))
        self.assertEqual(report["revision"]["introduced"], 1)
        self.assertEqual(report["registers"]["issues"][0]["actual"], "0x20")
        data = json.dumps(dict(hook_event_name="Stop", stop_hook_active=True,
                               last_assistant_message=text))
        feedback = json.loads(subprocess.check_output(
            cli + ["--claude-stop", "--close-loop"], input=data.encode()))
        self.assertNotIn("decision", feedback)
        self.assertIn("新增", feedback["systemMessage"])
        self.assertIn("L2", feedback["systemMessage"])
        self.assertNotIn("INERT_SENTINEL", str(feedback))

    def test_public_api(self):
        import answer_review
        ask = test_submission31.Submission().ask
        out = ask(_LOG, draft="L1 payload=0x110", previous_draft="L1 payload=0x100")
        self.assertEqual(out["revision"]["introduced"], 1)
        self.assertIn("revision", out["submission"]["conflicts"])
        self.assertEqual(out["revision"]["current_sha256"], out["draft_sha256"])
        for args in [dict(previous_draft="abc"), dict(previous_draft="", draft="x"),
                     dict(register_module="regs"), dict(register_module="../a", draft="x")]:
            with self.assertRaises(ValueError):
                answer_review.validate(args)

    def test_concurrent_trigger(self):
        out = answer_audit.audit(_PROPERTY, evidence.Source(self.log))
        self.assertEqual(out["primary"]["concurrency"]["scenario"], "concurrent_nonmember")
        self.assertIn("并发", answer_audit._hook(out, True, True)["reason"])
        self.assertEqual(out["conflicts"], 0)
