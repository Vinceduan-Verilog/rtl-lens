"""Exercise a previewed server command in isolation. No Claude binary is used."""

import contextlib
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

from mcp_bench import Stdio, tier


TOOLS = Path(__file__).resolve().parents[1]


class ManagedStdio(unittest.TestCase):
    def test_agent_page_hints(self):
        source = self.root / "rtl" / "byte_stage.sv"
        with source.open("a", encoding="utf-8") as f:
            f.write("\n" + "// sample_word\n" * 49)
        with self.session() as client:
            client.build("index_refresh", 30)
            mods = client.call("find", kind="module", name="*")
            self.assertEqual(mods, client.call("find", kind="module"))
            self.assertTrue(mods["items"])
            self.assertEqual(client.call("find", name="*"), client.call("find"))
            for n in (60, 512):
                page = client.call("search_file", text="sample_word", limit=n)
                self.assertEqual(page.pop("page_limit"), 40)
                self.assertEqual(page, client.call("search_file", text="sample_word", limit=40))
                self.assertEqual(len(page["items"]), 40)
                last = client.call(
                    "search_file",
                    text="sample_word",
                    limit=n,
                    offset=page["next_offset"],
                    line=page["next_line"],
                )
                self.assertEqual(len(last["items"]), 9)
                self.assertEqual(last["items"][0]["line"], page["items"][-1]["line"] + 1)
                self.assertEqual(last["stop"], "eof")
            for n in (-1, 0, 513, True):
                resp = client.rpc(
                    "tools/call", {"name": "search_file", "arguments": {"text": "wire", "limit": n}}
                )
                self.assertTrue(resp.get("isError"))

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "sample project"
        self.db = self.base / "private cache" / "demo.db"
        shutil.copytree(TOOLS / "example", self.root)
        # Only the preview helper runs in the project. Make Claude unavailable
        # even if a future change accidentally makes --dry-run invoke the CLI.
        output = subprocess.check_output(
            [
                sys.executable,
                "-I",
                "-B",
                str(TOOLS / "register_claude.py"),
                "--dry-run",
                "--db",
                str(self.db),
                "-f",
                "design.f",
                "--scripts",
                "scripts",
            ],
            cwd=str(self.root),
            env=dict(os.environ, PATH=""),
            text=True,
            timeout=15,
        )
        argv = shlex.split(output.splitlines()[-1])
        self.assertEqual(
            argv[:9],
            ["claude", "mcp", "add", "--scope", "local", "--transport", "stdio", "rtl-lens", "--"],
        )
        self.command = argv[9:]
        self.assertEqual(
            self.command[:5],
            [os.path.abspath(sys.executable), "-I", "-B", str(TOOLS / "lens.py"), "serve"],
        )
        self.assertEqual(self.command[self.command.index("--root") + 1], str(self.root))
        self.assertEqual(self.command[self.command.index("--db") + 1], str(self.db))
        self.assertFalse(self.db.exists())

    @contextlib.contextmanager
    def session(self):
        with tempfile.TemporaryFile(dir=str(self.base)) as log:
            client = Stdio(self.command, log)
            try:
                try:
                    client.initialize()
                    yield client
                finally:
                    client.close()
            except (RuntimeError, TimeoutError, OSError) as error:
                log.seek(max(0, log.seek(0, 2) - 1800))
                tail = log.read(1800).decode("utf-8", "replace")
                raise AssertionError("{}\nServer stderr:\n{}".format(error, tail)) from error

    def check_trace(self, client, middle):
        steps = client.call("signal", module="stream_top", signal="in_ready", depth=7)["steps"]
        self.assertEqual(
            [(s["name"], s["detail"]) for s in steps if s["kind"] == "bind"],
            [
                ("u_first", "in_ready"),
                ("u_first", middle),
                ("u_second", middle),
                ("u_second", "out_ready"),
            ],
        )

    def test_fresh_index_focus_reconnect_and_refresh(self):
        with self.session() as c:
            self.assertEqual(c.call("index_status")["state"], "empty")
            c.build("index_refresh", 30)
            self.assertEqual(sum(r["files"] for r in c.call("overview")["sources"]), 5)
            for module in ("stream_top", "byte_stage"):
                self.assertEqual(tier(c, module), "units")
            connects = c.call("uvm", scope="stream_env", kind="connect")["items"]
            self.assertEqual(
                [(s["name"], s["target"]) for s in connects], [("mon.ap", "sb.observed")]
            )
            origin = c.call("origin", module="byte_stage")
            self.assertIn("design.f", {f["parent"] for f in origin["filelists"]})
            self.assertEqual(
                {(s["file"], s["target"]) for s in origin["script_sites"]},
                {("scripts/emit_stage.rb", "write"), ("scripts/read_design.pl", "read")},
            )

            initial = c.call("hierarchy", module="stream_top", depth=1)
            self.assertIn(
                ("stream_top", "map"),
                [(v["module"], v["tier"]) for v in initial["focus_candidates"]],
            )
            c.build("index_focus", 30, module="stream_top", tier="map")
            self.assertEqual(tier(c, "stream_top"), "map")
            self.assertEqual(tier(c, "byte_stage"), "units")
            edges = c.call("hierarchy", module="stream_top", depth=1)["edges"]
            self.assertEqual(
                {(e["name"], e["target"]) for e in edges},
                {("u_first", "byte_stage"), ("u_second", "byte_stage")},
            )
            for module in ("stream_top", "byte_stage"):
                partial = c.call("signal", module="stream_top", signal="in_ready", depth=7)
                self.assertIn(
                    (module, "full"),
                    [(v["module"], v["tier"]) for v in partial["focus_candidates"]],
                )
                c.build("index_focus", 30, module=module, tier="full")
            self.check_trace(c, "mid_ready")

        # A fresh server must reopen the same index, without a new focus request.
        with self.session() as c:
            self.assertEqual(c.call("index_status")["state"], "ready")
            for module in ("stream_top", "byte_stage"):
                self.assertEqual(tier(c, module), "full")
            self.check_trace(c, "mid_ready")
            source = self.root / "rtl" / "stream_top.sv"
            source.write_bytes(source.read_bytes().replace(b"mid_ready", b"refreshed_ready"))
            stale = c.call("index_status", check=True)["freshness"]
            self.assertEqual(stale["changed_count"], 1)
            self.assertEqual(stale["examples"], ["rtl/stream_top.sv"])
            c.build("index_refresh", 30)
            after = c.call("index_status", check=True)
            self.assertEqual(after["freshness"]["changed_count"], 0)
            job = after["last_job_here"]
            self.assertEqual((job["indexed"], job["reused"]), (1, 4))
            self.assertFalse(c.call("signal", module="stream_top", signal="mid_ready")["steps"])
            self.check_trace(c, "refreshed_ready")

    def test_reject_unregistered_inputs(self):
        external = self.base / "outside.sv"
        external.write_text("module outside; endmodule\n", encoding="ascii")
        with self.session() as c:
            c.build("index_refresh", 30)
            for tool, args in (
                ("index_refresh", {"root": str(self.base)}),
                ("index_focus", {"module": "stream_top", "tier": "full", "db": str(self.db)}),
                ("index_focus", {"file": "../outside.sv", "tier": "full"}),
                ("snippet", {"file": "../outside.sv", "line": 1}),
            ):
                with self.subTest(tool=tool, args=args):
                    result = c.rpc("tools/call", {"name": tool, "arguments": args})
                    self.assertTrue(result.get("isError"), result)
            self.assertEqual(c.call("index_status")["state"], "ready")
            self.assertEqual(tier(c, "stream_top"), "units")
            self.assertFalse(c.call("find", kind="module", name="outside")["items"])


if __name__ == "__main__":
    unittest.main()
