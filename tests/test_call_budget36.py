"""Budget accounting at the stdio boundary, independent of debug checkpoints."""

import contextlib
import io
import json
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import protocol
import register_claude
from call_budget import CallBudget
from mcp_bench import Stdio

HOME = Path(__file__).resolve().parents[1]


def frame(i, method="tools/call", **params):
    return dict(jsonrpc="2.0", method=method, id=i, params=params)


class Accounting(unittest.TestCase):
    def setUp(self):
        self.reader = SimpleNamespace(call_budget=CallBudget())
        mock = patch("protocol.invoke", return_value={"items": ["evidence"], "next_offset": 6})
        self.invoke = mock.start()
        self.addCleanup(mock.stop)

    def call(self, name="find", **kwargs):
        req = frame(1, name=name, arguments=kwargs)
        result = protocol._reply(req, self.reader)["result"]
        content = result["content"]
        self.assertLessEqual(sum(len(b["text"].encode()) for b in content), protocol.MAX_BYTES)
        evidence = json.loads(content[0]["text"])
        self.assertEqual(result["structuredContent"], evidence)
        self.assertNotIn("call_budget", evidence)
        self.assertLessEqual(len(content), 2)
        if len(content) == 2:
            self.assertEqual(content[1]["type"], "text")
            evidence.update(json.loads(content[1]["text"]))
        return evidence

    def test_soft_budget_only_warns_at_milestones_and_never_rewrites_evidence(self):
        notices = {}
        for i in range(1, 102):
            out = self.call(offset=i)
            hint = out.pop("call_budget", None)
            if hint:
                notices[i] = hint["remaining"]
            self.assertEqual(out, {"items": ["evidence"], "next_offset": 6})
        self.assertEqual(notices, {14: 6, 18: 2, 20: 0})
        self.assertEqual(self.invoke.call_count, 101)
        self.assertEqual(self.reader.call_budget.used, 101)
        self.assertNotIn("call_budget", self.invoke.return_value)

    def test_canonical_duplicate_uses_no_raw_arguments_and_still_executes(self):
        self.call(scope="some_project_text", kind="module")
        second = self.call(kind="module", scope="some_project_text")
        self.assertEqual(second["call_budget"]["repeats"], 1)
        self.assertEqual(second["call_budget"]["used"], 2)
        for _ in range(4):
            self.assertNotIn("call_budget", self.call(kind="module", scope="some_project_text"))
        self.assertEqual(self.invoke.call_count, 6)
        state = vars(self.reader.call_budget)
        self.assertNotIn("some_project_text", repr(state))
        self.assertNotIn("evidence", repr(state))

    def test_repeated_paging_notices_are_bounded_and_index_changes_invalidate_history(self):
        self.reader.call_budget = CallBudget(10000)
        for _ in range(2):
            self.call(offset=0)
            out = self.call(offset=1)
        self.assertEqual(out["call_budget"]["repeats"], 2)
        for _ in range(200):
            self.assertNotIn("call_budget", self.call(offset=2))
        self.assertLessEqual(len(self.reader.call_budget._recent), 32)
        self.reader.call_budget = CallBudget()
        self.reader.call = self.invoke  # Enable managed tools in the registry.
        for name in ("find", "index_refresh", "index_status", "index_status", "find"):
            self.assertNotIn("call_budget", self.call(name))
        self.assertEqual(self.reader.call_budget.repeats, 0)

    def test_counts_errors_no_charge_for_non_tool_methods_or_notifications(self):
        budget = self.reader.call_budget = CallBudget(4, hard=True)
        notify = frame(0, name="find")
        del notify["id"]
        self.assertIsNone(protocol._reply(notify, self.reader))
        protocol._reply(frame(0, "ping"), self.reader)
        protocol._reply(frame(0, "tools/list"), self.reader)
        self.assertEqual(budget.used, 0)
        for bad in (frame(1, name="unknown"), frame(2, name="find", arguments=[])):
            self.assertEqual(protocol._reply(bad, self.reader)["error"]["code"], -32602)
        self.invoke.side_effect = RuntimeError("test")
        bad = protocol._reply(frame(3, name="find"), self.reader)
        self.assertEqual(bad["error"]["code"], -32603)
        self.invoke.side_effect = None
        info = self.call()["call_budget"]
        self.assertEqual((info["used"], info["errors"], info["remaining"]), (4, 3, 0))
        protocol._reply(frame(0, "initialize", protocolVersion="2025-11-25"), self.reader)
        denied = protocol._reply(frame(4, name="find"), self.reader)["result"]
        self.assertTrue(denied["isError"])
        self.assertNotIn("structuredContent", denied)
        self.assertIn("Tool not run", denied["content"][0]["text"])
        self.assertEqual(self.invoke.call_count, 2)

    def test_retry_block_survives_and_error_counts_against_budget(self):
        self.reader.call_budget = CallBudget(2)
        self.invoke.side_effect = protocol.ArgumentHint("retry", {"limit": 40})
        error = protocol._reply(frame(3, name="find"), self.reader)["result"]
        self.assertTrue(error["isError"])
        first, second = error["content"]
        self.assertIn("1/2", first["text"])
        self.assertEqual(json.loads(second["text"])["retry"]["arguments"], {"limit": 40})
        self.invoke.side_effect = None
        self.assertEqual(self.call(limit=40)["call_budget"]["errors"], 1)

    def test_budget_does_not_replace_an_error_with_a_serialization_failure(self):
        self.reader.call_budget = CallBudget(1)
        self.invoke.side_effect = ValueError("Malformed field \ud800")
        req = frame(1, name="find", arguments={"name": "\ud800"})
        error = protocol._reply(req, self.reader)["result"]
        self.assertTrue(error["isError"])
        self.assertIn("Malformed field", error["content"][0]["text"])
        self.assertIn("1/1", error["content"][0]["text"])

    def test_byte_ceiling_uses_utf8_and_defers_the_reminder(self):
        self.reader.call_budget = CallBudget(1)
        large = {"text": "证" * ((protocol.MAX_BYTES - 80) // 3), "next_offset": 9}
        self.invoke.return_value = large
        self.assertEqual(self.call(), large)
        self.invoke.return_value = {"text": "small"}
        self.assertEqual(self.call()["call_budget"]["used"], 2)
        self.assertNotIn("call_budget", self.call())

    def test_full_repeated_query_does_not_lose_notice_or_cursor(self):
        large = {"text": "x" * (protocol.MAX_BYTES - 100), "next_offset": 2}
        self.invoke.return_value = large
        self.assertEqual(self.call(), large)
        self.assertEqual(self.call(), large)
        self.invoke.return_value = {"text": "available"}
        self.assertEqual(self.call()["call_budget"]["repeats"], 2)

    def test_inline_notice_keeps_cursor_and_cached_evidence_unchanged(self):
        self.reader.call_budget = CallBudget(1)
        hello = frame(0, "initialize", protocolVersion="2025-11-25",
                      clientInfo={"name": "claude-code"})
        protocol._reply(hello, self.reader)
        req = frame(1, name="find")
        self.invoke.return_value = {"text": "证" * ((protocol.MAX_BYTES - 70) // 3),
                                    "next_offset": 11}
        full = protocol._reply(req, self.reader)["result"]
        self.assertEqual(full["structuredContent"], self.invoke.return_value)
        cached = {"text": "small", "next_offset": 12}
        self.invoke.return_value = cached
        delivered = protocol._reply(req, self.reader)["result"]
        self.assertEqual(delivered["structuredContent"]["call_budget"]["used"], 2)
        self.assertNotIn("call_budget", cached)
        self.assertEqual(self.call(), cached)

    def test_resumable_scans_and_stale_responses_are_never_flagged_as_loops(self):
        for result in (
            {"status": "seeking"},
            {"scan": {"resumable": True}},
            {"freshness": {"status": "stale"}},
        ):
            self.invoke.return_value = result
            self.assertEqual(self.call(), result)
            self.assertEqual(self.call(), result)
        self.assertEqual(self.reader.call_budget.used, 6)
        self.assertEqual(self.reader.call_budget.repeats, 0)

    def test_no_budget_state_across_connections_and_opt_out(self):
        self.reader.call_budget = CallBudget(0)
        with patch("call_budget.hashlib.sha256") as digest:
            for _ in range(25):
                self.assertNotIn("call_budget", self.call())
            digest.assert_not_called()
        self.assertEqual(self.reader.call_budget.used, 0)
        self.reader.call_budget = CallBudget(1)
        self.assertEqual(self.call()["call_budget"]["used"], 1)
        self.reader.call_budget = CallBudget()
        self.assertNotIn("call_budget", self.call())


class EntryPoints(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.args = ["--root", str(HOME / "example"), "--db", str(Path(tmp.name) / "t.db")]
        self.command = [sys.executable, "-I", "-B", str(HOME / "lens.py"), "serve", *self.args]

    def test_registration_and_rejection_before_launch(self):
        flags = ["--debug-budget", "0", "--call-budget", "4", "--hard-call-limit"]
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream):
            register_claude.main(self.args + ["--dry-run", *flags])
        self.assertEqual(shlex.split(stream.getvalue().splitlines()[-1])[-len(flags):], flags)
        for bad in (["-1"], ["10001"], ["0", "--hard-call-limit"]):
            opts = ["--call-budget", *bad]
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                register_claude.main(self.args + ["--dry-run", *opts])
            proc = subprocess.run(self.command + opts, input=b"", capture_output=True, timeout=10)
            self.assertEqual(proc.returncode, 2)

    def test_default_budget_is_visible_to_the_stdio_client_with_checkpoints_off(self):
        client = Stdio(self.command + ["--debug-budget", "0"], subprocess.DEVNULL)
        self.addCleanup(client.close)
        client.initialize()
        notices = []
        for i in range(1, 25):
            reply = client.rpc("tools/call", {"name": "index_status"})
            first, *rest = reply["content"]
            self.assertEqual(json.loads(first["text"]), reply["structuredContent"])
            self.assertNotIn("debug_checkpoint", reply["structuredContent"])
            if rest:
                info = json.loads(rest[0]["text"])["call_budget"]
                self.assertEqual((info["mode"], info["limit"], info["used"]), ("soft", 20, i))
                notices.append(i)
        self.assertEqual(notices, [14, 18, 20])

    def test_claude_code_can_read_budget_from_first_text_block(self):
        for version in ("2025-11-25", "2025-03-26"):
            client = Stdio(self.command + ["--call-budget", "1", "--debug-budget", "0"],
                           subprocess.DEVNULL)
            self.addCleanup(client.close)
            client.rpc("initialize", {
                "protocolVersion": version,
                "clientInfo": {"name": "claude-code", "version": "2.1.283"},
                "capabilities": {},
            })
            client.rpc("notifications/initialized", {}, notify=True)
            reply = client.rpc("tools/call", {"name": "overview"})
            self.assertEqual(len(reply["content"]), 1)
            first = json.loads(reply["content"][0]["text"])
            self.assertEqual(first["call_budget"]["remaining"], 0)
            if version == "2025-11-25":
                self.assertEqual(first, reply["structuredContent"])
            else:
                self.assertNotIn("structuredContent", reply)

    def test_legacy_batch_hard_cap_survives_initialize_and_keeps_ping_available(self):
        hello = frame(0, "initialize", protocolVersion="2025-03-26")
        requests = [
            hello,
            [frame(i, name="index_status") for i in range(3)],
            hello,
            frame(4, name="index_refresh"),
            frame(5, "ping"),
        ]
        raw = "".join(json.dumps(r) + "\n" for r in requests).encode()
        output = subprocess.check_output(
            self.command + ["--debug-budget", "0", "--call-budget", "2", "--hard-call-limit"],
            input=raw, timeout=15,
        )
        _, batch, _, denied, ping = map(json.loads, output.splitlines())
        first, second, third = [item["result"] for item in batch]
        self.assertNotIn("structuredContent", first)
        self.assertEqual(json.loads(second["content"][1]["text"])["call_budget"]["used"], 2)
        self.assertTrue(third["isError"])
        self.assertTrue(denied["result"]["isError"])
        self.assertEqual(ping["result"], {})
        self.assertFalse(Path(self.args[-1]).exists())
