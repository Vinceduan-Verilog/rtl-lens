"""Physical array selectors and packed register coordinates are distinct claims."""

import json
import unittest

import index_claims as check
import test_debug_selection as fixture


RTL = """module csr(
  input logic clk, push,
  input logic [1:0] addr,
  input logic [4:0] tag,
  input logic [3:0] state,
  output logic [15:0] word
);
  logic [7:0] fifo [1:3];
  assign word = {7'd0, tag, state};
  always_ff @(posedge clk) if (push) fifo[addr] <= data;
endmodule
"""


def sample(fields="addr=1 seq=3 push=1", line=7, **extras):
    return dict(line=line, time="35", text="ns=35 PUSH scope=csr clock=clk sample=pre " + fields,
                **extras)


class IndexClaims(unittest.TestCase):
    project = fixture.Selection.project

    def run_check(self, draft, *samples, module=""):
        return check.review(self.reader, draft, samples, module)

    def test_layout_two_directions_and_width(self):
        self.project({"regs.sv": RTL})
        for phrase in ("word[7:3] = tag", "tag 对应 word[7:3]", "tag 字段占 [7:3]",
                       "寄存器 [7:3] 是字段 tag"):
            with self.subTest(phrase=phrase):
                out = self.run_check("第一行\n见 regs.sv:9，" + phrase)
                item, = out["issues"]
                self.assertEqual((item["line"], item["source_line"]), (2, 9))
                self.assertEqual((item["field"], item["owner"]), ("tag", "word"))
                self.assertEqual(item["actual"], [8, 4])
                self.assertIn("[8:4]", check.hint(out))
                yes = self.run_check(phrase.replace("7:3", "8:4"))
                self.assertEqual(yes["status"], "matched")
                self.assertFalse(check.hint(yes))
        item, = self.run_check("字段 tag 位宽为 4 位")["issues"]
        self.assertEqual((item["source_line"], item["actual"]), (4, 5))

    def test_local_slice_is_not_layout(self):
        self.project({"regs.sv": RTL})
        for draft in ("tag[3:0] = 5", "tag[3:0]", "输出 {7'd0, tag[4:0], state[3:0]}",
                      "寄存器布局 {7'd0, tag[8:4], state[3:0]}",
                      "word[7:4]=tag[3:0]", "word[7:4]=tag + 1", "word[7:4]=tag.abc",
                      "示例：word[7:3] = tag", "word[7:3] 不是 tag",
                      "~~~sv\nword[7:3] = tag\n~~~", "> word[7:3] = tag"):
            with self.subTest(draft=draft):
                self.assertFalse(self.run_check(draft))
        out = self.run_check("regs.sv:9 寄存器布局 {7'd0, tag[9:5], state[3:0]}")
        self.assertEqual((out["unchecked"], out["conflicts"]), (1, 0))
        self.assertIn("[8:4]", check.hint(out))

    def test_malformed_or_conditional_rtl(self):
        for before, after in [
            ("7'd0", "8'd0"), ("7'd0", "pad"), ("7'd0", "7"),
            ("tag, state", "tag, tag[3:0]"), ("tag, state", "tag, state+1"),
            ("tag, state", "tag, state[5:2]"), ("assign word", "assign word = 0; assign word"),
            ("[4:0]", "[W-1:0]"), ("assign word", "`ifdef HAS_WORD\n assign word"),
        ]:
            with self.subTest(after=after):
                self.project({"regs.sv": RTL.replace(before, after)}, "units")
                self.assertFalse(self.run_check("word[7:3] = tag").get("issues"))

    def test_unique_module_and_fresh_source(self):
        self.project({"regs.sv": RTL, "peer.sv": RTL.replace("csr", "peer")}, "units")
        self.assertFalse(self.run_check("word[7:3] = tag"))
        self.assertEqual(self.run_check("regs.sv:9 word[7:3] = tag")["conflicts"], 1)
        self.assertFalse(self.run_check("peer.sv:9 word[7:3] = tag", module="csr"))
        self.assertEqual(self.run_check("word[7:3] = tag", module="csr")["conflicts"], 1)
        (self.reader.root / "regs.sv").write_text("module csr; endmodule")
        self.assertFalse(self.run_check("word[7:3] = tag", module="csr"))
        self.project({"regs.sv": RTL, "dup.sv": RTL})
        self.assertFalse(self.run_check("word[7:3] = tag", module="csr"))
        self.project({"regs.sv": RTL + RTL.replace("csr", "peer")})
        self.assertFalse(self.run_check("regs.sv:20 word[7:3] = tag", module="csr"))
        self.assertEqual(self.run_check("regs.sv:20 word[7:3] = tag")["issues"][0]["module"], "peer")

    def test_physical_selector_is_a_hint(self):
        self.project({"regs.sv": RTL})
        out = self.run_check("L7 逻辑序号为 3，写入 fifo[3]", sample())
        item, = out["unresolved"]
        self.assertEqual(out["conflicts"], 0)
        self.assertEqual((item["source_line"], item["sample_line"]), (10, 7))
        self.assertEqual((item["selector"], item["observed"]), ("addr", 1))
        self.assertIn("物理下标", check.hint(out))
        self.assertEqual(self.run_check("L7 写入 fifo[1]", sample())["matched"], 1)
        for idx in (0, 4):
            out = self.run_check(f"写入 fifo[{idx}]")
            self.assertEqual(out["issues"][0]["bounds"], [1, 3])
        self.assertFalse(self.run_check("L7 读取 tag[9]", sample()))
        self.assertFalse(self.run_check("L7 逻辑序号 fifo[9]", sample()))

    def test_no_cross_row_inference(self):
        self.project({"regs.sv": RTL})
        for samples in [(sample(), sample()), (sample(line=8),), (sample("seq=1"), sample(line=8)),
                        (sample("addr=x"),), (sample("seq=1 addr=2 addr=3"),),
                        (sample(clipped=True),), (sample("addr=2 phase=post"),),
                        (sample("addr=1 rst_n=0"),), (sample("addr=1 seq=3"),)]:
            with self.subTest(samples=samples):
                out = self.run_check("L7 写入 fifo[3]", *samples, module="csr")
                self.assertNotIn("observed", out["unresolved"][0])
        self.assertFalse(self.run_check("L7 写入 fifo[3]", sample(), module="peer"))

    def test_same_tick_barriers_and_timestamp_consistency(self):
        self.project({"regs.sv": RTL})
        reset = dict(line=8, time="35", text="ns=35 RESET scope=csr")
        draft = "L7 写入 fifo[1]"
        for rows in ((sample(), reset), (reset, sample()), (sample(barrier=True),),
                     (dict(sample(), time="36"),), (sample(), dict(reset, time="35.0")),
                     (sample(), sample(line=8, barrier=True)), (sample(), sample("rst_n=0", 8)),
                     (sample(), dict(reset, text="ns=35 FLUSH")), (sample(), sample(line=8, clipped=True))):
            with self.subTest(rows=rows):
                self.assertFalse(self.run_check(draft, *rows).get("matched"))
                result = self.run_check(draft, *rows, module="csr")
                self.assertEqual((result["matched"], result["unchecked"]), (0, 1))
                self.assertNotIn("observed", result["unresolved"][0])
        later = dict(reset, time="36", text="ns=36 RESET scope=csr")
        self.assertEqual(self.run_check(draft, sample(), later)["matched"], 1)

    def test_report_clock_aliases_and_ambiguous_probes(self):
        self.project({"regs.sv": RTL})
        draft = "L7 写入 fifo[1]"
        other = sample("push=1 addr=2", line=8)
        for rows in ((sample("push=1 addr=1 severity=UVM_ERROR"),),
                     (sample("push=1 addr=1 domain=foo"),), (sample("push=1 addr=1 clk=other"),),
                     (sample("push=1 addr=1 level=UVM_WARNING"),),
                     (sample("push=1 addr=1 type=ASSERTION"),),
                     (sample(), other), (other, sample()), (sample(), sample(line=8))):
            with self.subTest(rows=rows):
                result = self.run_check(draft, *rows, module="csr")
                self.assertEqual((result["matched"], result["unchecked"]), (0, 1))
                self.assertNotIn("observed", result["unresolved"][0])
        for before, after in (("PUSH", "OTHER"), ("scope=csr", "scope=other"),
                              ("clock=clk", "clock=aclk"), ("pre", "post")):
            peer = dict(other, text=other["text"].replace(before, after))
            self.assertEqual(self.run_check(draft, sample(), peer)["matched"], 1)
        self.assertEqual(self.run_check(draft, sample("addr=1 push=1 domain=clk"))["matched"], 1)

    def test_local_declarations_can_shadow_any_access_operand(self):
        access = "if (push) fifo[addr] <= data;"
        for local in ("logic [1:0] addr; addr=2;", "int addr;", "logic [1:0] tmp, addr;",
                      "logic push;", "logic [7:0] fifo [0:1];", "addr = 2;"):
            with self.subTest(local=local):
                src = RTL.replace(access, "begin " + local + " " + access + " end")
                self.project({"regs.sv": src})
                out = self.run_check("L7 写入 fifo[1]", sample())
                self.assertEqual((out["matched"], out["unchecked"]), (0, 1))
                self.assertNotIn("observed", out["unresolved"][0])
        src = RTL.replace(access, "begin logic [1:0] tmp; " + access + " end")
        self.project({"regs.sv": src})
        self.assertEqual(self.run_check("L7 写入 fifo[1]", sample())["matched"], 1)

    def test_only_complete_positive_claims(self):
        self.project({"regs.sv": RTL})
        for draft in ("word[7:4] 是 tag 的低 4 位", "word[7:4] 是 tag 的一部分",
                      "word[7:4] = tag % 16", "tag 位宽为 4 + 1", "tag 位宽为 4 位 + 1 位",
                      "tag 位宽为 4 * 2", "tag 位宽为 4 或 5", "word[7:3] = tag 不正确",
                      "word[7:3] = tag，结论不正确。", "word[7:3] = tag，其实是错的",
                      "tag 的低 4 位对应 word[7:4]", "tag 位宽为 4.5 位"):
            with self.subTest(draft=draft):
                self.assertFalse(self.run_check(draft))
        self.assertEqual(self.run_check("word[7:3] 对应 tag 字段。")["conflicts"], 1)
        self.assertEqual(self.run_check("tag 位宽为 4 位，word[7:3] 是 tag。")["conflicts"], 2)

    def test_read_write_and_static_indices(self):
        src = RTL.replace("endmodule", "  wire [7:0] pop_data = fifo[2];\nendmodule")
        self.project({"regs.sv": src})
        out = self.run_check("L7 读取 fifo[1]", sample())
        self.assertEqual(out["unresolved"][0]["static_index"], 2)
        self.assertIn("静态数组下标", check.hint(out))
        self.assertEqual(self.run_check("L7 读取 fifo[2]", sample())["matched"], 1)
        self.assertEqual(self.run_check("L7 写入 fifo[1]", sample())["matched"], 1)
        self.assertFalse(self.run_check("L7 读取 fifo[2] 后写入 fifo[1]", sample())["checked"])
        for fields in ("push=0 addr=1", "push=x addr=1", "push=1 addr=1 edge=negedge"):
            item, = self.run_check("L7 写入 fifo[3]", sample(fields))["unresolved"]
            self.assertNotIn("observed", item)

    def test_partial_membership_and_local_select(self):
        self.project({"regs.sv": RTL})
        self.assertEqual(self.run_check("word[7:4] 属于 tag")["matched"], 1)
        self.assertEqual(self.run_check("word[6:2] 属于 tag")["conflicts"], 1)
        self.project({"regs.sv": RTL.replace("[4:0]", "[9:0]").replace("tag, state", "tag[7:3], state")})
        self.assertFalse(self.run_check("拼接 {7'd0, tag[7:3], state}"))
        self.assertEqual(self.run_check("word[8:4] 对应 tag")["matched"], 1)

    def test_never_match_a_subexpression_or_shadow(self):
        self.project({"regs.sv": RTL})
        for draft in ("word[7:3] = tag()", "word[7:3] = tag::ID", "word[7:3] = tag != 0",
                      "word[7:3] = tag or state", "dut.word [7:3] = tag", "tag[4:0] = data",
                      "word[7:3] = tag [4:0]", "foo[2:1] = bar", "word[7:3] = tag & state"):
            with self.subTest(draft=draft):
                self.assertFalse(self.run_check(draft))
        for before, after in [
            ("assign word", "always_comb if(push) word"),
            ("assign word", "if (SELECT) assign word"),
            ("assign word", "always_comb begin logic [3:0] tag; word"),
        ]:
            src = RTL.replace(before, after)
            if "begin" in after:
                src = src.replace("state};", "state}; end")
            self.project({"regs.sv": src})
            self.assertFalse(self.run_check("word[7:3] = tag").get("issues"))

    def test_size_and_safe_stop(self):
        self.project({"private.sv": RTL.replace("tag", "INERT_TEXT")})
        out = self.run_check("word[7:3] = INERT_TEXT\n" * 500)
        self.assertLessEqual(len(json.dumps(out)), 2304)
        self.assertGreater(out["omitted_issues"], 0)
        self.assertNotIn("INERT_TEXT", check.hint(out))
        self.assertNotIn("private", check.hint(out))
        self.assertFalse(self.run_check("x" * 32769))
        self.assertFalse(check.review(None, "word[7:3] = tag", []))

    def test_partial_checks_cannot_grant_a_match(self):
        self.project({"regs.sv": RTL})
        yes = "word[8:4] = tag\n"
        self.assertEqual(self.run_check(yes * 24)["status"], "matched")
        out = self.run_check(yes * 24 + "word[3:0] = tag")
        self.assertTrue(out["claim_limit_hit"])
        self.assertEqual((out["status"], out["matched"]), ("inconclusive", 24))
        self.assertIn("未核实", check.hint(out))
        for extra in ("absent.sv:9 word[7:3] = tag", "foo[7:3] = tag", "regs.sv:99 word[7:3] = tag"):
            with self.subTest(extra=extra):
                out = self.run_check(yes + extra)
                self.assertTrue(out["limited"])
                self.assertEqual((out["status"], out["skipped"]), ("inconclusive", 1))
        self.assertEqual(self.run_check("word[7:3] = tag\n" + yes * 24)["status"], "contradicted")

    def test_managed(self):
        self.project({"regs.sv": RTL})
        reader = self.reader

        class Managed:
            def call(self, name, args, callback):
                return callback(reader, name, args)

        class Busy:
            def call(self, name, args, callback):
                return {"state": "busy"}

        self.assertFalse(check.review(Busy(), "word[7:3] = tag", []))
        self.assertEqual(check.review(Managed(), "word[7:3] = tag", [])["conflicts"], 1)
