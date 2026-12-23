"""Bounded lexical call witnesses for independent synthetic task declarations."""
import unittest

import debug_stimulus
import failure_sites
import test_debug_selection


_HEADER = """task automatic verify(
    input int slot,
    input logic [7:0] expected = choose(2, {a,b}),
    input string label = "one, two"
);
    if (crc[slot] != expected) $fatal(1, "CRC mismatch");
endtask
"""


def inspect(call, header=_HEADER, extra=""):
    finder = failure_sites.Candidates("CRC mismatch", "CRC mismatch")
    for name, text in [("score.svh", header), ("stim.sv", call), ("extra.sv", extra)]:
        raw = text.encode()
        finder.collect(name, raw, debug_stimulus.clean(raw) if finder.possible(raw) else None, {})
    result = finder.result()
    assert failure_sites._size(result) <= 1910
    return result["sites"][0]


class CheckerArguments(unittest.TestCase):
    def test_mixed_named_and_ordered(self):
        site = inspect("""
// verify(0);
initial verify(
    index[fn(1,2)],
    .label("ok,  fine"), /*.expected(bad),*/
    .expected({v, w})
);
""")
        self.assertEqual((site["task_line"], site["line"]), (1, 6))
        row, = site["callers"]
        self.assertEqual((row["file"], row["line"]), ("stim.sv", 3))
        self.assertEqual(row["arguments"], dict(slot="index[fn(1,2)]", label='"ok,  fine"',
                                               expected="{v, w}"))
        self.assertEqual(row["defaulted"], [])

    def test_slots_defaults_and_comments(self):
        for args in ["4", "4, ,", "4, /* spare */", ".expected(), .slot(4)", "4, .label()"]:
            row, = inspect(f"verify({args});")["callers"]
            self.assertEqual(row["arguments"], dict(slot="4", expected="choose(2, {a,b})",
                                                   label='"one, two"'), args)
            self.assertEqual(row["defaulted"], ["expected", "label"])
        header = _HEADER.replace("input int slot", "input int_value=9")
        self.assertEqual(inspect("verify();", header)["callers"][0]["arguments"]["int_value"], "9")

    def test_do_not_reassign_omitted_positions(self):
        for args in ["", ",3", "2, .slot(3)", "2,,.expected(9)", ".slot(1),3",
                     ".slot(2), .slot(1)", "2, .missing(4)", "1,2,3,4", ".slot()",
                     ".slot(2)+f(3)", "f({1,2])", "1, .label(\x60MACRO)"]:
            row, = inspect(f"verify({args});")["callers"]
            self.assertNotIn("arguments", row, args)
            self.assertNotIn("defaulted", row)

    def test_overloads_and_complex_declarations_are_not_bound(self):
        for extra in [_HEADER, "function int verify(int a); endfunction",
                      "extern task verify(input int x);", "task T::verify(int x); endtask",
                      " ".join(["verify_flag=1;"] * 98)]:
            row, = inspect("verify(1);", extra=extra)["callers"]
            self.assertNotIn("arguments", row, extra)
        for formal in ("ref int slot", "output int slot", "input custom_t slot"):
            row, = inspect("verify(1);", _HEADER.replace("input int slot", formal))["callers"]
            self.assertNotIn("arguments", row)
        for text in ["obj . verify(1);", "obj:: verify(2);", "/* verify(1); */",
                     'initial $display("verify(1);");', "verify(" + "1 " * 600 + ");"]:
            self.assertNotIn("callers", inspect(text))

    def test_parameterized_return_types_are_declarations(self):
        for result in ["logic [$clog2(N)-1:0]", "pkg#(3)::ret_type"]:
            extra = f"function automatic {result} verify(input int other); endfunction"
            row, = inspect("initial verify(1);", extra=extra)["callers"]
            self.assertEqual(row["file"], "stim.sv")
            self.assertNotIn("arguments", row)

    def test_default_arguments_cannot_cross_exclusive_branches(self):
        for directive in ["\x60else", "\x60elsif ALT", "\x60ifdef INNER\n\x60endif\n\x60else"]:
            header = "\x60ifdef ENABLE\n" + _HEADER + directive + "\ninitial verify(1);\n\x60endif"
            row, = inspect("", header)["callers"]
            self.assertNotIn("arguments", row)
        header = "\x60ifdef ENABLE\n" + _HEADER + "initial verify(1);\n\x60endif"
        self.assertEqual(inspect("", header)["callers"][0]["arguments"]["slot"], "1")

    def test_only_the_reported_declaration_can_supply_formals(self):
        extra = "task verify(input int unrelated); endtask"
        for n in (180, 1100):
            header = _HEADER.replace("automatic ", "automatic /*" + "a" * n + "*/ ")
            row, = inspect("initial verify(1);", header, extra)["callers"]
            self.assertEqual(row["file"], "stim.sv")
            self.assertNotIn("arguments", row)


class CheckerRetrieval(unittest.TestCase):
    project = test_debug_selection.Selection.project
    ask = test_debug_selection.Selection.ask

    def test_generic_dispatch_order(self):
        self.project({"tb.sv": """
task evaluate;
  if (actual_data != expected_data) $fatal(1, "data mismatch");
  if (winner != reference_order[pos]) $fatal(1, "arbiter grant differs");
endtask
"""})
        for request in ("调度次序与参考值不符", "仲裁顺序和参考值不一致", "派发先后不符"):
            result = self.ask(request)["final_checks"]
            self.assertEqual(result["sites"][0]["line"], 4, request)
        explicit = self.ask("仲裁顺序不一致 tb.sv:3")["final_checks"]
        self.assertEqual(explicit["sites"][0]["line"], 3)

    def test_detailed_error_readback_beats_status(self):
        self.project({"tb.sv": """
task verify_report;
  if (bad_mask != model_mask) $fatal(1, "fault record status register mismatch");
  if (fault_addr != model_addr || fault_bytes != model_bytes) $fatal(1, "fields differ");
endtask
"""})
        for message in ("故障记录中地址读回与预期不符", "错误详情中读回字节数与参考值不符"):
            site = self.ask(message)["final_checks"]["sites"][0]
            self.assertEqual(site["line"], 4, message)
        explicit = self.ask("错误详情中地址和字节数读回不符 tb.sv:3")["final_checks"]
        self.assertEqual(explicit["sites"][0]["line"], 3)

    def test_order_reference_and_fault_address_without_detail_noun(self):
        self.project({"check.sv": """
initial begin
  if (seen[expected_lane]) $fatal(1, "duplicate dispatch by scheduler");
  if (expected_lane !== dut.issue_lane) $fatal(1, "winner wrong");
  if (status != wanted) $fatal(1, "register status read mismatch");
  if (addr_lo != target) $fatal(1, "fault address mismatch");
end
"""})
        for symptom, line in (("参考模型发现任务派发顺序异常", 4),
                              ("软件读到的故障地址不对", 6),
                              ("软件读到的故障地址不对 check.sv:5", 5)):
            self.assertEqual(self.ask(symptom)["final_checks"]["sites"][0]["line"], line)

    def test_read_value_and_strobes_outrank_unrelated_timeout(self):
        self.project({"sink.sv": """
initial begin
  if (n > 50) $fatal(1, "register status timeout");
  if (status !== expected) $fatal(1, "register status error");
  if (wstrb !== mask || wlast != last) $fatal(1, "bad data beat");
end
"""})
        for symptom, line in (("软件读回 0x17，期望 0x24", 4), ("写字节选通和末拍标志都错了", 5),
                              ("等待寄存器状态超时", 3)):
            self.assertEqual(self.ask(symptom)["final_checks"]["sites"][0]["line"], line)

    def test_defaulted_caller_survives_long_output(self):
        source = """
task automatic check_summary(input int source_index,
    input int expected_error_address,
    input int expected_byte_length,
    input int expected_class = get_class(default_profile, active_mode));
  reg_read(ERROR_BASE + ERROR_ADDRESS_OFFSET, actual_error_address);
  reg_read(ERROR_BASE + BYTE_COUNT_OFFSET, actual_byte_length);
  reg_read(ERROR_BASE + ERROR_CLASS_OFFSET, actual_error_class);
  if (actual_error_address !== expected_error_address ||
      actual_byte_length !== expected_byte_length ||
      actual_error_class !== expected_class)
    $fatal(1, "fault record detail mismatch: address %h expected %h length %d expected %d error class %d expected %d", actual_error_address, expected_error_address, actual_byte_length, expected_byte_length, actual_error_class, expected_class);
  if (pending) $fatal(1, "fault record pending");
  if (mask != expected_mask) $fatal(1, "fault status mismatch");
endtask
initial begin
  check_summary(1, first_transfer_address, first_transfer_length, explicit_class);
  check_summary(2, second_transfer_address, second_transfer_length);
end
"""
        self.project({"monitor.sv": source})
        out = self.ask("故障记录的地址、字节数和类别读回与预期不符")["final_checks"]
        self.assertLessEqual(failure_sites._size(out), 1910)
        lead = out["sites"][0]
        self.assertEqual(len(lead["read_candidates"]), 3)
        witness, = [c for c in lead["callers"] if c.get("defaulted")]
        self.assertEqual(witness["defaulted"], ["expected_class"])
        self.assertEqual(witness["arguments"]["expected_class"], "get_class(default_profile, active_mode)")
