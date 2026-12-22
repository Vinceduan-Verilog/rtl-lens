"""Exercise identical checker evidence through the client, standalone CLI and Stop."""
import json
import sqlite3
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import answer_audit
import evidence
import failure_sites
import answer_review
import protocol
from navigate import Reader

CLI = [sys.executable, "-I", "-B", "-X", "utf8", str(Path(__file__).resolve().parents[1] / "lens.py")]
DRAFT = "L1 校验和与预期不匹配，CRC 错误。"
RTL = """module monitor;
task automatic compare_crc(input [7:0] expected, got);
  if (got != expected)
    $fatal(1, "CRC mismatch SENTINEL");
endtask
initial compare_crc(7, 4);
endmodule
"""


class ReviewIntegration(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.log = self.root / "events.log"
        self.log.write_text("ns=10 RESULT clock=ck scope=test sample=pre crc=4\n", encoding="utf8")
        self.src = self.root / "tb.sv"
        self.src.write_text(RTL, encoding="utf8")
        self.db = self.root / "index.db"
        subprocess.run(CLI + ["index", "--db", str(self.db), "--root", str(self.root),
                              "--source", "tb.sv"], cwd=self.root, capture_output=True, check=True)

    def review(self, text, *flags, active=None, db=True):
        cmd = CLI + ["review-answer", "--capture", str(self.log), *flags]
        if db:
            cmd.extend(["--checker-db", str(self.db)])
        if active is not None:
            cmd.extend(["--claude-stop", "--close-loop"])
            text = json.dumps(dict(hook_event_name="Stop", last_assistant_message=text,
                                   stop_hook_active=active, remaining_calls=0,
                                   checker_db="ignored.db"))
        run = subprocess.run(cmd, cwd=self.root, input=text.encode(), capture_output=True, timeout=20)
        self.assertEqual(run.returncode, 0, run.stderr)
        return json.loads(run.stdout)

    def test_read_only_index_and_same_candidate(self):
        original = self.db.read_bytes()
        self.assertNotIn("final_checks", self.review(DRAFT, db=False))
        checks = self.review(DRAFT)["final_checks"]
        self.assertEqual(checks["draft_reference"], "missing")
        self.assertEqual(checks["status"], "static_candidates")
        site = checks["sites"][0]
        self.assertEqual((site["condition_line"], site["line"], site["callers"][0]["line"]), (3, 4, 6))
        reader = Reader(self.db)
        try:
            protocol.attach(reader, self.log)
            out = protocol.invoke(reader, "transaction_chain", {"answer_review": {"draft": DRAFT}})
            self.assertEqual(out["status"], "review_required")
            self.assertEqual(out["final_checks"], checks)
        finally:
            reader.db.close()
        self.assertEqual(original, self.db.read_bytes())
        self.assertEqual(self.review(DRAFT + " 检查器 tb.sv:4。")["final_checks"]["draft_reference"], "exact")

    def test_feedback_only_coordinates_then_stop(self):
        first = self.review(DRAFT, "--remaining-calls", "1", active=False)
        self.assertEqual(first["decision"], "block")
        self.assertIn("tb.sv:4", first["reason"])
        for unsafe in ("SENTINEL", "compare_crc", "got != expected"):
            self.assertNotIn(unsafe, first["reason"])
        self.assertNotIn("decision", self.review(DRAFT, "--remaining-calls", "0", active=False))
        self.assertNotIn("decision", self.review(DRAFT, active=True))
        self.assertNotIn("decision", self.review(DRAFT + " 检查器 tb.sv:4。", active=False))
        self.assertFalse((self.root / "ignored.db").exists())

    def test_bad_index_cannot_hide_numeric_contradictions(self):
        self.db.unlink()
        for missing in (True, False):
            if not missing:
                self.db.write_bytes(b"wrong format")
            draft = DRAFT + "\n1 ns = 2 ps"
            out = self.review(draft)
            self.assertEqual(out["status"], "contradicted")
            self.assertEqual(out["final_checks"]["status"], "unavailable")
            hook = self.review(draft, "--remaining-calls", "0", active=False)
            self.assertEqual(hook["decision"], "block")
            self.assertIn("unavailable", hook["systemMessage"])
            self.assertEqual(self.db.exists(), not missing)

    def test_bad_root_metadata_is_local_to_checker(self):
        with sqlite3.connect(self.db) as db:
            db.execute("UPDATE meta SET v=? WHERE k='root'", (b"bad",))
        db.close()
        report = self.review("1 ns = 2 ps")
        self.assertEqual(report["status"], "contradicted")
        self.assertEqual(report["final_checks"]["status"], "unavailable")

    def test_already_cited_source_locations(self):
        report = dict(sites=[dict(file="tb/monitor.sv", line=4)])
        for ref in ("./tb/monitor.sv:4", "[tb](tb/monitor.sv#L4)", "monitor.sv#L4"):
            self.assertEqual(failure_sites.annotate(report, ref)["draft_reference"], "exact")
        for ref in ("./other/monitor.sv:4", "../tb/monitor.sv#L4", "tb/monitor.sv#L41"):
            self.assertEqual(failure_sites.annotate(report, ref)["draft_reference"], "missing")

    def test_explicit_rejections_do_not_consume_a_revision(self):
        prop = "assert property (@(posedge k) disable iff (!rst_n) active && done |-> owners[i]);"
        texts = [label + "\n~~~sv\n" + prop + "\n~~~"
                 for label in ("原断言错误，应删除：", "不要使用：", "do not use:", "别这样写：")]
        for text in texts + ["不推荐：`" + prop + "`"]:
            result = answer_audit.audit(text, evidence.Source(self.log))
            self.assertEqual(result["candidates"]["excluded"], 1)
            self.assertNotIn("decision", answer_audit._hook(result, True, True))
        result = answer_audit.audit("不推荐旧方案。改用：`" + prop + "`", evidence.Source(self.log))
        self.assertEqual(answer_audit._hook(result, True, True)["decision"], "block")

    def test_reduced_summary_keeps_citation_and_conflict(self):
        status = dict(file="m.sv", line=72, condition_line=71, condition="x" * 230)
        out = answer_review._bounded(dict(
            status="contradicted", conflicts=1, final_checks=dict(
                sites=[status] * 3, priority="tentative", draft_reference="ambiguous")
        ), 700)
        self.assertEqual(out["status"], "contradicted")
        self.assertEqual(out["final_checks"]["omitted"], 2)
        self.assertEqual(out["final_checks"]["draft_reference"], "ambiguous")
        self.assertEqual(out["final_checks"]["sites"][0]["line"], 72)
        self.assertLessEqual(len(protocol.encode(out).encode()), 700)
