"""Exercise the public MCP boundary, including first use, scope and follow-up requests."""

from argparse import Namespace
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import shlex
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import catalog
import evidence
from managed import Project
from navigate import Reader
import protocol
import register_claude


HOME = Path(__file__).resolve().parents[1]
EXAMPLE = HOME / "example"
LOGS = HOME / "dev" / "ownership"
READ = set("overview find snippet hierarchy signal cycle_trace debug_start uvm".split())
MANAGED = READ | set(
    "search_file project_files index_status index_focus index_refresh index_cancel".split()
)
TRANSACTIONS = {"transaction_trace", "transaction_at", "transaction_chain"}


def specs(reader, version=None):
    page = protocol.handle(dict(method="tools/list"), reader, version)["tools"]
    return {t["name"]: t for t in page}


def rpc(reader, tool, **args):
    query = dict(jsonrpc="2.0", id=8, method="tools/call", params=dict(name=tool, arguments=args))
    return protocol._reply(query, reader)


class ToolProfiles(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        self.db = self.dir / "project.db"
        self.capture = self.dir / "run.log"
        self.capture.write_text("ns=1 W data=4\nns=2 W data=5\n", encoding="utf8")

    def project(self, profile="lean", groups=(), capture=None, **config):
        options = dict(
            root=EXAMPLE, db=self.db, filelist=["design.f"], source=[], paths="root",
            scripts=[], exclude=[], incdir=[], structure=[], detail=[], max_mib=None,
            no_uvm_auto=True, focus_mib=1, mode="units", checkpoint=0, verify=False,
            rebuild=False, tool_profile=profile, tool_groups=groups, capture=capture,
        )
        project = Project(Namespace(**dict(options, **config)))
        self.addCleanup(project.close)
        protocol.attach_options(project, project.args)
        return project

    def read_only(self, **params):
        reader = Reader(self.db)
        self.addCleanup(reader.db.close)
        args = Namespace(**dict(dict(tool_profile="lean", tool_groups=()), **params))
        protocol.attach_options(reader, args)
        return reader

    def ask(self, reader, tool, **args):
        result = rpc(reader, tool, **args)["result"]
        self.assertFalse(result.get("isError"), result)
        raw = result["content"][0]["text"]
        self.assertLessEqual(len(raw.encode("utf8")), protocol.MAX_BYTES)
        parsed = json.loads(raw)
        self.assertEqual(parsed, result["structuredContent"])
        return parsed

    def test_profiles_keep_the_same_index_and_find_shallow_uvm(self):
        lean = self.project()
        self.assertEqual(specs(lean).keys(), MANAGED)
        self.assertFalse(self.db.exists())
        catalog.index(lean.args, profile=lean.profile)
        other = self.project("full")
        self.assertEqual(lean.profile, other.profile)
        self.assertEqual(self.ask(other, "index_status")["state"], "ready")
        self.assertEqual(specs(other).keys(), MANAGED | {"scripts", "origin", "fault_trace"})
        where = dict(kind="report", name="CFG", file="tb/stream_pkg.sv")
        empty = self.ask(lean, "uvm", **where)
        self.assertEqual(empty["items"], [])
        self.assertIn("inconclusive", empty["coverage_note"])
        next_call = empty["next_call"]
        self.assertEqual(next_call["arguments"]["contains"], where["file"])
        match = self.ask(lean, next_call["name"], **next_call["arguments"])
        self.assertIn(18, [r["line"] for r in match["items"]])
        ro = self.read_only()
        self.assertEqual(specs(ro).keys(), READ)
        self.assertNotIn("next_call", self.ask(ro, "uvm", **where))
        self.assertTrue(self.ask(lean, "index_focus", file=where["file"], tier="full")["accepted"])
        self.assertEqual(self.ask(lean, "index_status", wait_seconds=8)["state"], "ready")
        found = self.ask(lean, "uvm", **where)
        self.assertNotIn("coverage_note", found)
        self.assertEqual([r["line"] for r in found["items"]], [18])
        absent = self.ask(lean, "uvm", **dict(where, name="ABSENT_ID"))
        self.assertNotIn("next_call", absent)
        self.assertNotIn("coverage_note", absent)

    def test_scripts_are_selected_once_without_changing_source_scope(self):
        lean = self.project(source=["scripts"])
        self.assertEqual(specs(lean).keys(), MANAGED)
        catalog.index(lean.args, profile=lean.profile)
        self.assertEqual(specs(lean).keys(), MANAGED)
        reconnected = self.project(source=["scripts"])
        self.assertEqual(specs(reconnected).keys(), MANAGED | {"scripts", "origin"})
        ro = self.read_only()
        self.assertEqual(specs(ro).keys(), READ | {"scripts", "origin"})
        self.assertTrue(self.ask(ro, "origin", module="byte_stage")["script_sites"])
        self.assertEqual(rpc(ro, "index_refresh")["error"]["code"], -32602)
        self.assertEqual(rpc(ro, "search_file", text="FIFO")["error"]["code"], -32602)
        # A differently scoped managed connection may not use another index for discovery.
        self.assertEqual(specs(self.project()).keys(), MANAGED)

    def test_shallow_checker_location_and_mistyped_path_have_distinct_next_steps(self):
        p = self.project()
        catalog.index(p.args, profile=p.profile)
        lead = self.ask(p, "debug_start", symptom="UVM_FATAL [CFG]", excerpts=True)
        self.assertIn(18, [x["line"] for x in lead["final_checks"]["sites"]])
        self.assertNotIn("No specific evidence", lead["next"])
        for path, leaf in (("wrong/stream_pkg.sv", "stream_pkg.sv"),
                           (r"tb\stream_pkg.sv", "stream_pkg.sv"), ("wrong/tb/", "tb")):
            out = self.ask(p, "uvm", kind="report", name="CFG", file=path)
            step = out["next_call"]
            self.assertEqual(step["name"], "project_files")
            self.assertEqual(step["arguments"]["contains"], leaf)
            candidates = self.ask(p, step["name"], **step["arguments"])
            self.assertIn("tb/stream_pkg.sv", protocol.encode(candidates))
            self.assertNotIn("next_call", candidates)
        for path in ("///", "wrong/../", "bad/./", "wrong/   /"):
            out = self.ask(p, "uvm", kind="report", name="CFG", file=path)
            self.assertIn("coverage_note", out)
            self.assertNotIn("next_call", out)

    def test_profile_index_does_not_force_a_whole_project_sort_on_first_search(self):
        p = self.project()
        catalog.index(p.args, profile=p.profile)
        db = sqlite3.connect(self.db)
        try:
            # All extra paths sort after the first real match. They must never be opened.
            db.executemany(
                "INSERT INTO src(path,lang,tier,size) VALUES(?,'sv',?,0)",
                (("zz/%05d.sv" % i, "units" if i % 2 else "full") for i in range(10000)),
            )
            db.commit()
        finally:
            db.close()

        reader = self.read_only()
        # A 129-path first page fits comfortably. A forced sort of 10k rows does not.
        reader.db.set_progress_handler(lambda: 1, 20000)
        try:
            page = reader.query("search_file", dict(text="byte_stage", limit=1))
        finally:
            reader.db.set_progress_handler(None, 0)
        self.assertEqual([hit["file"] for hit in page["items"]], ["rtl/byte_stage.sv"])

    def test_profiles_and_schema_dialects_do_not_contaminate_each_other(self):
        lean = self.project(capture=self.capture, scripts=["scripts"])
        full = self.project("full", capture=self.capture)
        original = specs(full)
        for version in protocol.VERSIONS:
            listed = specs(lean, version)
            modern = version in ("2025-11-25", "2025-06-18")
            self.assertEqual(listed.keys(), MANAGED | {"scripts", "origin", "trace_events"})
            self.assertEqual("outputSchema" in listed["snippet"], modern)
            self.assertEqual("title" in listed["trace_events"], modern)
            self.assertNotIn("also", listed["snippet"]["inputSchema"]["properties"])
            self.assertIn("windows", listed["snippet"]["inputSchema"]["properties"])
            self.assertNotIn("transaction_chain", protocol.encode(listed))
        self.assertEqual(specs(full), original)
        self.assertIn("also", original["snippet"]["inputSchema"]["properties"])
        self.assertIn("answer_review", original["transaction_chain"]["inputSchema"]["properties"])
        self.assertEqual(len(original), 22)
        self.assertLess(len(protocol.encode(specs(lean))), len(protocol.encode(original)) / 2)
        self.assertEqual(rpc(lean, "fault_trace")["error"]["code"], -32602)
        with self.assertRaises(ValueError):
            protocol.invoke(lean, "transaction_chain", {"answer_review": {}})
        self.assertEqual(self.ask(lean, "index_status")["state"], "empty")

    def test_disabled_fields_cannot_be_restored_by_argument_repair(self):
        p = self.project(groups=["transactions"], capture=self.capture)
        self.assertEqual(specs(p).keys(), MANAGED | {"trace_events"} | TRANSACTIONS)
        spec = specs(p)["transaction_chain"]
        self.assertNotIn("monitor", spec["title"])
        self.assertEqual(
            set(spec["inputSchema"]["properties"]),
            {"time", "slot", "segments", "cursor", "review", "claims"},
        )
        with patch("argument_repair.call", side_effect=AssertionError):
            for key in ("self_check", "answer_review", "monitor", "check", "clock_line"):
                result = rpc(p, "transaction_chain", **{key: {}})["result"]
                self.assertTrue(result["isError"])
                self.assertNotIn("structuredContent", result)
            bad = rpc(p, "snippet", file="x.sv", line=1, also=list(range(12)))["result"]
            self.assertTrue(bad["isError"])
            self.assertIn("windows", bad["content"][0]["text"])
        self.assertFalse(self.db.exists())
        self.assertIsNone(getattr(p.capture, "transaction_scan", None))

    def test_capture_formats_only_advertise_supported_views(self):
        for ext, text in ((".jsonl", '{"event":"W","ns":1,"x":0}\n'),
                          (".vcd", "$enddefinitions $end\n")):
            path = self.dir / ("run" + ext)
            path.write_text(text, encoding="utf8")
            p = self.project(capture=path)
            self.assertEqual(specs(p).keys(), MANAGED | {"trace_events"})
            trace = specs(p)["trace_events"]
            fields = trace["inputSchema"]["properties"]
            self.assertEqual("from_line" in fields, ext == ".jsonl")
            for field in ("timeline", "compact", "lines", "beats", "before_line"):
                self.assertNotIn(field, fields)
                self.assertTrue(rpc(p, "trace_events", **{field: True})["result"]["isError"])
            if ext == ".vcd":
                with self.assertRaisesRegex(ValueError, "JSONL"):
                    self.project(capture=path, groups=["verification"])
        text = self.project(capture=self.capture)
        for opts in ({"from_line": 9000}, {"from_line": 1, "tail": True}):
            error = rpc(text, "trace_events", **opts)["result"]
            self.assertTrue(error["isError"])
            self.assertNotIn("transaction_trace", protocol.encode(error))
        self.assertEqual(self.ask(text, "trace_events", from_line=2)["rows"][0]["line"], 2)

    def test_mapped_lookup_defers_the_ledger_and_preserves_continuation(self):
        upstream = self.project(capture=LOGS / "mapped.txt", event_map=LOGS / "fields.map")
        advertised = specs(upstream)
        self.assertNotIn("transaction_chain", advertised)
        self.assertIn("transaction_at", advertised)
        self.assertNotIn("timeline", advertised["trace_events"]["inputSchema"]["properties"])
        p = self.project(capture=LOGS / "chain.txt", chain_map=LOGS / "chain.map")
        catalog.index(p.args, profile=p.profile)
        overview = self.ask(p, "overview")
        self.assertNotIn("transaction_evidence", overview)
        self.assertEqual(overview["capture"]["chain_map"], "configured")
        self.assertIsNone(getattr(p.capture, "transaction_scan", None))
        lead = self.ask(p, "debug_start", symptom="读回错误")
        self.assertIsNone(getattr(p.capture, "transaction_scan", None))
        step = lead["capture"]["next_call"]
        with patch.object(evidence, "_MAX_LINES", 4):
            page = self.ask(p, step["name"], **step["arguments"])
        self.assertIn("next_call", page)
        follow = page["next_call"]
        self.assertTrue(follow["arguments"]["review"])
        self.assertNotIn("check", follow["arguments"])
        complete = self.ask(p, follow["name"], **follow["arguments"])
        self.assertIn("completeness", complete)
        self.assertNotIn("check=true", protocol.encode(complete))

    def test_scope_is_preserved_after_inline_mapping(self):
        p = self.project(capture=LOGS / "mapped.txt", chain_map=LOGS / "chain.map")
        catalog.index(p.args, profile=p.profile)
        mapped = self.ask(
            p, "transaction_trace", mapping=(LOGS / "fields.map").read_text(encoding="utf8")
        )
        self.assertEqual(mapped["status"], "observed")
        self.assertIn("time", mapped["chain_hint"])
        lead = self.ask(p, "debug_start", symptom="bad data")["capture"]
        self.assertNotIn("next_call", lead)
        self.assertIn("slot", lead["next"])
        point = dict(time="22", slot=2)
        hit = self.ask(p, "transaction_at", **point)
        self.assertEqual(hit["status"], "found")
        if "next_call" in hit:
            step = hit["next_call"]
            self.ask(p, step["name"], **step["arguments"])
        out = self.ask(p, "transaction_chain", review=True, **point)
        self.assertEqual(out["status"], "found")
        self.assertTrue(out["partial"])
        self.assertFalse(out["consume_observed"])

    def test_trace_budget_does_not_reserve_space_for_disabled_auto_report(self):
        rows = ["ns=%d SAMPLE text=%s" % (n, "x" * 260) for n in range(30)]
        self.capture.write_text("\n".join(rows) + "\n", encoding="ascii")
        p = self.project(capture=self.capture, chain_map=LOGS / "chain.map")
        out = self.ask(p, "trace_events", tail=True, limit=30)
        self.assertNotIn("transaction_evidence", out)
        self.assertFalse(out["truncated"])
        self.assertEqual([r["text"] for r in out["rows"]], rows)

    def test_byte_tail_and_jsonl_exclude_unsupported_line_operations_before_scans(self):
        with patch.object(evidence, "_MAX_BYTES", 20):
            p = self.project(capture=self.capture)
            opts = specs(p)["trace_events"]["inputSchema"]["properties"]
            self.assertIn("timeline", opts)
            for k, v in (("lines", [1]), ("beats", True), ("before_line", 2)):
                self.assertNotIn(k, opts)
                self.assertTrue(rpc(p, "trace_events", **{k: v})["result"]["isError"])
        path = self.dir / "sample.jsonl"
        path.write_text('{"ns":10,"event":"SAMPLE","sample":"pre","x":0}\n', encoding="ascii")
        p = self.project(groups=["verification"], capture=path)
        self.assertNotIn("clock_line", specs(p)["transaction_chain"]["inputSchema"]["properties"])
        self.assertTrue(rpc(p, "transaction_chain", clock_line=1)["result"]["isError"])
        self.assertIsNone(getattr(p.capture, "transaction_scan", None))

    def test_only_known_omissions_are_retried(self):
        rows = ["ns=%d E text=%s" % (n, "x" * 340) for n in range(1, 48)]
        self.capture.write_text("\n".join(rows) + "\n", encoding="ascii")
        p = self.project(capture=self.capture)
        out = self.ask(p, "trace_events", lines=list(range(1, 49)))
        self.assertEqual(out["missing_lines"], [48])
        self.assertTrue(out["truncated"])
        more = out["next_call"]
        self.assertEqual(more["arguments"], {"lines": out["omitted_lines"]})
        self.assertNotIn(48, out["omitted_lines"])
        extra = self.ask(p, more["name"], **more["arguments"])
        self.assertNotIn("next_call", extra)
        self.assertEqual([row["text"] for row in extra["rows"] + out["rows"]], rows)
        self.capture.write_text("changed\n", encoding="ascii")
        stale = self.ask(p, more["name"], **more["arguments"])
        self.assertEqual(stale["status"], "stale")
        self.assertNotIn("next_call", stale)

    def test_opt_in_fault_and_verification_and_budget(self):
        p = self.project(groups=["fault", "verification"], capture=self.capture)
        self.assertEqual(
            specs(p).keys(),
            MANAGED | TRANSACTIONS | {"fault_trace", "assertion_check", "trace_events"}
        )
        fields = specs(p)["transaction_chain"]["inputSchema"]["properties"]
        self.assertTrue({"self_check", "monitor", "check", "clock_line"} <= fields.keys())
        self.assertNotIn("answer_review", fields)
        p.call_budget = protocol.CallBudget(2, True)
        result = self.ask(p, "assertion_check", event="W", predicate="data == 4")
        self.assertEqual([row["line"] for row in result["counterexamples"]], [2])
        blocked = rpc(p, "transaction_chain", answer_review={"draft": "hidden"})["result"]
        self.assertTrue(blocked["isError"])
        self.assertNotIn("Use answer_review", protocol.encode(blocked))
        self.assertIn("Hard limit", protocol.encode(rpc(p, "trace_events")))

    def test_registration_is_explicit_and_never_executes_during_preview(self):
        args = ["--root", str(EXAMPLE), "--db", str(self.db), "--dry-run"]
        with patch("register_claude.subprocess.run", side_effect=AssertionError):
            for group, flags in (
                ("lean", ["--enable", "scripts", "--enable", "fault"]),
                ("full", ["--profile", "full"]),
            ):
                output = io.StringIO()
                with redirect_stdout(output):
                    register_claude.main(args + flags)
                command = shlex.split(output.getvalue().splitlines()[-1])
                self.assertEqual(command[command.index("--profile") + 1], group)
                self.assertEqual(command.count("--enable"), 2 if group == "lean" else 0)
            for flags in (["--enable", "transactions"], ["--enable", "verification"],
                          ["--profile", "full", "--enable", "fault"]):
                with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
                    register_claude.main(args + flags)
        self.assertFalse(self.db.exists())

    def test_no_specialist_imports_for_ordinary_logs(self):
        self.capture.write_text(
            "ns=1 WRITE scope=fifo clock=fast sample=pre valid=1 ready=1 wp=3 data=22\n"
            "ns=9 READ scope=fifo clock=slow sample=pre valid=1 ready=1 rp=3 data=22 empty=0\n",
            encoding="ascii",
        )
        script = """
import sys
sys.path.insert(0, '.')
from types import SimpleNamespace
from pathlib import Path
import protocol
reader = SimpleNamespace(call=True, db=Path(sys.argv[2]))
opts = SimpleNamespace(tool_profile='lean', capture=sys.argv[1])
protocol.attach_options(reader, opts)
tools = protocol.handle({'method': 'tools/list'}, reader)['tools']
assert len(tools) == 15
assert not {'answer_review', 'transaction_selfcheck', 'assertion_compile'} & sys.modules.keys()
result = protocol.invoke(reader, 'trace_events', {'timeline': True})
assert result['landmarks']['cdc_candidates'] == [{'write': 1, 'read': 2}], result
reports = {'chain_coverage', 'table_review', 'answer_numbers', 'answer_review', 'assertion_compile'}
assert not reports & sys.modules.keys(), reports & sys.modules.keys()
"""
        subprocess.run(
            [sys.executable, "-I", "-B", "-c", script, str(self.capture), str(self.db)],
            cwd=HOME, check=True, timeout=20,
        )
