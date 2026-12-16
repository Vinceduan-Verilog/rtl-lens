"""Exercise symptom-first debugging through the real managed stdio server."""

import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

from mcp_bench import Stdio, tier


TOOLS = Path(__file__).resolve().parents[1]
STALL = "下游反压后卡死，上游一直无法传输"


class DebugWorkflow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="lens_debug_")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "sample project"
        self.root.mkdir()

    def start(self):
        log = tempfile.TemporaryFile(dir=str(self.base))
        self.addCleanup(log.close)
        command = [
            sys.executable,
            "-I",
            "-B",
            str(TOOLS / "lens.py"),
            "serve",
            "--root",
            str(self.root),
            "--db",
            str(self.base / "debug.db"),
        ]
        self.c = Stdio(command, log)
        self.addCleanup(self.c.close)
        self.c.initialize()
        tools = {t["name"]: t for t in self.c.rpc("tools/list", {})["tools"]}
        self.assertIn("debug_start", tools)
        self.schema = tools["debug_start"]["inputSchema"]
        self.c.build("index_refresh", 30)

    def diagnose(self, symptom, **kwargs):
        result = self.c.rpc(
            "tools/call", {"name": "debug_start", "arguments": dict(symptom=symptom, **kwargs)}
        )
        self.assertFalse(result.get("isError"), result)
        text = result["content"][0]["text"]
        self.assertLessEqual(len(text.encode("utf-8")), 14500)
        out = json.loads(text)
        self.assertIsInstance(out["coverage"], dict)
        for field in ("signals", "evidence", "focus_candidates", "checks"):
            self.assertIsInstance(out[field], list)
        return out

    def test_backpressure_from_description_to_signal(self):
        shutil.copytree(TOOLS / "example", self.root, dirs_exist_ok=True)
        self.start()
        for unit in ("stream_top", "byte_stage"):
            self.assertEqual(tier(self.c, unit), "units")
        first = self.diagnose(STALL)
        self.assertTrue(first["checks"])
        targets = {v["file"]: v for v in first["focus_candidates"] if v["tier"] == "full"}
        ready = [
            s for s in first["signals"] if "ready" in s["signal"].lower() and s["file"] in targets
        ]
        self.assertTrue(ready, first)
        candidate = ready[0]
        self.assertTrue(candidate["reason"])
        self.assertEqual(tier(self.c, candidate["module"]), "units")
        source = self.c.call("snippet", file=candidate["file"], line=candidate["line"], context=0)
        self.assertIn(candidate["signal"], source["text"])

        # Use the recommendation verbatim. The user supplied no path or module.
        target = targets[candidate["file"]]
        job = self.c.build("index_focus", 30, file=target["file"], tier=target["tier"])
        self.assertEqual((job["indexed"], job["reused"]), (1, 0))
        self.assertEqual(tier(self.c, candidate["module"]), "full")
        second = self.diagnose(STALL)
        self.assertNotIn(target["file"], [v["file"] for v in second["focus_candidates"]])
        promoted = [
            v
            for v in second["signals"]
            if v["file"] == target["file"] and "ready" in v["signal"].lower()
        ]
        self.assertTrue(promoted, second)
        # An external input has local consumers, not an internal upstream driver.
        selected = next((s for s in promoted if s["signal"] == "in_ready"), promoted[0])
        trace = self.c.call(
            "signal",
            module=selected["module"],
            signal=selected["signal"],
            readers=selected["signal"] == "out_ready",
            depth=3,
        )
        hits = [
            s
            for s in trace["steps"]
            if s["file"] == selected["file"] and s["kind"] in ("driver", "bind")
        ]
        self.assertTrue(hits, trace)
        if selected["module"] == "byte_stage":
            self.assertTrue(
                any(
                    r["name"] == "in_ready"
                    and "full_q" in r["detail"]
                    and "out_ready" in r["detail"]
                    for r in hits
                ),
                hits,
            )
        else:
            self.assertTrue(
                any(
                    r["name"] in ("u_first", "u_second") and r["detail"] == selected["signal"]
                    for r in hits
                ),
                hits,
            )

    def test_uvm_log_finds_macro_without_signal_or_source_location(self):
        source = """package probe_pkg;
  import uvm_pkg::*;
  class probe_monitor extends uvm_monitor;
    function void build_phase(uvm_phase phase);
      if (bad_link)
        `uvm_error("LINK", "Link unavailable")
      if (!configured)
        `uvm_error("CFG", "Missing configuration object")
    endfunction
  endclass
endpackage
"""
        (self.root / "probe_pkg.sv").write_text(source, encoding="utf-8")
        self.start()
        self.assertEqual(set(self.schema["required"]), {"symptom"})
        self.assertNotIn("signal", self.schema["properties"])
        result = self.diagnose("UVM_ERROR @ 302ns: reporter [CFG] Missing configuration object")
        matches = [v for v in result["evidence"] if v["file"] == "probe_pkg.sv" and v["line"] == 8]
        self.assertTrue(matches, result)
        self.assertTrue(matches[0]["kind"])
        line = self.c.call("snippet", file=matches[0]["file"], line=matches[0]["line"], context=0)
        self.assertIn('`uvm_error("CFG"', line["text"])

    def test_no_match_and_argument_validation(self):
        (self.root / "tiny.v").write_bytes(
            b"module tiny(input a, output b);\nassign b = ~a;\nendmodule\n"
        )
        self.start()
        result = self.diagnose("观察到 QZX_WITNESS_85F1")
        self.assertFalse(result["signals"], result)
        self.assertFalse(result["evidence"], result)
        for args in (
            {},
            {"symptom": ""},
            {"symptom": STALL, "signal": "x"},
            {"symptom": STALL, "unexpected": "hidden"},
            {"symptom": STALL, "limit": True},
            {"symptom": STALL, "limit": 0},
        ):
            with self.subTest(args=args):
                rejected = self.c.rpc("tools/call", {"name": "debug_start", "arguments": args})
                self.assertTrue(rejected.get("isError"), rejected)
        self.assertEqual(self.c.call("index_status")["state"], "ready")
        self.assertEqual(tier(self.c, "tiny"), "units")

    def test_many_modules_bounded_response(self):
        with (self.root / "a_pipeline.v").open("w", encoding="ascii") as f:
            f.write("module pipeline(input wire out_ready, output wire in_ready);\n")
            f.write("assign in_ready = out_ready;\n")
            for i in range(200):
                f.write("wire channel_%04d_%s_ready = out_ready;\n" % (i, "lane_" * 19))
            f.write("endmodule\n")
        with (self.root / "z_unrelated.v").open("w", encoding="ascii") as f:
            for i in range(1000):
                f.write("module unrelated_%04d(input a, output b);\n" % i)
                f.write("assign b = ~a;\nendmodule\n")
        self.start()
        self.assertEqual(tier(self.c, "unrelated_0999"), "units")
        maximum = self.schema["properties"]["limit"]["maximum"]
        for limit in (2, maximum):
            with self.subTest(limit=limit):
                result = self.diagnose(STALL, limit=limit)
                self.assertTrue(result["signals"], result)
                self.assertLessEqual(len(result["signals"]), limit)
                self.assertEqual({s["module"] for s in result["signals"]}, {"pipeline"})
        self.assertEqual(tier(self.c, "pipeline"), "units")


if __name__ == "__main__":
    unittest.main()
