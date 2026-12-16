"""Pasted log hints and source report attribution use only their arguments."""

import unittest

from debug_log import parse, report_match


class DebugLogTests(unittest.TestCase):
    def test_realistic_mixed_log(self):
        out = parse(
            "请帮忙看一下，先有告警，再发生错误：\n"
            "UVM_WARNING /ci/job/private/notices.svh(12) @ 2: uvm_test_top.env [CFG] default\n"
            "UVM_ERROR C:\\workspace\\vip\\agent.svh(321) @ 3: "
            "uvm_test_top.env.agents[3].mon [AXI/RESP] bus[3:0] mismatch\n"
            "UVM_FATAL later.sv:45 @ 4: uvm_test_top.env [FATAL_TX] stopped"
        )
        self.assertEqual(
            out["locations"],
            [
                {"file": "notices.svh", "line": 12},
                {"file": "agent.svh", "line": 321},
                {"file": "later.sv", "line": 45},
            ],
        )
        self.assertEqual(out["ids"], ["CFG", "AXI/RESP", "FATAL_TX"])
        self.assertEqual(out["components"], ["uvm_test_top.env", "uvm_test_top.env.agents[3].mon"])
        self.assertIn("UVM_ERROR", out["first_error"])
        self.assertIn("agent.svh:321", out["first_error"])
        self.assertNotIn("workspace", str(out))
        self.assertNotIn("private", str(out))

    def test_assertion_and_quoted_source(self):
        out = parse(
            '断言失败 "sim/out/axi.sv", line 204: tb.dut.u_foo.gen[2].a_check\n'
            "File: fifo.sv Line: 230\n 时序：reg[0] bus[31:0] a[idx] [5]。"
        )
        self.assertEqual(out["components"], ["tb.dut.u_foo.gen[2].a_check"])
        self.assertEqual(
            out["locations"], [{"file": "axi.sv", "line": 204}, {"file": "fifo.sv", "line": 230}]
        )
        self.assertEqual(out["ids"], [])

    def test_standalone_tags_and_dedup(self):
        self.assertEqual(parse("[TAG]")["ids"], ["TAG"])
        out = parse("查一下[TAG] 和 [DRV/BAD-ID]，再查 [TAG]。UVM_ERROR[CFG] [0] [3:2]")
        self.assertEqual(out["ids"], ["TAG", "DRV/BAD-ID", "CFG"])
        self.assertEqual(parse("UVM_ERROR : 0")["ids"], [])
        self.assertNotIn("first_error", parse("UVM_ERROR : 0"))

    def test_warning_mentioning_error(self):
        out = parse(
            "UVM_WARNING [ERROR] expected error\n"
            "UVM_FATAL [BAD][DETAIL] a.sv:56 [tag /private/project]"
        )
        self.assertEqual(out["first_error"], "UVM_FATAL a.sv:56 [BAD]")
        self.assertEqual(out["ids"], ["ERROR", "BAD", "DETAIL"])

    def test_fabricated_paths_stay_inert(self):
        out = parse(
            "UVM_FATAL /not/real/../../secrets/checker.sv:9:18 [BAD] "
            "smb://server/share/tb.fake.dir/rtl-2.vh(1) "
            "bad.sv(0) bad.sv:-1 bad.sv:9999999999999999 "
            "[C:/origin/secret] [../also_bad] [123]"
        )
        self.assertEqual(
            out["locations"], [{"file": "checker.sv", "line": 9}, {"file": "rtl-2.vh", "line": 1}]
        )
        self.assertEqual(out["ids"], ["BAD"])
        self.assertNotIn("secret", str(out))
        self.assertNotIn("tb.fake.dir", str(out))

    def test_empty_and_limits(self):
        self.assertEqual(parse(""), {"locations": [], "ids": [], "components": []})
        self.assertFalse(parse("x" * 10000 + " [BAD]")["ids"])
        out = parse(
            "\n".join("UVM_ERROR unit.sv:%d tb.u_%d [BAD_%d]" % (i, i, i) for i in range(1, 15))
        )
        for key in ("locations", "ids", "components"):
            self.assertEqual(len(out[key]), 6)
        self.assertEqual(out["ids"][-1], "BAD_6")
        self.assertLessEqual(len(out["first_error"]), 240)
        self.assertLessEqual(
            len(parse("UVM_FATAL err.sv:1 [BAD] tb.u_" + "n" * 230)["first_error"]), 240
        )

    def test_same_line_reports(self):
        for line in (
            '\x60uvm_error("CHK", "mismatch")',
            '\x60uvm_fatal_context ("CHK", desc, this)',
            '\x60uvm_warning(/* ID */ "CHK", msg)',
            'uvm_pkg::uvm_report_fatal ("CHK", msg);',
            'this.uvm_report_warning(.id("CHK"),.message(msg));',
            'uvm_report(UVM_ERROR, "CHK", msg);',
            '\x60uvm_error("CHK_EXTRA", "CHK") \x60uvm_fatal("CHK", msg)',
        ):
            with self.subTest(line=line):
                self.assertEqual(report_match(line, ["OTHER", "CHK"]), "CHK")

    def test_conflicting_ids_and_ordinary_strings(self):
        for line in (
            '\x60uvm_error("CHK_EXTRA", "CHK")',
            '\x60uvm_error("chk", "CHK")',
            '\x60uvm_error(id_var, "CHK")',
            'uvm_report_error("CHK".toupper(), msg);',
            'uvm_report_info("CHK", msg);',
            'uvm_report(UVM_INFO, "CHK", msg);',
            'other_uvm_report_error("CHK", msg);',
            '\x60uvm_info("CHK", msg, UVM_LOW)',
            'string tag="CHK"; // \x60uvm_error("CHK", msg)',
            '/* uvm_report_error("CHK", msg); */',
            'string x="call \x60uvm_error(\\"CHK\\",msg)";',
            'uvm_report_error(\n"CHK", msg);',
        ):
            with self.subTest(line=line):
                self.assertIsNone(report_match(line, ["CHK"]))
        self.assertIsNone(report_match('uvm_report_error("CHK", msg);', []))
        self.assertIsNone(report_match('uvm_report_error("CHK", msg);', "CHK_EXTRA"))
