"""Offline end-to-end tests using only Python and the synthetic example."""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from navigate import Reader
from protocol import invoke


TOOLS = Path(__file__).resolve().parents[1]


class Integration(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "example"
        shutil.copytree(TOOLS / "example", self.root)
        self.db = self.root.parent / "test.db"
        self.cmd = [sys.executable, "-B", str(TOOLS / "lens.py")]
        self.build = self.cmd + [
            "index",
            "--db",
            str(self.db),
            "--root",
            str(self.root),
            "-f",
            "design.f",
            "--scripts",
            "scripts",
        ]
        self.index()
        self.reader = Reader(self.db)
        self.addCleanup(self.reader.db.close)

    def index(self, *args):
        return subprocess.check_output(self.build + list(args), text=True)

    def test_multilevel(self):
        trace = self.reader.signal("stream_top", "in_ready", depth=7)
        hops = trace["steps"]
        self.assertEqual(
            [s["name"] for s in hops if s["kind"] == "bind"],
            ["u_first", "u_first", "u_second", "u_second"],
        )
        self.assertEqual(hops[-1]["detail"], "out_ready")
        loads = self.reader.signal("byte_stage", "in_valid", readers=True)["steps"]
        self.assertEqual({s["name"] for s in loads if s["hop"] == 1}, {"data_q", "full_q"})
        self.assertTrue(self.reader.hierarchy("byte_stage", parents=True)["edges"])
        self.assertEqual(
            self.reader.find(name="stream_*", kind="module")["items"][0]["name"], "stream_top"
        )
        self.assertEqual(self.reader.find(kind="port", limit=2)["next_offset"], 2)

    def test_mixed(self):
        sites = self.reader.origin("byte_stage")
        self.assertEqual(sites["filelists"][0]["parent"], "design.f")
        self.assertEqual([h["target"] for h in sites["script_sites"]], ["write", "read"])
        self.assertEqual(
            self.reader.find(category="uvm", scope="stream_env", kind="connect")["items"][0][
                "target"
            ],
            "sb.observed",
        )
        self.assertEqual(len(self.reader.find(category="uvm", name="channel_id")["items"]), 2)

    def test_incremental_and_bounds(self):
        self.assertIn("indexed=0", self.index("--verify"))
        sample = self.root / "rtl" / "byte_stage.sv"
        sample.write_bytes(
            sample.read_bytes() + b"\nmodule other;\nalways_comb if (a) q=b; else q=c;\nendmodule\n"
        )
        with self.assertRaises(ValueError):
            self.reader.snippet("rtl/byte_stage.sv", 12)
        self.assertIn("indexed=1", self.index())
        steps = self.reader.signal("other", "q")["steps"]
        self.assertEqual(steps[0]["conditions"], ["a"])
        self.assertNotEqual(steps[1]["conditions"], ["a"])
        sample.unlink()
        self.index()
        self.assertFalse(self.reader.find(name="byte_stage", kind="module")["items"])
        with self.assertRaises(ValueError):
            self.reader.snippet("../test.db", 1)
        with self.assertRaises(ValueError):
            invoke(self.reader, "find", {"limit": 100000})
        with self.assertRaises(sqlite3.OperationalError):
            self.reader.db.execute("DROP TABLE fact")

    def test_never_runs_scripts_or_flist(self):
        marker = self.root / "NOT_EXPECTED"
        with (self.root / "design.f").open("a") as f:
            f.write("\n$(touch NOT_EXPECTED)\n-f design.f\n../not-a-source.sv\n")
        self.index()
        self.assertFalse(marker.exists())
        self.assertGreaterEqual(self.reader.overview()["issues"], 2)

    def test_filelist_environment_paths_are_validated_before_logging(self):
        marker = "synthetic_hidden_value"
        (self.root / "inc").mkdir()
        (self.root / "inc" / "test.svh").write_text("module from_inc; endmodule\n")
        (self.root / "rtl" / "good.sv").write_text(
            '\x60include "test.svh"\nmodule good; endmodule\n'
        )
        (self.root / "extra.f").write_text("-v $VALID/rtl/good.sv\n")
        (self.root / (marker + ".txt")).touch()
        (self.root / marker).mkdir()
        (self.root.parent / (marker + ".v")).touch()
        (self.root / "design.f").write_text(
            "+incdir+$VALID/inc\n-f $VALID/extra.f\n"
            "$HIDDEN/missing.sv\n-v ../$HIDDEN.v\n-F $HIDDEN\n"
            "-I $HIDDEN.txt\n-I$HIDDEN/missing\n+incdir+$HIDDEN.txt\n"
            "-y $HIDDEN\n$HIDDEN.txt\n"
        )
        result = subprocess.run(
            self.build,
            capture_output=True,
            text=True,
            check=True,
            env=dict(os.environ, VALID=str(self.root), HIDDEN=marker),
        )
        for module in ("good", "from_inc"):
            self.assertTrue(self.reader.find(kind="module", name=module)["items"])
        issues = [tuple(r) for r in self.reader.db.execute("SELECT path,reason FROM issue")]
        self.assertEqual([r[0] for r in issues], ["design.f:%d" % i for i in range(3, 11)])
        entries = [tuple(r) for r in self.reader.db.execute("SELECT * FROM listing")]
        self.assertNotIn(marker, result.stderr + str(issues) + str(entries))

    def test_changed_ports_remove_old_wiring(self):
        src = self.root / "rtl/stream_top.sv"
        src.write_bytes(src.read_bytes().replace(b"mid_ready", b"different_ready"))
        self.index()
        self.assertFalse(self.reader.signal("stream_top", "mid_ready")["steps"])
        self.assertEqual(
            self.reader.signal("stream_top", "different_ready", depth=1)["steps"][0]["name"],
            "u_second",
        )
        self.assertFalse(
            self.reader.db.execute("SELECT 1 FROM wiring WHERE net='mid_ready'").fetchall()
        )

    def test_same_line_instances_clock_boundary(self):
        src = self.root / "rtl/mini.sv"
        src.write_text(
            "module cell_a(input a,output y); assign y=a; endmodule\n"
            "module cell_b(input a,output y); assign y=!a; endmodule\n"
            "module p; if(K) begin:srcA cell_a u(.a(aa),.y(ya)); end "
            "else begin:srcB cell_b u(.a(bb),.y(yb)); end endmodule\n"
            "module reg1(input clk,a,output reg y); wire d=a; always @(posedge clk) y<=d; endmodule\n"
        )
        with (self.root / "design.f").open("a") as f:
            f.write("\nrtl/mini.sv\n")
        self.index()
        x = self.reader.signal("p", "yb", depth=4)["steps"]
        self.assertEqual([v["detail"] for v in x], ["yb", "! a", "bb"])
        self.assertEqual(x[0]["instance_context"], "srcB")
        seq = self.reader.signal("reg1", "y")["steps"]
        self.assertEqual(len(seq), 1)
        self.assertEqual(seq[0]["clock_events"], ["posedge clk"])

    def test_include_ambiguity_and_rollback(self):
        inc = self.root / "rtl" / "test.svh"
        inc.write_text("module stream_top; endmodule\n")
        with (self.root / "rtl/byte_stage.sv").open("a") as f:
            f.write('\n`include "test.svh"\n')
        self.index()
        result = invoke(self.reader, "signal", {"module": "stream_top", "signal": "in_ready"})
        self.assertIn("Multiple definitions of stream_top", result["notes"])
        prior = invoke(self.reader, "overview", {})["sources"]
        failure = subprocess.run(self.build[:-4] + ["-f", "bogus.f"], capture_output=True)
        self.assertNotEqual(failure.returncode, 0)
        self.assertEqual(invoke(self.reader, "overview", {})["sources"], prior)

    def test_multiline_script_chain(self):
        script = self.root / "scripts" / "wrapper.rb"
        script.write_text('system("perl", "read_design.pl")\nFile.write(\n "alt.sv",\n "body")\n')
        self.index()
        self.assertTrue(self.reader.find(category="scripts", name="alt.sv")["items"])
        hits = self.reader.find(category="scripts", kind="script_call")["items"]
        self.assertTrue(any("read_design.pl" in str(h) for h in hits))

    def test_oversize_report_then_recover(self):
        huge = self.root / "rtl/large.sv"
        huge.write_bytes(b"//" * 530000 + b"\nmodule jumbo; endmodule\n")
        with (self.root / "design.f").open("a") as f:
            f.write("\nrtl/large.sv\n")
        self.index("--max-mib", "1")
        summary = invoke(self.reader, "overview", {})
        self.assertIn("over file budget", summary["examples"][0]["reason"])
        self.assertFalse(self.reader.find(name="jumbo")["items"])
        self.index("--max-mib", "2")
        self.assertEqual(self.reader.find(name="jumbo")["items"][0]["line"], 2)

    def test_hash_check_when_timestamp_preserved(self):
        p = self.root / "rtl/byte_stage.sv"
        prev = p.stat()
        p.write_bytes(p.read_bytes().replace(b"byte_stage", b"next_stage"))
        os.utime(p, ns=(prev.st_atime_ns, prev.st_mtime_ns))
        self.index("--verify")
        self.assertTrue(self.reader.find(kind="module", name="next_stage")["items"])
        self.assertFalse(self.reader.find(kind="module", name="byte_stage")["items"])

    def test_large_reply_is_a_page(self):
        with (self.root / "scripts/many.rb").open("w") as f:
            for i in range(80):
                f.write('File.write("chunk%d.sv", "%s")\n' % (i, "x" * 420))
        self.index()
        data = invoke(
            self.reader, "scripts", {"kind": "script_file", "file": "many.rb", "limit": 40}
        )
        self.assertTrue(data["truncated"])
        self.assertEqual(data["next_offset"], len(data["items"]))
        self.assertLess(len(json.dumps(data, separators=(",", ":"))), 14501)
        second = invoke(
            self.reader,
            "scripts",
            {"kind": "script_file", "file": "many.rb", "limit": 40, "offset": data["next_offset"]},
        )
        self.assertNotEqual(data["items"][0], second["items"][0])

    def test_full_scope_and_stale_database(self):
        with (self.root / "scripts/build.pl").open("w") as f:
            f.write("use strict;\nsub top { return 1; }\n")
        self.index()
        before = self.reader.overview()["sources"]
        altroot = self.root / "scripts"
        rejected = subprocess.run(
            self.cmd + ["index", "--db", str(self.db), "--root", str(altroot)], capture_output=True
        )
        self.assertNotEqual(rejected.returncode, 0)
        self.assertEqual(self.reader.overview()["sources"], before)
        self.assertEqual(self.reader.db.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_stdio(self):
        methods = [
            ("initialize", {"protocolVersion": "2025-06-18"}),
            ("notifications/initialized", {}),
            ("tools/list", {}),
            ("tools/call", {"name": "origin", "arguments": {"module": "byte_stage"}}),
            ("tools/call", {"name": "snippet", "arguments": {"file": "../test.db", "line": 1}}),
        ]
        stream = []
        for i, (method, params) in enumerate(methods):
            req = dict(jsonrpc="2.0", method=method, params=params)
            if i != 1:
                req["id"] = i
            stream.append(json.dumps(req))
        result = subprocess.check_output(
            self.cmd + ["serve", "--db", str(self.db)],
            input=("\n".join(stream) + "\n").encode(),
            timeout=15,
        )
        replies = [json.loads(s)["result"] for s in result.splitlines()]
        self.assertEqual(replies[0]["protocolVersion"], "2025-06-18")
        self.assertEqual(len(replies[1]["tools"]), 11)
        self.assertIn("fault_trace", {tool["name"] for tool in replies[1]["tools"]})
        self.assertIn("cycle_trace", {tool["name"] for tool in replies[1]["tools"]})
        self.assertIn("debug_start", {t["name"] for t in replies[1]["tools"]})
        self.assertIn("emit_stage.rb", replies[2]["content"][0]["text"])
        self.assertTrue(replies[3]["isError"])
