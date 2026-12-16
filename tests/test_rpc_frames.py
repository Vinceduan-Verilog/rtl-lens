"""MCP stdio framing, JSON-RPC errors and version-dependent batch handling."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import protocol


ROOT = Path(__file__).resolve().parents[1]
MIB = 1024 * 1024


def call(i, method="ping", **params):
    return {"jsonrpc": "2.0", "id": i, "method": method, "params": params}


def init(version="2025-03-26"):
    return call(
        0,
        "initialize",
        protocolVersion=version,
        capabilities={},
        clientInfo={"name": "frame-test", "version": "1"},
    )


NOTIFY = {"jsonrpc": "2.0", "method": "notifications/initialized"}


def frame(obj):
    if isinstance(obj, bytes):
        return obj
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


class RpcFrames(unittest.TestCase):
    def exchange(self, *objects):
        with tempfile.TemporaryDirectory() as folder:
            cmd = [
                sys.executable,
                "-I",
                "-B",
                str(ROOT / "lens.py"),
                "serve",
                "--root",
                str(ROOT / "example"),
                "--db",
                str(Path(folder) / "test.db"),
            ]
            data = b"".join(frame(item) + b"\n" for item in objects)
            proc = subprocess.run(cmd, input=data, capture_output=True, timeout=20)
            self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])
            if not proc.stdout:
                return []
            self.assertTrue(proc.stdout.endswith(b"\n"))
            return [json.loads(line.decode("utf-8")) for line in proc.stdout[:-1].split(b"\n")]

    def error(self, reply, code, i=None):
        self.assertEqual(set(reply), {"id", "jsonrpc", "error"})
        self.assertEqual(reply["jsonrpc"], "2.0")
        self.assertEqual(reply["id"], i)
        self.assertEqual(reply["error"]["code"], code)
        self.assertIsInstance(reply["error"]["message"], str)

    def test_bad_json_is_distinct_from_invalid_requests(self):
        broken = [b"{", b"[1,]", b"\xff", b'{"id":NaN}', b"Infinity", b"-Infinity", b""]
        invalid = [
            None,
            False,
            5,
            "x",
            {},
            [],
            {"jsonrpc": "2.0"},
            {"method": "ping"},
            {"jsonrpc": "2.0", "method": 3},
            {"jsonrpc": "2.0", "method": "ping", "params": None},
        ]
        replies = self.exchange(*broken, *invalid, call(0))
        self.assertEqual(len(replies), len(broken) + len(invalid) + 1)
        for reply in replies[: len(broken)]:
            self.error(reply, -32700)
        for reply in replies[len(broken) : -1]:
            self.error(reply, -32600)
        self.assertEqual(replies[-1], {"jsonrpc": "2.0", "id": 0, "result": {}})

    def test_ids_and_notifications(self):
        bad = [None, False, True, [], {}, 2.5]
        ids = [0, -1, "", "任务🚀", "x\ny"]
        silent = [
            NOTIFY,
            {"jsonrpc": "2.0", "method": "ping"},
            {"jsonrpc": "2.0", "method": "does/not/exist"},
            {"jsonrpc": "2.0", "method": "tools/call", "params": {"name": "index_refresh"}},
        ]
        replies = self.exchange(
            *silent,
            *(call(i) for i in bad),
            *(call(i) for i in ids),
            call(7, "notifications/initialized"),
            call(8, "tools/call", name="index_status"),
        )
        self.assertEqual(len(replies), len(ids) + len(bad) + 2)
        for reply in replies[: len(bad)]:
            self.error(reply, -32600)
        self.assertEqual([r["id"] for r in replies[len(bad) : -2]], ids)
        self.error(replies[-2], -32600, 7)
        status = json.loads(replies[-1]["result"]["content"][0]["text"])
        self.assertEqual(status["state"], "empty")

    def test_errors_keep_readable_ids(self):
        replies = self.exchange(
            dict(call(1), jsonrpc="1.0"),
            dict(call(2), method=False),
            dict(call("a"), params=""),
            dict(call("b"), params=[]),
            call(3, "initialize", protocolVersion=42),
            call(4, "unknown"),
            call(5, "tools/call", name="find", arguments=[]),
            call(6, "tools/call", name="not_registered"),
            call(7, "tools/call", name="find", arguments={"unknown": True}),
        )
        for reply, (i, code) in zip(
            replies,
            [
                (1, -32600),
                (2, -32600),
                ("a", -32600),
                ("b", -32602),
                (3, -32602),
                (4, -32601),
                (5, -32602),
                (6, -32602),
            ],
        ):
            self.error(reply, code, i)
        self.assertEqual(len(replies), 9)
        self.assertTrue(replies[-1]["result"]["isError"])

    def test_overlong_frames_are_drained_once_and_recover(self):
        data = frame(call("limit"))
        exact = data.ljust(MIB, b" ")
        replies = self.exchange(exact + b"\r", exact + b" ", b"x" * (3 * MIB + 19), call("ok"))
        self.assertEqual(len(replies), 4)
        self.assertEqual(replies[0]["id"], "limit")
        self.error(replies[1], -32600)
        self.error(replies[2], -32600)
        self.assertEqual(replies[3]["result"], {})
        self.assertEqual(replies[3]["id"], "ok")

    def test_only_negotiated_march_session_accepts_batches(self):
        for requested in ("2024-11-05", "2025-06-18", "2025-11-25", "2099-01-01"):
            with self.subTest(requested=requested):
                first, hello, denied, ok = self.exchange(
                    [init()],
                    init(requested),
                    NOTIFY,
                    [call(1, "tools/call", name="index_refresh")],
                    call(2, "tools/call", name="index_status"),
                )
                self.error(first, -32600)
                expected = "2025-11-25" if requested == "2099-01-01" else requested
                self.assertEqual(hello["result"]["protocolVersion"], expected)
                self.error(denied, -32600)
                self.assertEqual(json.loads(ok["result"]["content"][0]["text"])["state"], "empty")

    def test_march_mixed_batch_and_all_notifications(self):
        ignored = {
            "jsonrpc": "2.0",
            "method": "notifications/cancelled",
            "params": {"requestId": 99},
        }
        batch = [
            call(1),
            ignored,
            42,
            {"bad": True},
            call("missing", "unknown"),
            [call(2)],
            dict(init("2025-11-25"), id=3),
            call(4, "tools/call", name="index_status"),
        ]
        hello, empty, answers, single, end = self.exchange(
            init(), NOTIFY, [], [ignored, NOTIFY], batch, [call(5)], call(6)
        )
        self.assertEqual(hello["result"]["protocolVersion"], "2025-03-26")
        self.error(empty, -32600)
        self.assertEqual(len(answers), 7)
        self.assertEqual(answers[0], {"jsonrpc": "2.0", "id": 1, "result": {}})
        self.error(answers[1], -32600)
        self.error(answers[2], -32600)
        self.error(answers[3], -32601, "missing")
        self.error(answers[4], -32600)
        self.error(answers[5], -32600, 3)
        self.assertEqual(answers[6]["id"], 4)
        self.assertIn("content", answers[6]["result"])
        self.assertEqual(single, [{"jsonrpc": "2.0", "id": 5, "result": {}}])
        self.assertEqual(end["id"], 6)

    def test_large_batch_writes_each_result_before_the_next_query(self):
        # Keep the sink constant-size. Producing an array of responses first
        # would fail at the second query, even if serialized in small chunks.
        class Sink:
            sent = 0

            def write(self, chunk):
                if chunk.startswith(b"{"):
                    self.sent += 1

            def flush(self):
                pass

        class Reader:
            calls = 0

            def call(self, *args):
                if sink.sent != self.calls:
                    raise AssertionError("Previous result still buffered")
                self.calls += 1
                return {"text": "x" * 14000}

        sink = Sink()
        reader = Reader()
        size = 500
        batch = [call(i + 1, "tools/call", name="overview") for i in range(size)]
        protocol._write_batch(batch, reader, sink)
        self.assertEqual((reader.calls, sink.sent), (size, size))


if __name__ == "__main__":
    unittest.main()
