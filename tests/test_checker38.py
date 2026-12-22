"""Independent testbench fixtures for the bounded static end-of-chain finder."""

import json
import unittest
from unittest.mock import patch

import debug_literals
import failure_sites as checks
import test_debug_selection as fixture
import test_evidence_search as nested


SCORE = """
task automatic verify_packet(input int slot, input int expected_crc);
  if (armed[slot] &&
      (hash_q[slot] !== expected_crc)) begin
    $fatal(1, "packet CRC mismatch slot %d", slot);
  end
endtask
"""
DRIVER = """
module driver;
  initial begin
    // verify_packet(4, 0);
    $display("verify_packet(4, 1)");
    verify_packet(2, 8'h35);
    verify_packet(4, 8'h87);
  end
endmodule
"""
RANGE = """
module mm;
  task automatic service;
    if (do_pop && (ptr + len > SIZE))
      $fatal(1, "read outside RAM");
    if (push && (tail + run > SIZE))
      $fatal(1, "write outside RAM");
  endtask
endmodule
"""
MSG = "载荷内容正确，但槽位4上报校验和不匹配，期望值0x87。"


class CheckerTests(unittest.TestCase):
    project = fixture.Selection.project
    ask = fixture.Selection.ask

    def test_comparison_arguments_read_before_guard(self):
        self.project({"tb.sv": """
task automatic compare_status;
  reg_read(base, unrelated);
  reg_read(base+4, value);
  reg_read(base+8, flags);
  if (flags && value != want) $fatal(1, "status mismatch");
endtask
"""})
        lead = self.ask("状态字不匹配")["final_checks"]["sites"][0]
        self.assertEqual([r["line"] for r in lead["read_candidates"]], [4, 5])

    def test_duplicate_basenames_cannot_be_a_unique_location(self):
        nested.EvidenceSearch.make(self, {"a/s.sv": RANGE, "b/s.sv": SCORE})
        out = checks.for_draft(self.r, "内存写越界 s.sv:7", [])
        self.assertEqual(out["priority"], "tentative")
        self.assertEqual(out["draft_reference"], "ambiguous")
        full = checks.annotate(out, "内存写越界 a/s.sv:7")
        self.assertEqual(full["draft_reference"], "exact")

    def test_sample_a_bench_beyond_dense_generated_paths(self):
        from contextlib import closing
        import sqlite3

        nested.EvidenceSearch.make(self, {"tb/s.sv": SCORE})
        with closing(sqlite3.connect(str(self.root / "index.sqlite"))) as db:
            db.executemany("INSERT INTO src(path,lang,size) VALUES (?,'sv',0)",
                           [(f"{stem}/m{n}.sv",) for stem in ("rtl", "zzz") for n in range(4200)])
            db.commit()
        self.assertEqual(checks.for_draft(self.r, MSG, [])["sites"][0]["file"], "tb/s.sv")

    def test_assertion_pass_action_and_truncated_prefix(self):
        self.project({"tb.sv": """
assert property(req |-> response) $error("CRC mismatch");
assert property (a |=> b) else $fatal(1, "checksum mismatch");
"""})
        out = self.ask("tb.sv:2")["final_checks"]
        self.assertEqual(out["sites"][0]["gate"], "assert_pass")
        self.assertEqual(out["priority"], "tentative")
        with patch("debug_literals.PREFIX", 40):
            self.assertIsNone(checks.for_draft(self.reader, MSG, []))

    def test_diagnostic_without_physical_location(self):
        self.project({"score.svh": SCORE})
        out = checks.for_draft(self.reader, "待核对", [dict(line=8, text="FATAL: CRC mismatch")])
        self.assertEqual(out["sites"][0]["line"], 5)
        self.assertNotIn("report_line", out["sites"][0])

    def test_guard_and_actual_arguments_in_both_tiers(self):
        for tier in ("units", "full"):
            with self.subTest(tier=tier):
                self.project({"score.svh": SCORE, "stim.sv": DRIVER}, tier)
                result = self.ask(MSG)
                out = result["final_checks"]
                self.assertEqual(out["status"], "static_candidates")
                self.assertEqual(out["priority"], "specific")
                self.assertTrue(out["partial"])
                lead = out["sites"][0]
                self.assertEqual(lead["line"], 5)
                self.assertEqual(lead["condition_line"], 3)
                self.assertEqual(lead["condition"], "if (armed[slot] && (hash_q[slot] !== expected_crc))")
                self.assertEqual(lead["scope"], "verify_packet")
                self.assertEqual(lead["gate"], "if_true")
                self.assertEqual([r["line"] for r in lead["callers"]], [7, 6])
                self.assertTrue(all(r["file"] == "stim.sv" for r in lead["callers"]))
                self.assertLessEqual(result["coverage"]["bytes_read"], 2 * (len(SCORE) + len(DRIVER)))
                self.assertNotIn("callers", self.ask(MSG, file="score.svh")["final_checks"]["sites"][0])
                self.assertNotIn("final_checks", self.ask(MSG, module="driver"))

    def test_direction_outweighs_other_checks_and_healthy_context(self):
        self.project({"memory.sv": RANGE, "score.svh": SCORE})
        for direction, loc in (("写", 7), ("读", 5)):
            text = "前一帧校验和正确，内存报" + direction + "越界"
            out = self.ask(text)["final_checks"]
            self.assertEqual(out["sites"][0]["line"], loc)
            self.assertEqual(out["priority"], "specific")
            self.assertNotIn("report_line", out["sites"][0])

    def test_draft_mentions_are_exact_and_do_not_change_verdict(self):
        self.project({"score.svh": SCORE, "stim.sv": DRIVER})
        for text, status in (
            ("复核 score.svh:3。", "exact"),
            ("验证 score.svh:5。", "exact"),
            ("score.svh:51", "missing"),
            ("stim.sv:5", "missing"),
            ("检查器 verify_packet", "exact"),
            ("verify_packet_count", "missing"),
            ("stim.sv:7 verify_packet(4, 8'h87)", "missing"),
        ):
            with self.subTest(text=text):
                out = checks.for_draft(self.reader, MSG + text, [])
                self.assertEqual(out["status"], "static_candidates")
                self.assertEqual(out["draft_reference"], status)
                self.assertLessEqual(len(json.dumps(out, ensure_ascii=False).encode()), 2048)

    def test_log_location_is_not_a_path_and_partial_rows_do_not_count(self):
        self.project({"memory.sv": RANGE})
        row = dict(text="FATAL: ../../memory.sv:5: read outside RAM", line=8)
        out = checks.for_draft(self.reader, "内存写越界", [row])
        self.assertEqual(out["sites"][0]["file"], "memory.sv")
        self.assertEqual(out["sites"][0]["line"], 5)
        self.assertEqual(out["sites"][0]["report_line"], 8)
        self.assertEqual(out["draft_reference"], "missing")
        for flag in ("unterminated", "clipped", "truncated", "weak_time_field"):
            partial = checks.for_draft(self.reader, "内存写越界", [dict(row, **{flag: True})])
            self.assertEqual(partial["sites"][0]["line"], 7)
            self.assertNotIn("report_line", partial["sites"][0])

    def test_assertion_action_label_and_bare_assertions(self):
        self.project({"tb.sv": r"""
module tb;
  ready_bad: assert property (@(posedge clk) req |=> ack)
    else $error("reply absent");
  other: assert(enable && parity_ok);
  assert property (count < LIMIT);
  if (idle) $display("idle"); $stop;
endmodule
"""})
        sites = self.ask("Assertion failed: ready_bad")["final_checks"]["sites"]
        self.assertEqual(sites[0]["line"], 4)
        self.assertEqual(sites[0]["condition_line"], 3)
        self.assertEqual(sites[0]["gate"], "assert_fail")
        self.assertEqual(sites[0]["label"], "ready_bad")
        for n in (5, 6):
            out = self.ask(f"断言失败 tb.sv:{n}")["final_checks"]
            self.assertEqual(out["sites"][0]["line"], n)
            self.assertEqual(out["sites"][0]["gate"], "assert_fail")
        site = self.ask("tb.sv:7")["final_checks"]["sites"][0]
        self.assertNotIn("condition", site)

    def test_skip_decoys_and_keep_multiline_uvm_call(self):
        self.project({"score.svh": r"""
// $fatal(1, "CRC mismatch");
initial $display("if (x) $fatal(1, 'CRC mismatch')");
§define CRCBAD $error("CRC mismatch")
§define BAD(name) \
   $error("CRC mismatch")
if (enable)
  §uvm_error("BAD_CRC",
             $sformatf("CRC mismatch ; got %x", digest))
""".replace("§", chr(96))})
        out = self.ask("UVM_ERROR [BAD_CRC]")["final_checks"]
        self.assertEqual(len(out["sites"]), 1)
        self.assertEqual(out["sites"][0]["line"], 8)
        self.assertIn("digest", out["sites"][0]["text"])

    def test_clipped_condition_and_tied_sites_are_tentative(self):
        self.project({"score.svh": SCORE + SCORE})
        tied = checks.for_draft(self.reader, "校验和不匹配，检查器 verify_packet", [])
        self.assertEqual(tied["priority"], "tentative")
        self.assertEqual(tied["draft_reference"], "ambiguous")
        self.project({"score.svh": SCORE.replace("armed", "x || " * 60 + "armed")})
        clipped = checks.for_draft(self.reader, MSG, [])
        self.assertEqual(clipped["priority"], "tentative")
        self.assertTrue(clipped["sites"][0]["condition"].endswith("…"))

    def test_managed_reader_and_missing_project(self):
        self.project({"score.svh": SCORE})

        class Client:
            def call(_, name, args, read):
                return read(self.reader, name, args)

        out = checks.for_draft(Client(), MSG, [])
        self.assertEqual(out["sites"][0]["line"], 5)
        for reader in (None, object()):
            self.assertIsNone(checks.for_draft(reader, MSG, []))
        with patch.object(Client, "call", return_value={"state": "running"}):
            self.assertIsNone(checks.for_draft(Client(), MSG, []))
        (self.reader.root / "score.svh").write_bytes(b"stale\n")
        stale = checks.for_draft(self.reader, MSG, [])
        self.assertEqual(stale["status"], "unavailable")
        self.assertTrue(stale["needs_refresh"])
        self.assertEqual(stale["sites"], [])

    def test_clipped_secondary_reference_does_not_become_missing(self):
        prefix = "read(1,crc);\nread(2,expected);\nread(3,armed);\n"
        guard = "if (crc != expected" + " && armed" * 22 + ") "
        draft = "CRC 校验和不匹配。实际比较见 tb.sv:5"
        for length in (1, 137):
            raw = prefix + "".join(
                guard + '$fatal(1, "CRC ' + hint + '测' * length + '");\n'
                for hint in ("mismatch", "")
            )
            self.project({"tb.sv": raw})
            report = checks.for_draft(self.reader, draft, [])
            self.assertEqual(report["draft_reference"], "ambiguous")
            if length > 1:
                self.assertEqual(report["omitted"], 1)

    def test_tiny_budget_and_report_after_many_earlier_checks(self):
        pad = 'if (flag) $error("misc");\n' * 140
        self.project({"tb.sv": pad + SCORE, "other.sv": RANGE})
        out = self.ask("tb.sv:145")["final_checks"]
        self.assertEqual(out["sites"][0]["line"], 145)
        with patch("failure_sites._REVIEW_BYTES", 91), patch(
            "debug_literals._read", wraps=debug_literals._read
        ) as read:
            checks.for_draft(self.reader, MSG, [])
            self.assertLessEqual(sum(c.args[2] for c in read.call_args_list), 91)

    def test_terminal_event_and_stale_peer_do_not_claim_execution(self):
        self.project({"memory.sv": RANGE, "stale.svh": SCORE})
        (self.reader.root / "stale.svh").write_bytes(b"bad")
        out = checks.for_draft(self.reader, "请核实", [dict(line=9, text="ns=9 MEMORY ptr=57")])
        self.assertEqual(out["priority"], "tentative")
        self.assertTrue(out["needs_refresh"])
        self.assertEqual(out["status"], "static_candidates")
        self.assertNotIn("report_line", out["sites"][0])
        self.assertIsNone(checks.for_draft(self.reader, "请核实", []))
