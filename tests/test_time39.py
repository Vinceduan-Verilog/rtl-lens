"""Exercise the optional review allowance independently of the model."""
import json
import subprocess
import sys
import unittest
from unittest.mock import patch
from tempfile import TemporaryDirectory
from pathlib import Path

import answer_audit
import review_time
import test_budget38

BAD = "1 ns = 5 ps"


def decide(result, seconds, calls=3, retry=True):
    with patch("review_time.time.monotonic", return_value=102):
        return review_time.decide(result, retry=retry, remaining=calls, seconds=seconds,
                                  started=100, hook=answer_audit._hook)


class TimeBudget(unittest.TestCase):
    def test_invalid_combination(self):
        for value in (True, -1, 86401, 1.0, "50"):
            with self.assertRaises(ValueError):
                review_time.validate(value, True)
        with self.assertRaises(ValueError):
            review_time.validate(0, False)
        review_time.validate(None, False)
        review_time.validate(86400, True)

    def test_budget_includes_local_time(self):
        report = test_budget38.audit(BAD)
        skipped = decide(report, 16)
        self.assertNotIn("decision", skipped)
        self.assertIn("核实", skipped["systemMessage"])
        for seconds in [17, 61, 62, 151]:
            response = decide(report, seconds)
            self.assertEqual(response["decision"], "block")
            self.assertNotIn("补查", response["reason"])
            self.assertIn("不再调用", response["reason"])
        self.assertIn("最多补查一次", decide(report, 152)["reason"])
        self.assertNotIn("最多补查一次", decide(report, 152, 0)["reason"])
        for seconds in [0, 61, 62, 900, None]:
            self.assertNotIn("decision", decide(report, seconds, retry=False))

    def test_soft_gap_cannot_displace_contradiction(self):
        report = test_budget38.audit("L1 amount=8")
        self.assertEqual(decide(report, 0), {})
        self.assertNotIn("decision", decide(report, 60))
        report["packed_hint"] = "按字段检查"
        self.assertNotIn("decision", decide(report, 61))
        self.assertIn("按字段检查", decide(report, 62)["reason"])
        report["mapping_hint"] = "核实端口"
        self.assertIn("核实端口", decide(report, 61)["reason"])

    def test_local_hints_preserve_blocked_edge_and_checker(self):
        report = test_budget38.audit(BAD + "\n" + test_budget38._RISK)
        report.update(mapping_hint="核实端口", packed_hint="核实位段",
                      final_checks=test_budget38.site(),
                      segments=dict(visibility=dict(gaps=[dict(code="conflicting_wait")],
                                                    waits=[dict(line=3)], accept=dict(line=5))))
        reason = decide(report, 120)["reason"]
        for key in ("阻塞", "records.svh:45", "核实端口", "核实位段"):
            self.assertIn(key, reason)

    def test_stop_cli_and_width(self):
        with TemporaryDirectory() as folder:
            capture = Path(folder) / "sample.log"
            capture.write_text("ns=1 DATA scope=m clock=c sample=pre count=1\n", encoding="utf8")
            cmd = [sys.executable, "-IB", str(Path(__file__).resolve().parents[1] / "lens.py"),
                   "review-answer", "--capture", str(capture), "--claude-stop", "--close-loop"]
            draft = "修复后 data={8'd5,8'd0,8'd6}=0x56"
            for seconds, active, retry in [(120, False, True), (120, True, False), (0, False, False)]:
                data = json.dumps(dict(hook_event_name="Stop", last_assistant_message=draft,
                                       stop_hook_active=active)).encode()
                out = json.loads(subprocess.check_output(cmd + ["--review-seconds", str(seconds)], input=data))
                self.assertEqual(out.get("decision") == "block", retry, out)
                self.assertTrue("reason" in out or "systemMessage" in out)
