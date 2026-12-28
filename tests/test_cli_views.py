"""Exercise doctor and shell queries from outside the tool directory."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import cli_views
from protocol import MAX_BYTES


HOME = Path(__file__).resolve().parents[1]
LENS = [sys.executable, "-I", "-B", str(HOME / "lens.py")]


class CLIViews(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.base = Path(tmp.name).resolve()
        cls.db = cls.base / "example test.db"
        cls.root = HOME / "example"
        subprocess.check_output(
            LENS + ["index", "--db", str(cls.db), "--root", str(cls.root), "-f", "design.f"],
            cwd=cls.base,
        )

    def run_cli(self, *argv, ok=True):
        run = subprocess.run(
            LENS + list(argv), cwd=self.base, input=b"", capture_output=True, timeout=30
        )
        if not ok:
            self.assertNotEqual(run.returncode, 0, argv)
            self.assertNotIn(b"Traceback", run.stderr)
            return run
        self.assertEqual(run.returncode, 0, run.stderr)
        return run.stdout

    def test_doctor_managed_config_does_not_touch_missing_directory(self):
        directory = self.base / "new cache"
        path = directory / "中文.sqlite"
        report = json.loads(
            self.run_cli("doctor", "--db", str(path), "--root", str(self.root), "--json")
        )
        self.assertFalse(directory.exists())
        self.assertEqual(report["directory_checked"], str(self.base))
        self.assertTrue(report["directory_writable"])
        self.assertTrue(report["writer_lock"]["available"])
        backend = "msvcrt.locking" if os.name == "nt" else "fcntl.flock"
        self.assertEqual(report["writer_lock"]["api"], backend)
        self.assertTrue(report["python"])
        self.assertTrue(report["sqlite"])
        configs = report["configs"]
        self.assertEqual(set(configs), {"claude", "cursor", "gemini", "codex"})
        for client in ("claude", "cursor", "gemini"):
            config = configs[client]["mcpServers"]["rtl-lens"]
            self.assertEqual(
                [config["command"], *config["args"]],
                LENS + ["serve", "--db", str(path), "--root", str(self.root)],
            )
        self.assertIn("[mcp_servers.rtl-lens]", configs["codex"])
        if sys.version_info >= (3, 11):
            import tomllib

            self.assertEqual(tomllib.loads(configs["codex"])["mcp_servers"]["rtl-lens"], config)

    def test_doctor_single_client_starts_readonly_server(self):
        report = json.loads(
            self.run_cli("doctor", "--db", str(self.db), "--json", "--client", "claude")
        )
        self.assertEqual(list(report["configs"]), ["claude"])
        server = report["configs"]["claude"]["mcpServers"]["rtl-lens"]
        self.assertNotIn("--root", server["args"])
        response = subprocess.check_output(
            [server["command"], *server["args"]],
            input=b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n',
            cwd=self.base,
            timeout=30,
        )
        tools = [t["name"] for t in json.loads(response)["result"]["tools"]]
        self.assertIn("overview", tools)
        self.assertNotIn("index_refresh", tools)
        lean = json.loads(self.run_cli(
            "doctor", "--db", str(self.db), "--profile", "lean", "--json", "--client", "claude"
        ))["configs"]["claude"]["mcpServers"]["rtl-lens"]
        reply = subprocess.check_output(
            [lean["command"], *lean["args"]],
            input=b'{"jsonrpc":"2.0","id":2,"method":"tools/list"}\n',
            cwd=self.base,
            timeout=30,
        )
        names = {t["name"] for t in json.loads(reply)["result"]["tools"]}
        self.assertEqual(names, set(tools) - {"origin", "scripts", "fault_trace"})
        self.assertEqual(len(names), 8)
        self.assertIn(b"[mcp_servers.rtl-lens]\n", self.run_cli("doctor", "--client", "codex"))

    def test_specialist_cli_inputs_accept_both_spellings(self):
        logs = HOME / "dev" / "ownership"
        cmd = ("query", "--db", str(self.db), "--capture", str(logs / "path.txt"),
               "transaction_chain")
        checks = json.loads((logs / "path.json").read_text(encoding="utf8"))
        for args in (checks, {"answer_review": {"lines": [1]}}, {"monitor": {}}):
            key, value = next(iter(args.items()))
            with self.subTest(key=key):
                short = json.loads(self.run_cli(*cmd, key + "=" + json.dumps(value)))
                explicit = json.loads(self.run_cli(*cmd, json.dumps(args)))
                self.assertEqual(short, explicit)
                self.assertNotIn("error", short)

    def test_doctor_invalid_root_and_db(self):
        report = self.run_cli(
            "doctor", "--db", str(self.root), "--root", str(self.db), "--json", ok=False
        )
        self.assertFalse(json.loads(report.stdout)["ok"])

    def test_doctor_runs_without_sqlite(self):
        result = subprocess.run(
            LENS[:-1]
            + [
                "-c",
                "import runpy, sys\n"
                "sys.modules['sqlite3'] = None\n"
                "sys.argv.pop(0)\n"
                "runpy.run_path(sys.argv[0], run_name='__main__')",
                LENS[-1],
                "doctor",
                "--json",
            ],
            cwd=self.base,
            capture_output=True,
            timeout=30,
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        report = json.loads(result.stdout)
        self.assertFalse(report["ok"])
        self.assertIsNone(report["sqlite"])
        self.assertIn("Missing sqlite3 module", report["errors"])

    def test_cli_arg_and_json_parity(self):
        before = self.db.stat().st_mtime_ns
        compact = self.run_cli(
            "query",
            "hierarchy",
            "module=stream_top",
            "depth=1",
            "grouped=true",
            "--db",
            str(self.db),
            "--json",
        )
        old = self.run_cli(
            "query",
            "--db",
            str(self.db),
            "hierarchy",
            '{"module":"stream_top","depth":1,"grouped":true}',
        )
        self.assertEqual(self.db.stat().st_mtime_ns, before)
        self.assertEqual(len(compact.splitlines()), 1)
        self.assertLessEqual(len(compact.rstrip()), MAX_BYTES)
        self.assertEqual(json.loads(compact)["edges"], json.loads(old)["edges"])
        self.assertTrue(json.loads(compact)["edges"])
        self.assertEqual(
            json.loads(self.run_cli("query", "overview", "--db", str(self.db)))["state"], "ready"
        )

    def test_literals_preserve_spaces_equals_and_numbers(self):
        options = cli_views._options(
            ["text=a = b", "file=0007", "contains=true"],
            {key: {"type": "string"} for key in ("text", "file", "contains")},
        )
        self.assertEqual(options, {"text": "a = b", "file": "0007", "contains": "true"})

    def test_bounded_reader_search(self):
        cmd = ["query", "--db", str(self.db), "--json"]
        result = json.loads(self.run_cli(*cmd, "search_file", "text=mid_ready", "limit=100"))
        self.assertEqual(result["page_limit"], 40)
        self.assertTrue(result["items"])
        any_match = json.loads(
            self.run_cli(*cmd, "search_file", '{"text":["missing_foo","mid_ready"]}')
        )
        self.assertTrue(any_match["items"])
        files = json.loads(self.run_cli(*cmd, "project_files", "contains=stream_top"))
        self.assertEqual(files["items"][0]["file"], "rtl/stream_top.sv")

    def test_markdown_redirect(self):
        args = ["query", "--db", str(self.db), "overview", "top=stream_top", "format=markdown"]
        text = self.run_cli(*args).decode("utf-8")
        self.assertIn("byte_stage", text)
        self.assertEqual(text, json.loads(self.run_cli(*args, "--json"))["markdown"])

    def test_invalid_queries_and_automatic_refresh(self):
        for params in [
            ["hierarchy", "depth=1"],
            ["find", "name=foo", "name=bar"],
            ["find", "limit=41"],
            ["find", "limit=true"],
            ["find", "name"],
            ["find", '{"name":"foo"}', "kind=module"],
            ["hierarchy", "module=m", "grouped=yes"],
            ["index_refresh"],
            ["index_status"],
            ["not_a_tool"],
        ]:
            with self.subTest(params=params):
                self.run_cli("query", "--db", str(self.db), *params, ok=False)
        error = self.run_cli("serve", "--db", str(self.db), "--auto-refresh", ok=False)
        self.assertIn(b"--auto-refresh requires --root", error.stderr)
