"""Exercise actionable argument errors through the managed stdio interface."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

import protocol
from mcp_bench import Stdio

ROOT = Path(__file__).resolve().parents[1]
SOURCE = "rtl/byte_stage.sv"


class ToolArguments(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        command = [
            sys.executable,
            "-I",
            "-B",
            str(ROOT / "lens.py"),
            "serve",
            "--root",
            str(ROOT / "example"),
            "--db",
            str(Path(directory.name) / "index.db"),
            "-f",
            "design.f",
            "--scripts",
            "scripts",
        ]
        cls.client = Stdio(command, subprocess.DEVNULL)
        cls.addClassCleanup(cls.client.close)
        cls.client.initialize()
        cls.client.build("index_refresh", 30)

    def error(self, name, args):
        result = self.client.rpc("tools/call", {"name": name, "arguments": args})
        self.assertTrue(result["isError"])
        self.assertNotIn("structuredContent", result)
        self.assertLessEqual(len(protocol.encode(result).encode("utf8")), protocol.MAX_BYTES)
        return result["content"]

    def retry(self, name, args, expected, message):
        explanation, proposal = self.error(name, args)
        self.assertIn(message, explanation["text"])
        params = json.loads(proposal["text"])["retry"]
        self.assertEqual(params, {"name": name, "arguments": expected})
        result = self.client.rpc("tools/call", params)
        self.assertFalse(result.get("isError"), result)
        return result["structuredContent"]

    def test_advertised_bounds(self):
        tools = self.client.rpc("tools/list", {})["tools"]
        schemas = {tool["name"]: tool["inputSchema"] for tool in tools}
        snippet = schemas["snippet"]
        self.assertEqual(snippet["properties"]["context"]["maximum"], 512)
        self.assertEqual(snippet["if"]["required"], ["also"])
        self.assertEqual(snippet["then"]["properties"]["context"]["maximum"], 24)
        search = schemas["search_file"]["properties"]
        self.assertEqual(search["context"]["maximum"], 6)
        self.assertIn("40", search["limit"]["description"])
        self.assertIn("indexed relative", search["file"]["description"])
        self.assertIn("substring", schemas["find"]["properties"]["file"]["description"])
        self.assertEqual(schemas["overview"]["properties"]["limit"]["maximum"], 40)

    def test_context_and_limit_retries(self):
        for also in ([3], [5, 12]):
            args = {"file": SOURCE, "line": 2, "also": also, "context": 30}
            out = self.retry("snippet", args, dict(args, context=24), "context in 0..24")
            self.assertIn("module byte_stage", out["text"])
        self.assertTrue(self.client.call("snippet", file=SOURCE, line=2, context=512)["text"])
        args = {"file": SOURCE, "text": ["module"], "context": 10, "whole_word": True}
        out = self.retry("search_file", args, dict(args, context=6), "integer 0..6")
        self.assertEqual(out["items"][0]["line"], 2)
        args = {"file": SOURCE, "limit": 60}
        self.retry("overview", args, dict(args, limit=40), "integer 1..40")

    def test_script_directory_needs_an_exact_file(self):
        files = self.client.call("project_files", contains="scripts/")
        self.assertTrue(files["items"])
        info = self.error("search_file", {"file": "scripts", "text": "read"})
        self.assertEqual(len(info), 1)
        self.assertIn("project_files", info[0]["text"])

    def test_directory_and_conflicting_filters(self):
        for folder, text in (("rtl", "byte_stage"), ("tb/", "package")):
            args = {"text": [text, "unused"], "context": 2, "limit": 10}
            prefix = folder.rstrip("/") + "/"
            out = self.retry(
                "search_file", dict(args, file=folder), dict(args, contains=prefix), "omit file"
            )
            self.assertTrue(out["items"])
            self.assertTrue(all(prefix in item["file"] for item in out["items"]))
        args = {"file": SOURCE, "context": 4, "text": ["assign", "full_q"], "limit": 30}
        for conflict in ({"contains": "stage"}, {"offset": 2}):
            out = self.retry("search_file", {**args, **conflict}, args, "contains or offset")
            self.assertEqual(out["file"], SOURCE)
            self.assertTrue(out["items"])

    def test_no_directory_guess_for_missing_or_unsafe_files(self):
        for path in ("rt", "missing.sv", "/rtl", "../rtl", "C:/rtl", "..\\rtl"):
            with self.subTest(path=path):
                self.assertEqual(len(self.error("search_file", {"file": path, "text": "x"})), 1)

    def test_no_invalid_or_oversized_proposals(self):
        for args in (
            {"context": True},
            {"limit": "60"},
            {"context": 10, "line": 0},
            {"context": 10, "text": "two\nlines"},
            {"context": 10, "text": ["🟦" * 512] * 8},
            {"context": 10, "unknown": 1},
        ):
            with self.subTest(keys=list(args)):
                blocks = self.error("search_file", {"text": "x", **args})
                self.assertEqual(len(blocks), 1)

    def test_rejected_arguments_never_reach_the_reader(self):
        reader = Mock()
        for version in protocol.VERSIONS:
            args = {"file": SOURCE, "line": 1, "also": [2], "context": 25}
            params = {"name": "snippet", "arguments": args}
            req = {"method": "tools/call", "params": params}
            result = protocol.handle(req, reader, version)
            self.assertTrue(result["isError"])
            self.assertEqual(len(result["content"]), 2)
            self.assertEqual(args["context"], 25)
            reader.call.assert_not_called()
