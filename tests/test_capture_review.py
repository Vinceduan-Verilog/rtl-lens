"""Exercise checker and raw event observations through the public MCP surface."""

import unittest
from unittest.mock import patch

import test_debug_selection as fixture
import test_sampled_cdc as samples

import capture_review
from protocol import attach, invoke

DUT = """module dut;
  logic valid;
endmodule
"""
TB = """module tb;
  // if (addr) $fatal(1, "AWaddr");
  initial $display("AW $fatal(1);");
  initial if (awaddr != expected)
    $fatal(1, "AWaddr mismatch");
  initial if (strobe)
    `uvm_error("CHECK", "byte strobe mismatch")
endmodule
"""


class ReportReview(unittest.TestCase):
    project = fixture.Selection.project
    ask = fixture.Selection.ask

    def log(self, text):
        self.project({"tb.sv": TB, "dut.sv": DUT})
        p = self.reader.root / "run.log"
        p.write_bytes(text.encode("utf-8"))
        attach(self.reader, p)
        return p

    def trace(self, **kw):
        return invoke(self.reader, "trace_events", dict(tail=True, **kw))

    def test_candidates_and_scope(self):
        self.project({"tb.sv": TB, "dut.sv": DUT}, "units")
        result = self.ask("写地址不匹配，字节使能错误，tb.sv:5")
        checks = result["final_checks"]
        self.assertEqual(checks["status"], "static_candidates")
        self.assertEqual(
            [(x["line"], x["condition_line"]) for x in checks["sites"]], [(5, 4), (7, 6)]
        )
        self.assertTrue(checks["sites"][0]["reported_basename_line"])
        self.assertNotIn("final_checks", self.ask("写地址错误", module="dut"))
        self.assertNotIn("final_checks", self.ask("写地址错误", file="dut.sv"))
        self.assertNotIn("capture_review", result)

    def test_markers_and_icarus_location(self):
        self.log(
            "UVM_ERROR : 0\nUVM_FATAL : 0\ninfo: ERROR never happened\n"
            "UVM_ERROR tb.sv(7) @ 45ns: [CHECK] mismatch\n"
            "FATAL: ../src/tb.sv:5: AW mismatch\n      Time: 46ns  Scope: tb.a\n"
        )
        packet = self.trace(limit=1)["capture_review"]
        self.assertEqual(packet["first_report_in_window"]["line"], 4)
        fatal = packet["fatal_in_window"]
        self.assertEqual(fatal["line"], 5)
        self.assertEqual(fatal["reported"], {"file": "tb.sv", "line": 5})
        self.assertEqual((fatal["scope"], fatal["time"], fatal["detail_line"]), ("tb.a", "46", 6))
        self.assertEqual(packet["window"]["time_unit"], "ns")
        self.assertEqual(packet, self.ask("写地址错误")["capture_review"])
        self.assertNotIn("capture_review", self.ask("写地址错误", module="dut"))
        self.assertNotIn("capture_review", self.trace(terms="AW"))
        self.assertNotIn("capture_review", invoke(self.reader, "trace_events", {}))

    def test_provisional_and_partial(self):
        self.log("UVM_FATAL : 0\nERROR: wrong data\nFATAL: tb.sv:5: out")
        packet = self.trace()["capture_review"]
        self.assertTrue(packet["fatal_in_window"]["provisional"])
        self.assertIn("unterminated", packet)
        self.assertEqual(packet["first_report_in_window"]["line"], 2)
        self.assertNotIn("time", packet["fatal_in_window"])

    def test_summary_zeros_and_empty_tail(self):
        self.log("UVM_ERROR : 0\n# UVM_FATAL : 0\n")
        self.assertNotIn("capture_review", self.trace())

    def test_unfiltered_cdc_and_stale(self):
        p = self.log("\n".join(x["text"] for x in samples.crossing()) + "\n")
        result = self.trace(limit=1)
        self.assertEqual(len(result["rows"]), 1)
        path = result["capture_review"]["sampled_cdc"]
        self.assertEqual(path["consume"]["line"], 6)
        self.assertEqual(len(path["not_consumed"]), 4)
        self.assertEqual(self.ask("写地址错误")["capture_review"]["sampled_cdc"], path)
        p.write_bytes(b"changed\n")
        self.assertNotIn("capture_review", self.trace())
        self.assertNotIn("sampled_cdc", self.ask("写地址错误").get("capture_review", {}))
        (self.reader.root / "tb.sv").write_bytes(b"changed\n")
        self.assertNotIn("final_checks", self.ask("写地址错误"))

    def test_large_automatic_skip(self):
        self.log(("line" * 200 + "\n") * 340 + "FATAL: message\n")
        self.assertNotIn("capture_review", self.ask("写地址错误"))
        self.assertEqual(self.trace()["capture_review"]["fatal_in_window"]["line"], 341)

    def test_invalid_timing_never_certifies_crossing(self):
        self.log(samples._PUSH + "\nns=5 ns=6 RESET\n" + samples._POP + "\n")
        self.assertTrue(self.trace()["partial"])
        self.assertNotIn("sampled_cdc", self.trace().get("capture_review", {}))

    def test_byte_tail_never_certifies_crossing(self):
        self.log("ignore me\n" * 50 + samples._PUSH + "\n" + samples._POP + "\n")
        with patch("evidence._MAX_BYTES", 280):
            result = self.trace()
        self.assertTrue(result["partial"])
        packet = result["capture_review"]
        self.assertTrue(packet["window"]["partial"])
        self.assertEqual(packet["sampled_cdc"]["status"], "partial")
        self.assertNotIn("consume", packet["sampled_cdc"])

    def test_budget_never_elides_qualifiers(self):
        self.log("FATAL: last line")
        packet = self.trace()["capture_review"]
        for size in range(60, 800, 29):
            out = {"rows": ["x" * 65]}
            capture_review.attach(out, packet, size)
            self.assertEqual(out["rows"], ["x" * 65])
            if "capture_review" in out:
                self.assertIn("verify", out["capture_review"])
                self.assertIn("window", out["capture_review"])
                self.assertTrue(out["capture_review"]["fatal_in_window"]["provisional"])

    def test_byte_tail_preserves_candidate_when_only_quality_notes_are_added(self):
        text = (samples._PUSH + "\n" + samples._POP + "\n").replace("ns=", "time=")
        for extra in ("t=8 X\n", "time=8 X", "t=8 X"):
            with self.subTest(extra=extra), patch("evidence._MAX_BYTES", 280):
                self.log("ignore me\n" * 50 + text + extra)
                result = self.trace()
                self.assertTrue(result["tail_window_only"])
                self.assertTrue(result["confidence"])
                path = result["capture_review"]["sampled_cdc"]
                self.assertEqual(path["status"], "partial")
                self.assertNotIn("consume", path)
                self.assertNotIn("line", path["write"])
                self.assertEqual(path["write"]["byte"], len("ignore me\n") * 50)
        self.log("ignore me\n" * 50 + text + "time=8 time=9 X\n")
        with patch("evidence._MAX_BYTES", 280):
            result = self.trace()
        self.assertTrue(result["partial"])
        self.assertNotIn("tail_window_only", result)
        self.assertNotIn("sampled_cdc", result.get("capture_review", {}))

    def test_extract_only_the_first_error_and_first_real_fatal_location(self):
        self.log(
            "UVM_ERROR tb.sv(7) @ 45ns: [CHECK] mismatch\n" * 1024
            + "UVM_FATAL : 0\nFATAL: tb.sv:5: timeout\n"
            + "Time: 46ns  Scope: tb.a\nFATAL: tb.sv:12: another\n"
        )
        with patch("capture_review.parse", wraps=capture_review.parse) as parse:
            packet = self.trace(limit=1)["capture_review"]
        self.assertEqual(parse.call_count, 2)
        self.assertEqual(packet["first_report_in_window"]["line"], 1)
        self.assertEqual(packet["first_report_in_window"]["reported"]["line"], 7)
        fatal = packet["fatal_in_window"]
        self.assertEqual((fatal["line"], fatal["time"], fatal["reported"]["line"]), (1026, "46", 5))

    def test_line_tail_keeps_physical_positions_without_certifying_the_read(self):
        self.log("earlier\n" * 17 + samples._PUSH + "\n" + samples._POP + "\nns=8 X")
        with patch("evidence._MAX_LINES", 3):
            result = self.trace()
        self.assertTrue(result["partial"])
        self.assertTrue(result["tail_window_only"])
        path = result["capture_review"]["sampled_cdc"]
        self.assertEqual(path["status"], "partial")
        self.assertEqual(path["write"]["line"], 18)
        self.assertEqual(path["read_candidate"]["line"], 19)
        self.assertNotIn("consume", path)

    def test_preview_does_not_override_static_source_freshness(self):
        self.log("ns=1 ERROR\n")
        stale = {"status": "stale", "verify": "Capture changed. Reopen the service."}
        with patch("capture_review.preview", return_value=stale):
            static = self.ask("写地址错误")
            self.assertEqual(static["capture"]["status"], "stale")
            self.assertNotIn("capture_review", static)
            self.assertNotEqual(static["freshness"]["status"], "stale")
            reviewed = invoke(self.reader, "transaction_chain", {"review": True})
            self.assertEqual(reviewed["status"], "stale")
            self.assertEqual(reviewed["freshness"]["status"], "stale")
            self.assertNotIn("capture_review", reviewed)
            self.assertNotIn("proof", reviewed)

    def test_evicted_same_edge_cannot_certify_a_write(self):
        suffix = "\n".join((samples._PUSH, samples._POP, *["ns=9 NOTE"] * 510)) + "\n"
        for excluded in ("ns=4.0 RESET", "RESET", "ns=4 valid=0", "ns=4 RESET\n" + samples._PUSH):
            with self.subTest(excluded=excluded):
                self.log(excluded + "\n" + suffix)
                packet = self.trace(limit=1)["capture_review"]
                self.assertTrue(packet["window"]["partial"])
                self.assertEqual(packet["window"]["clipped_ticks"], ["4"])
                self.assertNotIn("consume", packet.get("sampled_cdc", {}))
        for excluded in ("ns=3 RESET", samples._PUSH, samples._PUSH + "\n" + samples._PUSH):
            with self.subTest(excluded=excluded):
                self.log(excluded + "\n" + suffix)
                packet = self.trace(limit=1)["capture_review"]
                self.assertNotIn("clipped_ticks", packet["window"])
                self.assertEqual(packet["sampled_cdc"]["status"], "observed")

    def test_focused_window_excludes_only_the_incomplete_group(self):
        def event(time, text):
            return dict(time=time, text=text, line=1, byte=0)

        for extra in ("ns=7.00 RESET", "nrst=0", '{"event":"RESET"}'):
            w = capture_review.Window()
            w.exclude(event("3", "ns=3 RESET"))
            rows = [event("4", samples._PUSH), event("7", samples._POP), event("7.0", "ns=7.0 X")]
            for i, row in enumerate(rows, 2):
                row["line"] = i
                w.visit(row)
            w.exclude(event("7", samples._POP))
            w.exclude(event("7.00" if extra.startswith("ns") else "", extra))
            w.exclude(event("8", "ns=8 Y"))
            self.assertEqual(w.boundary_ticks(), ["7.0"])
            trusted = w.trusted_rows()
            self.assertEqual([r["line"] for r in trusted if r.get("clipped")], [3, 4])
            self.assertFalse(any(row.get("clipped") for row in rows))
            packet = w.packet(dict(partial=False, time_unit="ns"))
            self.assertNotIn("consume", packet.get("sampled_cdc", {}))
        w = capture_review.Window()
        w.visit(event("4", samples._PUSH))
        w.exclude(event("5", "ns=5 X"))
        w.exclude(event("", "RESET"))
        self.assertFalse(w.boundary_ticks())

    def test_duplicates_do_not_hide_a_different_same_time_record(self):
        w = capture_review.Window()
        for n in range(514):
            text = "ns=7 RESET" if n == 0 else samples._POP
            w.visit(dict(time="7", text=text, line=n + 1, byte=n * 99))
        self.assertEqual(w.boundary_ticks(), ["7"])
        self.assertEqual(sum(bool(r.get("clipped")) for r in w.trusted_rows()), 512)
        w.visit(dict(time="8", text="ns=8 NEW", line=515, byte=51500))
        self.assertNotIn("clipped", w.trusted_rows()[-1])
