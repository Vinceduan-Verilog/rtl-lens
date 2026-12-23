"""Exact coverage, identity and response limits for per-location snippet windows."""

import contextlib
from copy import deepcopy
import io
import json
import os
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


def numbered(piece):
    result = {}
    for row in piece["text"].split("\n"):
        if row and not row.startswith("--- lines"):
            n, value = row.split("  ", 1)
            if int(n) in result:
                raise AssertionError("Duplicate physical line")
            result[int(n)] = value
    return result


def expand(pairs):
    return {n for low, high in pairs for n in range(low, high + 1)}


class SourceBundles(unittest.TestCase):
    def build(self, files, mode="units"):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        for name, data in files.items():
            path = self.root / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(data.encode())
        args = SimpleNamespace(
            root=self.root, db=self.root / "sample.db", mode=mode, no_uvm_auto=True,
            max_mib=None, checkpoint=0, source=[], detail=[], structure=[], exclude=[],
            filelist=[], incdir=[], scripts=[], rebuild=False, verify=False,
        )
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            catalog.index(args)
        self.r = Reader(args.db)
        self.addCleanup(self.r.db.close)

    def ask(self, windows, **kwargs):
        args = dict({"file": "a.sv", "line": 1, "windows": windows}, **kwargs)
        original = deepcopy(args)
        result = protocol.invoke(self.r, "snippet", args)
        self.assertEqual(args, original)
        self.assertLessEqual(len(protocol.encode(result).encode()), protocol.MAX_BYTES)
        self.assertEqual(result["freshness"]["status"], "verified")
        self.assertEqual(result["freshness"]["checked"], len(result.get("sources", [])) + 1)
        for piece in [result, *result.get("sources", ())]:
            numbers = list(numbered(piece))
            self.assertEqual(
                numbers,
                [
                    n for row in piece["ranges"]
                    for n in range(row["start_line"], row["end_line"] + 1)
                ],
            )
            self.assertEqual(
                set(piece["anchors"]) - set(numbers), set(piece["missing_lines"])
            )
        return result

    def test_overlapping_different_radii_duplicate_centers_and_distinct_files(self):
        files = {
            path: "\ufeff" + "\r\n".join(f"// {path}:{n}" for n in range(1, 51))
            for path in ("a.sv", "rtl/a.sv", "extra.sv")
        }
        self.build(files)
        opened = []
        real = Path.open

        def counted(path, *a, **kw):
            opened.append(path)
            return real(path, *a, **kw)

        windows = [
            {"line": 9, "context": 0},
            {"line": 13, "context": 12},
            {"line": 9, "context": 4},
            {"file": "rtl/a.sv", "line": 9},
            {"line": 50},
            {"file": "extra.sv", "line": 9, "context": 0},
            {"file": "rtl/a.sv", "line": 10},
        ]
        with patch.object(Path, "open", counted):
            out = self.ask(windows, line=26, context=2)
        self.assertEqual(opened, [self.root / path for path in files])
        self.assertFalse(out["truncated"])
        self.assertEqual(out["anchors"], [9, 13, 26, 50])
        wanted = [
            list(range(1, 29)) + [48, 49, 50],
            list(range(7, 13)),
            [9],
        ]
        self.assertEqual([p["file"] for p in out["sources"]], ["rtl/a.sv", "extra.sv"])
        for piece, expected in zip([out, *out["sources"]], wanted):
            path = piece["file"]
            self.assertEqual(numbered(piece), {n: f"// {path}:{n}" for n in expected})

    def test_empty_file_missing_anchors_and_last_line(self):
        self.build({"a.sv": "// valid", "b.sv": "", "c.sv": "// end\n"})
        out = self.ask([
            {"file": "b.sv", "line": 1},
            {"file": "c.sv", "line": 2},
            {"file": "c.sv", "line": 1},
        ])
        self.assertTrue(out["truncated"])
        self.assertFalse(out["missing_lines"])
        b, c = out["sources"]
        self.assertEqual(b["text"], "")
        self.assertEqual(b["missing_lines"], [1])
        self.assertEqual(c["missing_lines"], [2])
        self.assertEqual(numbered(c), {1: "// end"})

    def test_maximum_windows_and_budget_coverage(self):
        files = {f"{letter}.sv": ("//" + "逻辑🟦" * 70 + "\n") * 49 for letter in "abcdefgh"}
        self.build(files)
        windows = [{"file": path, "line": 25} for path in list(files)[1:]]
        out = self.ask(windows, context=24, line=25)
        self.assertTrue(out["truncated"])
        self.assertIn("omitted_ranges", out["hint"])
        self.assertEqual(len(out["sources"]), 7)
        for piece in [out, *out["sources"]]:
            visible = numbered(piece)
            omitted = expand(piece["omitted_ranges"])
            self.assertEqual(visible[25], files[piece["file"]].splitlines()[24])
            self.assertFalse(piece["clipped_lines"])
            self.assertGreater(piece["omitted_lines"], 0)
            self.assertEqual(len(omitted), piece["omitted_lines"])
            self.assertEqual(set(range(1, 50)) - visible.keys(), omitted)

    def test_only_clipped_when_unavoidable(self):
        paths = [f"{letter}.sv" for letter in "abcdefgh"]
        self.build({path: "//" + "\x01" * 398 + "\n" for path in paths})
        windows = [{"file": path, "line": 1} for path in paths[1:]]
        out = self.ask(windows)
        self.assertTrue(out["truncated"])
        for piece in [out, *out["sources"]]:
            self.assertEqual(piece["clipped_anchors"], [1])
            self.assertEqual(expand(piece["clipped_ranges"]), {1})
            self.assertGreater(numbered(piece)[1].count("\x01"), 100)

    def test_metadata_overflow_preserves_nearby_context_not_just_anchors(self):
        # Slightly over budget. A second pass may still need to split a range.
        self.build({"a.sv": ("//" + "x" * 85 + "\n") * 147})
        out = self.ask([{"line": 74}, {"line": 123}], line=25, context=24)
        self.assertTrue(out["truncated"])
        self.assertEqual(out["clipped_anchors"], [])
        self.assertGreaterEqual(len(numbered(out)), 130)
        self.assertEqual(out["omitted_lines"] + len(numbered(out)), 147)

    def test_long_final_row_of_range_cannot_shift_later_windows(self):
        long = "//" + "字" * 3000 + "\n"
        self.build({"a.sv": long + "// skip\n// middle\n" * 3 + "// final"})
        reads = []
        real = Path.open

        def watched(path, *args, **kw):
            stream = real(path, *args, **kw)
            read = stream.readline

            def record(size):
                reads.append(stream.tell())
                return read(size)

            stream.readline = record
            return stream

        with patch.object(Path, "open", watched):
            out = self.ask([{"line": 3}, {"line": 8}], context=0)
        self.assertEqual(reads, sorted(set(reads)))
        self.assertEqual(out["clipped_anchors"], [1])
        self.assertEqual(numbered(out), {1: long[:400], 3: "// middle", 8: "// final"})

    def test_do_not_clip_anchors_that_fit_without_context(self):
        lines = [1 + i * 3 for i in range(8)]
        data = "".join(
            "//" + "\x01" * (259 if n in lines else 397) + "\n" for n in range(1, 24)
        )
        self.build({"a.sv": data})
        out = self.ask([{"line": n} for n in lines[1:]], context=1)
        self.assertEqual(out["clipped_anchors"], [])
        self.assertTrue(out["omitted_lines"])
        self.assertEqual(numbered(out), {n: "//" + "\x01" * 259 for n in lines})

    def test_validate_all_before_opening(self):
        self.build({"a.sv": "// valid", "b.sv": "// valid"})
        for path in ("../other.sv", "missing.sv", "../a.sv", str(self.root / "a.sv")):
            with self.subTest(path=path), patch.object(Path, "open") as opened:
                with self.assertRaisesRegex(ValueError, "index"):
                    self.ask([{"file": path, "line": 1}])
                opened.assert_not_called()
        (self.root / "b.sv").write_bytes(b"// changed\n")
        with patch.object(Path, "open") as opened:
            with self.assertRaisesRegex(ValueError, "changed"):
                self.ask([{"file": "b.sv", "line": 20}])
            opened.assert_not_called()

    def test_swap_same_size_and_mtime_during_other_file_read(self):
        self.build({"a.sv": "abc", "b.sv": "def"})
        old, new = self.root / "a.sv", self.root / "replacement"
        ts = old.stat().st_mtime_ns
        new.write_bytes(b"xyz")
        os.utime(new, ns=(ts, ts))
        real = Path.open

        def replace(path, *a, **kw):
            if path.name == "b.sv":
                os.replace(new, old)
            return real(path, *a, **kw)

        with patch.object(Path, "open", replace), self.assertRaisesRegex(ValueError, "changed"):
            self.ask([{"file": "b.sv", "line": 1}])

    def test_invalid_windows_and_no_also_repair_on_unmapped_capture(self):
        self.build({"a.sv": "// valid"})
        log = self.root / "observed.log"
        log.write_bytes(b"ns=0 START\n")
        protocol.attach(self.r, log)
        for windows in (
            [], [1], [{}], [{"line": True}], [{"line": 0}], [{"line": 200000001}],
            [{"line": 1, "context": False}], [{"line": 1, "context": 25}],
            [{"line": 1, "offset": 1}], [{"line": 1, "file": ""}],
            [{"line": 1, "file": "x" * 513}], [{"line": 1, "file": "\x00"}],
            [{"line": 1}] * 8,
        ):
            with self.subTest(windows=windows):
                with self.assertRaises(ValueError):
                    self.ask(windows)
                with self.assertRaises(ValueError):
                    self.r.snippet("a.sv", 1, windows=windows)
        req = dict(file="a.sv", line=1, windows=[{"line": 1}])
        with self.assertRaises(ValueError):
            self.ask(req["windows"], context=25)
        with patch.object(self.r, "query") as query:
            params = dict(name="snippet", arguments=dict(req, also=[2] * 8, context=25))
            err = protocol.handle(dict(method="tools/call", params=params), self.r)
            self.assertTrue(err["isError"])
            query.assert_not_called()
        params = dict(name="snippet", arguments=req)
        reply = protocol.handle(dict(method="tools/call", params=params), self.r)
        data = json.loads(reply["content"][0]["text"])
        self.assertFalse(data["truncated"])
        self.assertNotIn("argument_repair", data)

    def test_only_visible_lines_of_each_file_contribute_to_hints(self):
        sv = (
            "module bp;\nlogic [143:0] pool;\nwire [4:0] used = take;\n"
            "wire [7:0] left = total - used;\nwire [143:0] rest = pool[71:0] >> (used*8);\n"
            "endmodule\n"
        )
        self.build({"a.sv": "// head\n" * 6, "b.sv": sv}, mode="full")
        secondary = self.ask([{"file": "b.sv", "line": 5, "context": 3}])
        self.assertNotIn("width_hint", secondary)
        self.assertEqual(secondary["sources"][0]["width_hint"]["slice_bytes"], 9)
        primary = self.ask(
            [{"file": "a.sv", "line": 2, "context": 3}], file="b.sv", line=5
        )
        self.assertEqual(primary["width_hint"]["slice_bytes"], 9)
        self.assertNotIn("width_hint", primary["sources"][0])

    def test_real_stdio_schema_and_first_overflow_never_evict_files(self):
        self.build({
            "a.sv": ("// " + "x" * 360 + "\n") * 100,
            "rtl/a.sv": ("// " + "y" * 360 + "\n") * 100,
        })
        log = self.root / "case.log"
        log.write_bytes(b"ns=1 READY\n")
        client = Stdio(
            [
                sys.executable, "-I", "-B", str(Path(__file__).resolve().parents[1] / "lens.py"),
                "serve", "--db", str(self.root / "sample.db"), "--capture", str(log),
            ],
            subprocess.DEVNULL,
        )
        self.addCleanup(client.close)
        client.rpc("initialize", {
            "protocolVersion": "2025-11-25", "capabilities": {},
            "clientInfo": {"name": "bundle-test", "version": "1"},
        })
        client.rpc("notifications/initialized", {}, notify=True)
        specs = client.rpc("tools/list", {})["tools"]
        schema = next(t["inputSchema"] for t in specs if t["name"] == "snippet")
        windows = schema["properties"]["windows"]
        self.assertEqual(windows["maxItems"], 7)
        self.assertEqual(windows["items"]["required"], ["line"])
        self.assertFalse(windows["items"]["additionalProperties"])
        args = dict(file="a.sv", line=25, context=24, windows=[
            dict(file="rtl/a.sv", line=25), dict(line=80),
            dict(file="rtl/a.sv", line=80),
        ])
        req = dict(name="snippet", arguments=args)
        reply = client.rpc("tools/call", req)
        self.assertFalse(reply.get("isError"))
        body = reply["content"][0]["text"]
        self.assertLessEqual(len(body.encode()), protocol.MAX_BYTES)
        result = json.loads(body)
        self.assertEqual(result, reply["structuredContent"])
        self.assertTrue(result["truncated"])
        self.assertEqual(result["freshness"]["checked"], 2)
        self.assertEqual(len(result["sources"]), 1)
        for p, char in zip([result, *result["sources"]], "xy"):
            self.assertEqual(p["anchors"], [25, 80])
            self.assertEqual([numbered(p)[n] for n in p["anchors"]], ["// " + char * 360] * 2)
            self.assertTrue(p["omitted_ranges"])
        args["windows"][0]["file"] = "unindexed-source.sv"
        err = client.rpc("tools/call", req)
        self.assertTrue(err["isError"])
        self.assertNotIn("unindexed-source.sv", protocol.encode(err))
        self.assertNotIn("x" * 40, protocol.encode(err))
