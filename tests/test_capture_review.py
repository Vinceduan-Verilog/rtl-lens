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
