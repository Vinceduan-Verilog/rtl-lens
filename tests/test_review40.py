"""Public MCP, local edit preview and Stop tests, without a live client."""

import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import answer_audit
import answer_review
import evidence
import protocol
import review_edits
import test_cdc_identity40 as fifo
import test_debug_selection as fixture
import test_index_claims40 as layout
import test_submission31 as submit
import test_time39 as budget


class Edits(unittest.TestCase):
    ask = submit.Submission.ask
    project = fixture.Selection.project
    before = "注释\r\nL1 fire=1\r\n1 ns = 8 ps\r\n断言原文"
    edit = dict(line=3, old="1 ns = 8 ps", new="1 ns = 1000 ps\n已核实")

    def test_mcp_checked_exact_draft(self):
        result = self.ask(previous_draft=self.before, edits=[self.edit])
        expected = self.before.replace(self.edit["old"], "1 ns = 1000 ps\r\n已核实")
        self.assertEqual(result["draft_sha256"], self.ask(draft=expected)["draft_sha256"])
        self.assertEqual(result["edit_receipt"]["edited_sha256"], result["draft_sha256"])
        delta = result["revision"]
        self.assertEqual(delta["edits"]["missing_or_replaced"], 1)
        self.assertEqual(delta["introduced"], 0)
        self.assertGreater(delta["no_longer_reported"], 0)
        self.assertNotIn("断言原文", str(result))

    def test_coordinates_and_rejections(self):
        edits = [self.edit, dict(line=4, old="断言原文", new="原文")]
        result = review_edits.apply(self.before, edits)
        self.assertEqual(result, review_edits.apply(self.before, list(reversed(edits))))
        self.assertTrue(result[0].endswith("已核实\r\n原文"))
        for change in [dict(line=True), dict(line=2), dict(line=0), dict(line=99),
                       dict(old=" 1 ns = 8 ps"), dict(new="1 ns = 8 ps"),
                       dict(new="x\rY"), dict(new="x\n"*8), dict(new=4), dict(new="\ud800"),
                       dict(extra=True)]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                answer_review.validate(dict(previous_draft=self.before, edits=[dict(self.edit, **change)]))
        for bad in [None, 3, [], [self.edit]*2, [self.edit]*9, [1]]:
            with self.assertRaises(ValueError):
                self.ask(previous_draft=self.before, edits=bad)
        for args in [dict(edits=edits), dict(edits=edits, draft="x", previous_draft=self.before)]:
            with self.assertRaises(ValueError):
                self.ask(**args)
        with self.assertRaises(ValueError):
            review_edits.apply("x\n" + "a"*4094, [dict(line=1, old="x", new="xx")])

    def test_cli_never_changes_file(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            source, edits, log = [root / n for n in ("answer.md", "changes.json", "steps.log")]
            source.write_bytes(self.before.encode("utf8"))
            edits.write_text(json.dumps([self.edit]), encoding="utf8")
            log.write_bytes(b"ps=1 EDGE clock=c scope=u sample=pre go=1\n")
            cmd = [sys.executable, "-IB", str(Path(__file__).resolve().parents[1] / "lens.py"),
                   "review-answer", "--edits", str(edits), "--capture", str(log), str(source)]
            output = json.loads(subprocess.check_output(cmd))
            self.assertEqual(output["edited_draft"], review_edits.apply(self.before, [self.edit])[0])
            self.assertEqual(source.read_bytes(), self.before.encode("utf8"))
            self.assertEqual(output["edit_receipt"]["original_sha256"], output["revision"]["previous_sha256"])

    def test_index_conflict_in_revision_and_hook(self):
        self.project({"regs.sv": layout.RTL})
        db = self.reader.root / "index.db"
        p = self.reader.root / "events.log"
        p.write_bytes(b"ps=7 WRITE scope=csr sample=pre clock=clk push=1 addr=1\n")
        old = "见 regs.sv:9，word[8:4] = tag"
        new = old.replace("8:4", "7:3")
        report = answer_audit.audit(new, evidence.Source(p), previous=old, checker_db=db)
        self.assertEqual(report["revision"]["introduced"], 1)
        self.assertEqual(report["edit_plan"]["check_lines"], [1])
        self.assertIn("8:4", budget.decide(report, 54)["reason"])
        protocol.attach(self.reader, p)
        out = protocol.invoke(self.reader, "transaction_chain", {"answer_review": {
            "previous_draft": old, "edits": [dict(line=1, old=old, new=new)]}})
        self.assertIn("index_claims", out["submission"]["conflicts"])
        self.assertEqual(out["revision"]["introduced"], 1)
        self.assertEqual(out["index_claims"]["issues"][0]["actual"], [8, 4])

    def test_budget_suppresses_only_weak_long_rewrite(self):
        report = budget.test_budget38.audit("说明\n" * 900)
        report.update(packed_hint="复核位宽", packed_unresolved=[2])
        self.assertNotIn("decision", budget.decide(report, 120))
        self.assertIn("保留首稿", budget.decide(report, 120)["systemMessage"])
        report["conflicts"] = 1
        self.assertEqual(budget.decide(report, 120)["decision"], "block")
        self.assertNotIn("decision", budget.decide(report, 120, retry=False))

    def test_conflicting_epoch_or_owner_vetoes_payload_match(self):
        for field in ("epoch", "generation", "txn_id", "transaction_id", "job_id", "channel"):
            raw = fifo.write(1) + " " + field + "=4\n" + fifo.read(2) + " " + field + "=5\n"
            out = self.ask(raw, draft="L1 写入，L2 接纳。")
            self.assertNotEqual(out.get("cdc_identity", {}).get("status"), "candidate")
        raw = fifo.write(1) + " job_id=4\n" + fifo.read(2) + " job_id=4\n" + fifo.state(2) + " job_id=5\n"
        out = self.ask(raw, draft="L1 写入，L2 接纳。")
        self.assertNotIn("state", out["cdc_identity"])

    def test_long_edit_cannot_hide_conflicts_or_lose_register_target(self):
        peer = layout.RTL.replace("csr", "peer").replace("[4:0]", "[3:0]").replace("7'd0", "8'd0")
        self.project({"regs.sv": layout.RTL, "peer.sv": peer})
        p = self.reader.root / "events.log"
        p.write_bytes(b"ps=7 WRITE scope=csr sample=pre clock=clk push=1 addr=1\n")
        protocol.attach(self.reader, p)

        def ask(**options):
            return protocol.invoke(self.reader, "transaction_chain", {"answer_review": options})

        old = "word[7:3] = tag"
        new = "word[8:4] = tag\n"*24 + old
        out = ask(previous_draft=old, draft=new, module="csr")
        self.assertTrue(out["index_claims"]["limited"])
        self.assertEqual(out["revision"]["status"], "inconclusive")
        self.assertIsNone(out["revision"]["no_longer_reported"])
        out = ask(previous_draft=old, draft="word[7:4] = tag", register_module="peer")
        self.assertEqual(out["index_claims"]["status"], "matched")
        self.assertEqual(out["revision"]["introduced"], 0)

    def test_unrelated_blocked_delta_cannot_force_a_rewrite(self):
        import early_state

        a = "ns=1 BUS scope=u clock=c sample=pre valid=1 ready=0 other_counter=4"
        b = a.replace("ns=1", "ns=2").replace("counter=4", "counter=5")
        samples = fifo.samples(a, b)
        self.assertTrue(early_state.review(samples))
        samples[1]["barrier"] = True
        self.assertFalse(early_state.review(samples))
        for draft in ("普通说明", "L1 未发现异常。"):
            report = budget.test_budget38.audit(draft, a, b)
            self.assertNotIn("decision", budget.decide(report, 120))

    def test_joined_identity_and_early_signal(self):
        text = "\n".join([fifo.write(1), fifo.read(2, gates="empty=1 valid=0 ready=1"),
                          fifo.read(3), ""])
        out = self.ask(text, draft="L1 写入，L3 接纳。")
        self.assertEqual(out["cdc_identity"]["consume"], 3)
        self.assertIn("detail", out["cdc_identity"]["basis"])
        out = self.ask(text.replace("ns=3", "ps=3"), draft="L3 接纳。")
        self.assertNotIn("cdc_identity", out)
        samples = ("ns=1 BUS clock=c sample=pre scope=u valid=1 ready=0 cursor=7\n"
                   "ns=1 BUS clock=c sample=post scope=u cursor=9\n"
                   "ns=2 BUS clock=c sample=pre scope=u cursor=9 valid=1 ready=1\n")
        out = self.ask(samples, draft="L3 首次异常 cursor=9")
        self.assertIn(2, out["early_state"]["missing_lines"])
