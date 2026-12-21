"""Guard cross-file resumes even if a refresh reuses file IDs and timestamps."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from mcp_bench import Stdio
import protocol

ROOT = Path(__file__).resolve().parents[1]


class ProjectResume(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.src = self.base / "src"
        self.src.mkdir()
        for name in ("b", "c", "d"):
            (self.src / (name + ".v")).write_text("module " + name + "(); endmodule\n")
        self.db = self.base / "index.db"
        self.client = Stdio(
            [
                sys.executable,
                "-I",
                "-B",
                str(ROOT / "lens.py"),
                "serve",
                "--root",
                str(self.base),
                "--db",
                str(self.db),
                "--source",
                "src",
            ],
            subprocess.DEVNULL,
        )
        self.addCleanup(self.client.close)
        self.client.initialize()
        self.client.build("index_refresh", 30)

    def page(self, **kwargs):
        return self.client.call("search_file", text="module", limit=1, **kwargs)

    def test_overview_hides_internal_resume_generation(self):
        self.assertNotIn("search_generation", self.client.call("overview"))
        self.assertTrue(self.page().get("search_id"))

    def error(self, **kwargs):
        out = self.client.rpc("tools/call", {"name": "search_file", "arguments": kwargs})
        self.assertTrue(out.get("isError"), out)
        return out["content"][0]["text"]

    def test_prepend_on_refresh_cannot_repeat_a_result_silently(self):
        first = self.page()
        self.assertEqual(first["items"][0]["file"], "src/b.v")
        cursor = dict(
            offset=first["next_offset"], line=first["next_line"], search_id=first["search_id"]
        )
        self.assertEqual(self.page(context=1, **cursor)["items"][0]["file"], "src/c.v")
        self.assertIn("Restart", self.error(text="module", contains="c", **cursor))
        self.assertIn("Restart", self.error(text="endmodule", **cursor))
        self.assertIn("Restart", self.error(text="module", whole_word=True, **cursor))
        self.assertIn("without file", self.error(text="module", file="src/b.v", **cursor))
        (self.src / "a.v").write_text("module a(); endmodule\n")
        self.client.build("index_refresh", 30)
        self.assertIn("Restart", self.error(text="module", **cursor))
        self.assertEqual(self.page()["items"][0]["file"], "src/a.v")
        self.assertIn("Cannot verify", self.page(offset=1)["coverage"])

    def test_focus_rotates_even_when_build_stamp_repeats(self):
        old = self.page()["search_id"]
        self.client.build("index_focus", 30, file="src/b.v", tier="full")
        self.assertIn("Restart", self.error(text="module", search_id=old))
        first = self.page()["search_id"]
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("INSERT OR REPLACE INTO meta SELECT * FROM meta WHERE k='focused_utc'")
        self.assertNotEqual(self.page()["search_id"], first)

    def test_legacy_database_cannot_validate_a_cursor(self):
        key = self.page()["search_id"]
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("DELETE FROM meta WHERE k='search_generation'")
        self.assertIn("legacy", self.page()["coverage"])
        self.assertIn("Restart", self.error(text="module", search_id=key))


class ProtocolErrors(unittest.TestCase):
    def test_capture_argument_retry(self):
        with self.assertRaises(protocol.ArgumentHint) as e:
            protocol.validate("trace_events", {"limit": 999}, observed=True)
        result = protocol._tool_error(e.exception, {"name": "trace_events"}, False)
        retry = json.loads(result["content"][1]["text"])["retry"]
        self.assertEqual(retry, {"name": "trace_events", "arguments": {"limit": 40}})
        protocol.validate("trace_events", retry["arguments"], observed=True)

    def test_timeout_does_not_mask_other_interruptions(self):
        reader = Mock()
        reader.query.side_effect = sqlite3.OperationalError("interrupted")
        with patch.object(protocol.time, "monotonic", side_effect=[10, 23, 10, 11]):
            with self.assertRaisesRegex(ValueError, "12 second"):
                protocol.read_query(reader, "find", {})
            with self.assertRaises(sqlite3.OperationalError):
                protocol.read_query(reader, "find", {})
        self.assertEqual(reader.db.rollback.call_count, 2)
