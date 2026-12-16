"""Counterexamples and ambiguity checks for source-level debug leads."""

from contextlib import closing
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from navigate import Reader
from protocol import invoke


TOOL = Path(__file__).resolve().parents[1]
SYMPTOM = "下游反压时，接收端偶尔少一拍数据，解除反压后又正常。"


class Diagnosis(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "local.db"

    def write(self, path, code):
        p = self.root / path
        p.parent.mkdir(exist_ok=True, parents=True)
        p.write_bytes(code.encode("utf8"))

    def build(self, mode="full"):
        subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                str(TOOL / "lens.py"),
                "index",
                "--mode",
                mode,
                "--root",
                str(self.root),
                "--db",
                str(self.path),
            ],
            check=True,
            capture_output=True,
        )
        r = Reader(self.path)
        self.addCleanup(r.db.close)
        return r

    def test_task_candidates_use_distinct_values_without_strings_and_comments(self):
        self.write(
            "tb/test.svh",
            """\
// task pause_all; check(16, 27, 81); endtask
task pause_idle;
  $display("16,27,81");
endtask
task automatic pause_rotation;
  drive(16); drive(27); drive(81);
  if (!same) $fatal(1, "bad");
endtask
""",
        )
        self.write("tb/dummy.svh", "task pause_low; drive(16); endtask")
        r = self.build("units")
        out = invoke(r, "debug_start", dict(symptom="暂停请求 27、81、16 乱序"))
        task = out["evidence"][0]
        self.assertEqual(
            (task["kind"], task["name"], task["line"]), ("test_task", "pause_rotation", 5)
        )
        self.assertEqual(task["checker_lines"], [7])
        self.assertEqual(task["nearby_small_values"], ["16", "27", "81"])
        self.assertTrue(all(row.get("name") != "pause_all" for row in out["evidence"]))
        scope = invoke(r, "debug_start", dict(symptom="暂停请求 27、81、16 乱序", module="absent"))
        self.assertEqual(scope["evidence"], [])

    def test_implicit_text_is_not_a_byte_address(self):
        self.write("bus.sv", "module bus; localparam ADDR=32'h2ffd; endmodule")
        r = self.build()
        self.assertNotIn("address_check", invoke(r, "debug_start", dict(symptom="expected 0x2ffd")))
        for length, pages in ((3, 0), (4, 1), (4100, 2)):
            result = invoke(
                r,
                "debug_start",
                dict(symptom="地址读回错误", address="0x2ffd", length_bytes=length, beat_bytes=32),
            )
            d = result["address_check"]
            self.assertEqual(
                (d["next_4k"], d["offset_in_beat"], d["bytes_to_next_4k"], d["boundaries_crossed"]),
                ("0x3000", 29, 3, pages),
            )
            self.assertIn("0x2ffd", result["evidence"][0]["matched"])
        for invalid in [
            dict(beat_bytes=8),
            dict(address="-1"),
            dict(address="12.5"),
            dict(address="0xFFFFFFFFFFFFFFFF", length_bytes=2),
            dict(address="0", beat_bytes=3),
            dict(address="0", length_bytes=False),
        ]:
            with self.assertRaises(ValueError):
                invoke(r, "debug_start", dict(symptom="bad read", **invalid))

    def test_local_state_writer_roles_and_ambiguity(self):
        src = """\
module read_error(input clk,good,input [3:0] idx,input [31:0] address,output logic [31:0] fault_addr);
  logic hit;
  logic [31:0] entries[16];
  assign hit = good;
  always_ff @(posedge clk) entries[idx] <= address;
  always_ff @(posedge clk) fault_addr <= hit ? entries[idx] : 32'b0;
endmodule
"""
        self.write("unique.sv", src)
        opts = {"symptom": "SLVERR 读请求的错误地址不符合预期"}
        r = self.build()
        data = invoke(r, "debug_start", opts)
        matched = [
            (e["name"], e["role"], e["line"]) for e in data["evidence"] if e["kind"] == "rhs_update"
        ]
        self.assertIn(("entries", "data_candidate", 5), matched)
        self.assertIn(("hit", "selector_candidate", 4), matched)
        self.assertIn("bus_error", data["categories"])
        self.write("duplicate.sv", src)
        self.assertFalse(
            any(
                e["kind"] == "rhs_update"
                for e in invoke(self.build(), "debug_start", opts)["evidence"]
            )
        )

    def test_bad_and_good_enables_produce_distinct_evidence(self):
        # Deliberately replace one guard only in a disposable copy.
        design = (TOOL / "example/rtl/byte_stage.sv").read_text("utf8")
        bad = design.replace("if (in_ready && in_valid)", "if (in_valid)")
        for source, expect in ((bad, "in_valid"), (design, "in_ready && in_valid")):
            self.write("buffer.sv", source)
            r = self.build()
            result = invoke(r, "debug_start", {"symptom": SYMPTOM})
            lead = next(x for x in result["signals"] if x["signal"] == "data_q")
            trace = invoke(r, "signal", {"module": lead["module"], "signal": lead["signal"]})
            self.assertEqual(trace["steps"][0]["conditions"], [expect])
            self.assertEqual(trace["steps"][0]["clock_events"], ["posedge clk"])
            self.assertNotIn("root_cause", result)
            r.db.close()

    def test_report_id_and_location_with_repeated_filenames(self):
        for folder in ("a", "b"):
            self.write(
                folder + "/check.svh",
                "class scb extends uvm_scoreboard;\n"
                "function void check_phase(uvm_phase phase);\n"
                '`uvm_error(\n "PKT_DROP", "Dropped beat")\nendfunction\nendclass\n',
            )
        r = self.build()
        out = invoke(
            r, "debug_start", {"symptom": "UVM_ERROR /outside/secret/check.svh(3) [PKT_DROP]"}
        )
        sites = out["evidence"]
        self.assertEqual(
            {v["file"] for v in sites if v["kind"] == "report"}, {"a/check.svh", "b/check.svh"}
        )
        self.assertEqual(sum(bool(v.get("ambiguous_basename")) for v in sites), 2)
        self.assertNotIn("outside/secret", str(out))
        filtered = invoke(
            r, "debug_start", {"symptom": "UVM_ERROR [PKT_DROP]", "file": "b/check.svh"}
        )
        self.assertEqual({v["file"] for v in filtered["evidence"]}, {"b/check.svh"})
        with self.assertRaises(ValueError):
            invoke(
                r, "debug_start", {"symptom": "UVM_ERROR [PKT_DROP]", "file": "../elsewhere.svh"}
            )

    def test_literal_report_and_config_pair_and_legacy_fallback(self):
        self.write("monitor.svh", (TOOL / "example/tb/stream_pkg.sv").read_text("utf8"))
        r = self.build()
        for expected in ("report", "report_preview"):
            out = invoke(r, "debug_start", {"symptom": "UVM_FATAL [CFG]"})
            self.assertEqual(
                [(x["kind"], x["line"]) for x in out["evidence"]][:3],
                [(expected, 18), ("config_get", 17), ("config_set", 53)],
            )
            if expected == "report":
                with closing(sqlite3.connect(str(self.path))) as writer:
                    writer.execute("DELETE FROM fact WHERE kind='report'")
                    writer.commit()

    def test_labeled_assertion_in_light_and_full_indexes(self):
        self.write(
            "ctrl.v",
            "module fifo(input clk,en,full);\n"
            "  no_overfill: assert property (@(posedge clk) en |-> !full);\nendmodule\n",
        )
        for mode in ("units", "full"):
            r = self.build(mode)
            out = invoke(r, "debug_start", {"symptom": "Assertion failed tb.dut.no_overfill"})
            self.assertEqual(out["evidence"][0]["name"], "no_overfill")
            self.assertEqual(out["evidence"][0]["line"], 2)
            self.assertEqual(bool(out["focus_candidates"]), mode == "units")
            if mode == "full":
                self.assertIn("full", out["evidence"][0]["detail"])
            r.db.close()

    def test_ai_supplied_vocabulary_finds_project_words(self):
        self.write(
            "bridge.v",
            "module gateway(input token_return,output gated);\n"
            "  assign gated = !token_return;\nendmodule\n",
        )
        r = self.build("units")
        out = invoke(r, "debug_start", {"symptom": "卡住了", "terms": "token_return"})
        self.assertIn("token_return", [item["signal"] for item in out["signals"]])
        self.write("bridge.v", "module different; endmodule\n")
        self.assertTrue(
            invoke(r, "debug_start", {"symptom": "卡住了"})["coverage"]["needs_refresh"]
        )

    def test_late_module_near_large_file_tail_and_explicit_filter(self):
        lines = 150000
        self.write(
            "tail.v",
            "// text\n" * lines
            + "module obscure(input xready,output zvalid);\nassign zvalid=xready;\nendmodule\n",
        )
        r = self.build("units")
        out = invoke(r, "debug_start", {"symptom": "卡住了", "module": "obscure"})
        self.assertEqual(out["signals"][0]["line"], lines + 1)
        self.assertLessEqual(out["coverage"]["bytes_read"], 192 * 1024)
        self.assertFalse(
            invoke(r, "debug_start", {"symptom": "卡住了", "module": "not_real"})["signals"]
        )

    def test_mixed_reset_and_x_and_limits(self):
        self.write(
            "x.v", "module bridge(input rst_n, output data);\nassign data = 'x;\nendmodule\n"
        )
        r = self.build()
        result = invoke(r, "debug_start", {"symptom": "复位后第一拍数据全是X", "limit": 1})
        self.assertIn("reset", result["categories"])
        self.assertIn("xprop", result["categories"])
        self.assertIn("X/Z", result["signals"][0]["reason"])
        for val in (" ", "a" * 4097):
            with self.assertRaises(ValueError):
                invoke(r, "debug_start", {"symptom": val})

    def test_initial_warning_does_not_bury_fatal_and_numbered_handshake(self):
        self.write(
            "diag.sv",
            "class watcher;\nfunction void check();\n"
            '`uvm_warning("A","early")\n`uvm_fatal("Z","late")\nendfunction endclass\n',
        )
        self.write(
            "wide.v", "module pipe(input vld0,output rdy07);\nassign rdy07=vld0;\nendmodule\n"
        )
        r = self.build()
        out = invoke(r, "debug_start", {"symptom": "UVM_WARNING [A]\nUVM_FATAL [Z]", "limit": 1})
        self.assertEqual(out["evidence"][0]["name"], "Z")
        r = self.build("units")
        out = invoke(r, "debug_start", {"symptom": "反压时卡住了"})
        self.assertEqual({s["signal"] for s in out["signals"]}, {"rdy07", "vld0"})
