"""Cross-file snippet context limits, retry fidelity and explicit reductions."""

import contextlib
from copy import deepcopy
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import catalog
from mcp_bench import Stdio
from navigate import Reader
import protocol


class WindowContext(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        for file in ("a.sv", "b.sv"):
            (root / file).write_bytes("".join(f"// {file}:{n}\n" for n in range(1, 151)).encode())
        for i in range(7):
            (root / f"large{i}.sv").write_bytes((b"//" + b"\x01" * 398 + b"\n") * 49)
        args = SimpleNamespace(
            root=root, db=root / "index.db", mode="units", no_uvm_auto=True,
            max_mib=None, checkpoint=0, source=[], detail=[], structure=[], exclude=[],
            filelist=[], incdir=[], scripts=[], rebuild=False, verify=False,
        )
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            catalog.index(args)
        cls.reader = Reader(args.db)
        cls.addClassCleanup(cls.reader.db.close)
        log = root / "observed.log"
        log.write_bytes(b"ns=0 START\n")
        protocol.attach(cls.reader, log)

    def call(self, args):
        original = deepcopy(args)
        params = dict(name="snippet", arguments=args)
        out = protocol.handle(dict(method="tools/call", params=params), self.reader)
        self.assertEqual(args, original)
        if out.get("isError"):
            self.assertNotIn("structuredContent", out)
            self.assertLessEqual(len(protocol.encode(out).encode()), protocol.MAX_BYTES)
        else:
            body = out["content"][0]["text"]
            self.assertEqual(json.loads(body), out["structuredContent"])
            self.assertLessEqual(len(body.encode()), protocol.MAX_BYTES)
        return out

    def test_one_validated_retry_repairs_only_explicit_fields(self):
        for primary in (None, 0, 24, 25, 30, 60, 512):
            args = dict(file="a.sv", line=60, windows=[
                dict(file="b.sv", line=60, context=36),
                dict(line=140, context=0),
                dict(file="b.sv", line=110),
                dict(line=60, context=52),
            ])
            if primary is not None:
                args["context"] = primary
            with self.subTest(primary=primary), patch.object(self.reader, "query") as query:
                message, proposal = self.call(args)["content"]
                query.assert_not_called()
                self.assertIn("context in 0..24", message["text"])
                self.assertIn("windows[0].context=36", message["text"])
                self.assertIn("windows[3].context=52", message["text"])
                self.assertIn("cap_context=true", message["text"])
                expected = deepcopy(args)
                if primary is not None:
                    expected["context"] = min(primary, 24)
                for i in (0, 3):
                    expected["windows"][i]["context"] = 24
                retry = json.loads(proposal["text"])["retry"]
                self.assertEqual(retry, dict(name="snippet", arguments=expected))
                protocol.validate(retry["name"], retry["arguments"])
            out = self.call(retry["arguments"])["structuredContent"]
            self.assertEqual(out["freshness"]["checked"], 2)
            self.assertFalse(out["truncated"])
            self.assertEqual(out["anchors"], [60, 140])
            self.assertEqual(out["sources"][0]["anchors"], [60, 110])

    def test_explicit_cap_distinguishes_inheritance_overlaps_and_files(self):
        args = dict(file="a.sv", line=60, context=60, cap_context=True, windows=[
            dict(file="b.sv", line=60),
            dict(file="b.sv", line=60, context=36),
            dict(line=140, context=0),
            dict(line=60, context=52),
        ])
        with patch.object(self.reader, "query", wraps=self.reader.query) as query:
            out = self.call(args)["structuredContent"]
            query.assert_called_once()
        other, = out["sources"]
        self.assertEqual(out["context_adjustments"], [
            dict(path="context", line=60, requested=60, applied=24),
            dict(path="windows[3].context", line=60, requested=52, applied=24),
        ])
        self.assertEqual(other["context_adjustments"], [
            dict(path="windows[0].context", line=60, requested=60, applied=24, inherited=True),
            dict(path="windows[1].context", line=60, requested=36, applied=24),
        ])
        for piece, path in ((out, "a.sv"), (other, "b.sv")):
            self.assertTrue(piece["truncated"])
            self.assertEqual(piece["file"], path)
            expected = list(range(36, 85)) + ([140] if path == "a.sv" else [])
            rows = [s for s in piece["text"].splitlines() if not s.startswith("---")]
            self.assertEqual(rows, [f"{n}  // {path}:{n}" for n in expected])
        self.assertIn("context_adjustments", out["hint"])

    def test_secondary_only_and_unchanged_requests(self):
        args = dict(file="a.sv", line=60, windows=[dict(file="b.sv", line=60, context=24)])
        original = self.call(args)["structuredContent"]
        for flag in (True, False):
            self.assertEqual(original, self.call(dict(args, cap_context=flag))["structuredContent"])
        args["windows"][0]["context"] = 512
        self.assertTrue(self.call(dict(args, cap_context=False))["isError"])
        out = self.call(dict(args, cap_context=True))["structuredContent"]
        self.assertTrue(out["truncated"])
        self.assertNotIn("context_adjustments", out)
        self.assertEqual(out["text"], original["text"])
        other, = out["sources"]
        self.assertTrue(other["truncated"])
        self.assertEqual(other["text"], original["sources"][0]["text"])
        self.assertEqual(other["context_adjustments"][0]["requested"], 512)

    def test_adjustments_share_budget_with_all_existing_truncation_notices(self):
        args = dict(file="a.sv", line=999, context=30, cap_context=True, windows=[
            dict(file=f"large{i}.sv", line=25) for i in range(7)
        ])
        out = self.call(args)["structuredContent"]
        self.assertEqual(out["freshness"]["checked"], 8)
        self.assertEqual(out["missing_lines"], [999])
        self.assertEqual(len(out["sources"]), 7)
        for name in ("context_adjustments", "missing_lines", "omitted_ranges", "clipped_ranges"):
            self.assertIn(name, out["hint"])
        for i, piece in enumerate(out["sources"]):
            self.assertEqual(piece["file"], f"large{i}.sv")
            self.assertEqual(piece["context_adjustments"][0]["path"], f"windows[{i}].context")
            self.assertEqual(piece["anchors"], [25])
            self.assertEqual(piece["clipped_anchors"], [25])
            self.assertEqual(piece["omitted_ranges"], [[1, 24], [26, 49]])

    def test_no_proposal_or_read_for_any_other_invalid_field(self):
        valid = dict(file="a.sv", line=60, context=30, windows=[dict(line=1, context=36)])
        cases = [
            dict(valid, unknown=True), dict(valid, also=[2]), dict(valid, context=513),
            dict(valid, line=False), dict(valid, windows=valid["windows"] * 8),
            dict(valid, file="../a.sv"), dict(valid, file="\ud800"),
        ]
        for value in (False, None, "36", 36.0, -1, 513):
            cases.append(dict(valid, windows=[*valid["windows"], dict(line=2, context=value)]))
        for bad in (dict(offset=1), dict(cap_context=True), dict(line=True), dict(file="C:/x")):
            cases.append(dict(valid, windows=[*valid["windows"], {"line": 2, **bad}]))
        requests = [dict(case, cap_context=flag) for case in cases for flag in (True, False)]
        requests.extend(dict(valid, cap_context=v) for v in (1, "true", None))
        requests.extend([
            dict(file="a.sv", line=1, cap_context=True),
            dict(file="a.sv", line=1, also=[2], context=30, cap_context=True),
        ])
        with patch.object(self.reader, "query") as query:
            for args in requests:
                with self.subTest(args=args):
                    out = self.call(args)
                    self.assertTrue(out["isError"])
                    self.assertEqual(len(out["content"]), 1)
            query.assert_not_called()

    def test_oversized_retry_is_not_partially_emitted(self):
        args = dict(file="🟦" * 512, line=1, context=60, windows=[
            dict(file="🟦" * 512, line=i) for i in range(1, 8)
        ])
        out = self.call(args)
        self.assertTrue(out["isError"])
        self.assertEqual(len(out["content"]), 1)
        self.assertIn("cap_context=true", out["content"][0]["text"])

    def test_stdio_schema_and_primary_only_overflow(self):
        lens = Path(__file__).resolve().parents[1] / "lens.py"
        db = self.reader.root / "index.db"
        client = Stdio(
            [sys.executable, "-I", "-B", str(lens), "serve", "--db", str(db)],
            subprocess.DEVNULL,
        )
        self.addCleanup(client.close)
        client.rpc("initialize", {
            "protocolVersion": "2025-11-25", "capabilities": {},
            "clientInfo": {"name": "window-context-test", "version": "1"},
        })
        client.rpc("notifications/initialized", {}, notify=True)
        tools = client.rpc("tools/list", {})["tools"]
        schema = next(t["inputSchema"] for t in tools if t["name"] == "snippet")
        self.assertEqual(schema["properties"]["cap_context"]["type"], "boolean")
        windows = schema["else"]["then"]
        self.assertEqual(windows["if"]["properties"]["cap_context"], {"const": False})
        strict = windows["then"]["properties"]
        self.assertEqual(strict["context"]["maximum"], 24)
        self.assertEqual(strict["windows"]["items"]["properties"]["context"]["maximum"], 24)
        args = dict(file="a.sv", line=60, context=30, windows=[dict(file="b.sv", line=90)])
        error = client.rpc("tools/call", dict(name="snippet", arguments=args))
        self.assertTrue(error["isError"])
        retry = json.loads(error["content"][1]["text"])["retry"]
        self.assertEqual(retry, dict(name="snippet", arguments=dict(args, context=24)))
        strict_out = client.rpc("tools/call", retry)["structuredContent"]
        capped = client.call("snippet", **args, cap_context=True)
        self.assertEqual(strict_out["text"], capped["text"])
        self.assertEqual(strict_out["sources"][0]["text"], capped["sources"][0]["text"])
        self.assertTrue(capped["sources"][0]["context_adjustments"][0]["inherited"])
