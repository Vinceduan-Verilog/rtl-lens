"""Static call selection under the existing two-caller and prefix budgets."""

import unittest
from unittest.mock import patch

import checker_path
import debug_clues
import debug_stimulus
import failure_sites
import test_debug_selection


_CHECK = """task automatic inspect(input int channel_id, input int stride,
                        input int expected_addr, input int observed);
  if (observed != expected_addr) $fatal(1, "register readback mismatch");
endtask
"""
_NO_ARGS = """task automatic inspect();
  if (observed != reference) $error("register readback mismatch");
endtask
"""
_PREPARE = "task prepare(input int entry_gap, input int channel); endtask\n"


def _calls(symptom, stimulus, header=_CHECK):
    finder = failure_sites.Candidates(symptom, debug_clues.focus(symptom))
    for name, text in [("run.sv", stimulus), ("checks.svh", header)]:
        raw = text.encode()
        finder.collect(name, raw, debug_stimulus.clean(raw) if finder.possible(raw) else None, {})
    result = finder.result()
    assert failure_sites._size(result) <= 1910
    callers = result["sites"][0]["callers"]
    assert len(callers) <= 2
    return callers


class CallerSelection(unittest.TestCase):
    project = test_debug_selection.Selection.project
    ask = test_debug_selection.Selection.ask

    def test_single_query_from_both_index_tiers(self):
        source = """module bench;
initial begin
  inspect(5, 11, 32'h0920, 32'h1900);
  inspect(11, 9, 32'h1900, 32'h0920);
  inspect(11, 5, 32'h1900, 32'h0920);
  inspect(11, 5, 32'h0920, 32'h1900);
end
endmodule
"""
        for tier in ("units", "full"):
            self.project({"run.sv": source, "checks.svh": _CHECK}, tier)
            out = self.ask("通道五正常，通道十一表项间隔 5，读回 0x1900，期望地址 0x920")
            lead = out["final_checks"]["sites"][0]
            self.assertEqual((lead["file"], lead["line"]), ("checks.svh", 3))
            self.assertEqual(len(lead["callers"]), 2)
            self.assertEqual(lead["callers"][0]["line"], 6, tier)
            self.assertLessEqual(out["coverage"]["bytes_read"], 2 * (len(source) + len(_CHECK)))

    def test_full_named_arguments_before_excerpt_truncation(self):
        calls = "".join(
            "inspect(.observed(x), .expected_addr(a), .stride(2), /*" + "z" * 110
            + f"*/ .channel_id({n}));\n" for n in (1, 4, 21)
        )
        for msg in ("通道二十一读回错误", "channel #21 readback mismatch", "channel_id=21读回不符"):
            first = _calls(msg, calls)[0]
            self.assertEqual(first["line"], 3, msg)
            self.assertEqual(first["arguments"]["channel_id"], "21")
            self.assertLessEqual(len(first["text"]), 132)

    def test_zero_one_and_sized_values_require_the_right_key(self):
        calls = """inspect(11, 1, 42, 0);
inspect(0, 11, 1, 42);
inspect(1, 4'd0, 8'h2a, 11);
"""
        self.assertEqual(_calls("通道一，表项步长为零，读回预期 0x2a", calls)[0]["line"], 3)

    def test_fields_in_adjacent_setup_without_reading_comments(self):
        calls = """initial begin
  cfg.channel = 5; cfg.stride = 11;
  inspect(i, s, e, got); // channel = 11; stride = 5;
  $display("configure(.channel(11),.stride(5));");
  inspect(i, s, e, got);
  prepare(.stride(5), .channel(11));
  launch();
  inspect(i, s, e, got);
  inspect(i, s, e, got);
end"""
        declaration = "\ntask prepare(input int channel, input int stride); endtask"
        self.assertEqual(_calls("通道十一，表项间隔 5 读回不符", calls + declaration)[0]["line"], 8)

    def test_previous_concrete_setup_has_scope_and_overwrite_boundaries(self):
        for block in ("begin cfg.stride = 5; end", "if (enable) cfg.stride = 5;",
                      "cfg.stride = 5; cfg.stride = 3;",
                      "cfg.stride = 5; cfg.stride = variable;",
                      "`ifdef X\ncfg.stride = 5;\n`endif\n",
                      "`define INIT cfg.stride = 5;\n",
                      "`define INIT a=0; cfg.stride = 5;\n"):
            calls = f"""initial begin
  inspect(i, s, e, got);
  {block}
  inspect(i, s, e, got);
  cfg.stride = 5;
  inspect(i, s, e, got);
end"""
            first = _calls("表项间隔 5，读回不符", calls)[0]
            self.assertEqual(first["line"], len(calls.splitlines()) - 1, block)

    def test_nearby_number_never_overrides_an_explicit_conflict(self):
        calls = """initial begin
  cfg.channel = 11;
  inspect(7, 11, 11, 11);
  inspect(11, 4, expected, got);
end"""
        self.assertEqual(_calls("通道十一读回不一致", calls)[0]["line"], 4)

    def test_no_evidence_from_source_line_width_or_another_field(self):
        calls = """inspect(i, s, e, got);
inspect(111, 11, 3, 11);
inspect(11'd2, stride, e, got);
inspect(3'd11, stride, e, got);
"""
        first = _calls("通道 11 读回不符 checks.svh:3", calls)[0]
        self.assertEqual(first["line"], 1)

    def test_healthy_comparison_is_not_a_second_requested_selector(self):
        calls = """inspect(7, s, e, got);
inspect(8, s, e, got);
inspect(10, s, e, got);
"""
        for symptom in ("通道7正常，通道十读回不符", "通道十读回错误，通道7作为正常对照",
                        "通道十读回不符，通道7正常", "通道十读回错，通道7（正常对照）",
                        "正常对照是通道7，通道十读回不符", "通道十读回不符，不是通道7"):
            self.assertEqual(_calls(symptom, calls)[0]["line"], 3, symptom)

    def test_indeterminate_ranges_are_not_single_selectors(self):
        calls = "inspect(4, s, e, got);\ninspect(11, s, e, got);"
        for selector in ("通道十一至十三", "通道十一和十二", "通道11-13", "通道 11.5",
                         "通道十一或十二", "channel 11..13", "不是通道11"):
            self.assertEqual(_calls(selector + "读回错误", calls)[0]["line"], 1, selector)

    def test_text_only_label_and_explicit_field_are_preserved(self):
        calls = """inspect(7, 2, 5, "first");
inspect(8, 5, 3, "tail");
"""
        header = _CHECK.replace("int stride", "int expected_count").replace(
            "int observed", "string observed")
        for symptom in ("tail readback mismatch", "expected_count=5 读回错误"):
            self.assertEqual(_calls(symptom, calls, header)[0]["line"], 2, symptom)

    def test_untrusted_declarations_cannot_supply_new_bindings(self):
        sig = "inspect(11, 5, 22, 33);"
        for header in (_CHECK + _CHECK, _CHECK.replace("input int stride", "ref int stride"),
                       "`ifdef A\n" + _CHECK + "`endif\n"):
            for row in _calls("通道十一读回错误", sig * 3, header):
                self.assertNotIn("arguments", row)
                self.assertNotIn("defaulted", row)

    def test_prior_positional_calls_need_a_local_signature_even_for_zero_arg_checks(self):
        calls = """initial begin
  prepare(11, 5); inspect();
  prepare(3, 11); inspect();
  prepare(5, 11); launch(); inspect();
end
"""
        symptom = "通道十一，表项间隔五，读回不符"
        row = _calls(symptom, calls + _PREPARE, _NO_ARGS)[0]
        self.assertEqual(row["line"], 4)
        self.assertNotIn("arguments", row)
        for declaration in ("", _PREPARE * 2, "\x60ifdef T\n" + _PREPARE + "\x60endif",
                            _PREPARE.replace("input int channel", "output int channel"),
                            "extern " + _PREPARE.split(" endtask")[0],
                            "module other;\n" + _PREPARE + "endmodule",
                            _PREPARE + "function int prepare(int n); endfunction",
                            _PREPARE + "prepare_flag=1;" * 98):
            self.assertEqual(_calls(symptom, calls + declaration, _NO_ARGS)[0]["line"], 2, declaration)
        self.assertEqual(_calls(symptom, calls, _NO_ARGS + _PREPARE)[0]["line"], 2)

    def test_unresolved_setup_does_not_leave_older_matching_values_active(self):
        for call in ("prepare(.channel(2), .channel(11));",
                     "prepare(.channel(11), .invalid(5));", "obj.prepare(5, 11);",
                     "prepare(.entry_gap(\x60GAP), .channel(11));"):
            calls = _PREPARE + f"""initial begin
  inspect();
  prepare(5, 11); {call} inspect();
end"""
            self.assertEqual(_calls("通道十一读回不符", calls, _NO_ARGS)[0]["line"], 3, call)

    def test_predecessor_declaration_search_is_bounded_and_cached(self):
        body = "".join(f"setup{n}(5, 11); inspect();\n" for n in range(40))
        for text, expected in ((body, 5), ("prepare(5,11); inspect();\n" * 80, 2)):
            with patch.object(checker_path, "_scan", wraps=checker_path._scan) as scan:
                _calls("通道十一，表项间隔 5 读回不符", _PREPARE + text, _NO_ARGS)
                self.assertEqual(scan.call_count, expected)

    def test_latest_setup_only_and_no_reach_across_call_or_window(self):
        symptom = "通道十一，表项间隔五，读回不符"
        for stop in ("prepare(5, 4);", "prepare(symbol, other);", "prepare(5);",
                     "launch();" * 8, "/*" + "y" * 780 + "*/",
                     "end begin", "\x60ifdef ALT\n\x60endif\n"):
            calls = f"""initial begin
  inspect();
  prepare(5, 11); {stop} inspect();
end
"""
            self.assertEqual(_calls(symptom, calls + _PREPARE, _NO_ARGS)[0]["line"], 2, stop)
        calls = "initial begin prepare(5, 11); inspect();\ninspect();\nprepare(5, 11); inspect(); end\n"
        rows = _calls(symptom, calls + _PREPARE, _NO_ARGS)
        self.assertEqual([row["line"] for row in rows], [1, 3])

    def test_expected_address_does_not_collide_with_other_expected_fields(self):
        header = _CHECK.replace("input int stride", "input int expected_bytes")
        calls = """inspect(2, 32'h900, 4, 32'h900);
inspect(3, 32'h900, 32'h2100, 4);
inspect(4, 4, 32'h900, 32'h2100);
"""
        for text in ("读回期望地址为 0x900", "故障地址读回 0x2100，期望 0x900",
                     "readback mismatch, expected address 0x900", "expected_addr=0x900读回不对",
                     "readback mismatch, expected addr=0x900"):
            self.assertEqual(_calls(text, calls, header)[0]["line"], 3, text)
