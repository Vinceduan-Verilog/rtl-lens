"""End-to-end checks for process-local, lossless continuation and evidence pages."""

from contextlib import closing
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import evidence
from evidence import Source
from mcp_bench import Stdio
import protocol
import transaction_scan
from transaction_trace import trace

HOME = Path(__file__).resolve().parents[1]
EXAMPLE = HOME / "dev" / "ownership"
ROWS = (EXAMPLE / "transactions.txt").read_text(encoding="utf8")
REQUEST = "ns=1 ACCEPT id=4 slot=2 stream=0\n"
EARLY = "ns=2 REPLAY slot=2 stream=0 data=0x21\n"
CLOSE = "ns=3 RETIRE slot=2 stream=0\n"
RETURN = "ns=4 RETURN id=4 data=0x55\n"


def more(cap, state, **options):
    args = state["next_call"]["arguments"].copy()
    args.update(options)
    return trace(cap, **args)


class TransactionScanTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.path = self.root / "capture.log"

    def make(self, text=ROWS):
        self.path.write_bytes(text if isinstance(text, bytes) else text.encode("utf8"))
        return Source(self.path)

    def test_each_line_boundary_preserves_same_edges_and_live_requests(self):
        text = ROWS.replace("\n", "\r\n").rstrip()
        expected = trace(self.make(text), limit=6)
        for window in (1, 2, 3, 4, 5, 7, 8, 9, 12, 14):
            with self.subTest(window=window), patch.object(evidence, "_MAX_LINES", window):
                cap = self.make(text)
                out = trace(cap, limit=6)
                while out["scan"]["resumable"]:
                    self.assertTrue(out["partial"])
                    self.assertFalse(out["scan"]["complete"])
                    self.assertEqual(trace(cap)["scan"]["lines"], out["scan"]["lines"])
                    out = more(cap, out)
                for key in (
                    "through",
                    "examples",
                    "counts",
                    "channels",
                    "issues",
                    "samples",
                    "status",
                ):
                    self.assertEqual(out[key], expected[key])
                self.assertEqual(out["witness"]["timeline"], expected["witness"]["timeline"])
                self.assertEqual(out["scan"]["bytes"], len(text))
                self.assertEqual(out["scan"]["lines"], 15)

    def test_delayed_confirmation_and_retry(self):
        cap = self.make(REQUEST + EARLY + CLOSE + "note\n\n" + RETURN)
        with patch.object(evidence, "_MAX_LINES", 1):
            prefix = trace(cap, segments=3)
            self.assertEqual(prefix["counts"]["replay_unconfirmed"], 1)
            self.assertEqual(prefix["counts"]["replay_early"], 0)
            self.assertEqual(prefix["scan"]["buffered_time"], "3")
            blank = more(cap, prefix, segments=2)
            self.assertEqual(blank["through"], "2")
            retry = more(cap, prefix, segments=1)
            self.assertTrue(retry["scan"]["cache_hit"])
            self.assertEqual(retry["scan"]["segments"], 5)
            self.assertEqual(
                blank["next_call"]["arguments"]["cursor"], retry["next_call"]["arguments"]["cursor"]
            )
            out = more(cap, blank)
            self.assertTrue(out["scan"]["complete"])
            self.assertEqual(out["counts"]["replay_early"], 1)
            self.assertEqual(out["counts"]["replay_unconfirmed"], 0)
            self.assertEqual(out["examples"]["replay_early"][0]["owner"]["retire"]["time"], "3")
            self.assertNotIn("return", prefix["examples"]["replay_unconfirmed"][0])
            self.assertTrue(more(cap, blank)["scan"]["cache_hit"])
            with self.assertRaises(ValueError):
                more(cap, prefix)

    def test_never_commit_half_an_edge(self):
        text = REQUEST + EARLY + RETURN.replace("ns=4", "ns=2.0") + CLOSE
        with patch.object(evidence, "_MAX_LINES", 2):
            cap = self.make(text)
            p = trace(cap)
            self.assertEqual(p["through"], "1")
            self.assertEqual(p["counts"]["replay_unconfirmed"], 0)
            final = more(cap, p)
            self.assertEqual(final["counts"]["replay_same_edge"], 1)
            self.assertEqual(final["counts"]["replay_early"], 0)

    def test_json_windows_with_inline_mapping(self):
        self.path = self.root / "capture.jsonl"
        cap = self.make(
            '{"ns":1,"event":"AR","tag":2}\n{"ns":2,"event":"USE"}\n{"ns":3,"event":"R","rid":2}'
        )
        rules = "AR accept slot=0 stream=1 id=tag; USE replay stream=1 slot=0; R return id=rid"
        with patch.object(evidence, "_MAX_LINES", 1):
            p = trace(cap, mapping=rules, slot=0, category="replay_early", limit=4)
            final = more(cap, p, segments=2)
            self.assertEqual(final["mapping"], "inline")
            self.assertEqual(final["slot"], 0)
            self.assertEqual(final["examples"]["replay_early"][0]["line"], 2)
            self.assertTrue(trace(cap, mapping=rules, slot=0)["scan"]["cache_hit"])
            self.assertFalse(trace(cap, mapping=rules, slot=1)["scan"]["cache_hit"])
            with self.assertRaises(ValueError):
                more(cap, p)
            self.assertFalse(trace(cap)["scan"]["cache_hit"])

    def test_malformed_suffix_never_confirms_an_earlier_replay(self):
        for bad in (
            b"\xff",
            b"ns=3 RETURN id=X",
            b"ps=4 RETURN id=4",
            b"ns=0 RESET",
            b"abc" * 2800,
        ):
            with self.subTest(bad=bad[:30]), patch.object(evidence, "_MAX_LINES", 3):
                cap = self.make((REQUEST + EARLY + CLOSE).encode() + bad + b"\n" + RETURN.encode())
                out = more(cap, trace(cap))
                self.assertEqual(out["counts"]["replay_early"], 0)
                self.assertTrue(out["partial"])
                self.assertFalse(out["scan"]["resumable"])
                self.assertFalse(out["scan"]["complete"])
                self.assertNotIn("next_call", out)
                self.assertTrue(trace(cap)["scan"]["cache_hit"])

    def test_issues_are_independent_of_scan_completion(self):
        cap = self.make("ns=1 PICK slot=2 busy=x\nns=2 RESET")
        with patch.object(evidence, "_MAX_LINES", 1):
            out = trace(cap, segments=8)
            self.assertTrue(out["partial"])
            self.assertTrue(out["scan"]["complete"])
            self.assertNotIn("next_call", out)

    def test_staleness_at_resume_and_after_final_cache_hit(self):
        for size in (2, 30):
            with patch.object(evidence, "_MAX_LINES", size):
                cap = self.make()
                p = trace(cap)
                self.path.write_bytes(b"ns=0 RESET")
                stale = more(cap, p) if "next_call" in p else trace(cap)
                self.assertEqual(stale["status"], "stale")
                self.assertEqual(stale["examples"], {})
                self.assertIsNone(cap.transaction_scan)
        cap = self.make()
        trace(cap)
        self.path.write_bytes(b"")
        raw = transaction_scan.events(cap, 1)
        self.assertEqual(raw["status"], "stale")
        self.assertEqual(raw["rows"], [])
        self.assertIsNone(cap.transaction_scan)

    def test_cursors_are_bound_to_capture_and_one_view(self):
        cap = self.make()
        with patch.object(evidence, "_MAX_LINES", 1):
            first = trace(cap)
            for changes in (
                dict(slot=1),
                dict(mapping="X reset"),
                dict(category="pick_risk"),
                dict(segments=0),
                dict(segments=9),
                dict(cursor=""),
                dict(cursor="absent"),
            ):
                with self.assertRaises(ValueError):
                    more(cap, first, **changes)
            with self.assertRaises(ValueError):
                more(Source(self.path), first)
            with self.assertRaises(ValueError):
                protocol.invoke(
                    SimpleNamespace(capture=cap),
                    "transaction_trace",
                    dict(first["next_call"]["arguments"], limit=1),
                )
            second = trace(cap, mapping="X reset")
            self.assertFalse(second["scan"]["cache_hit"])
            with self.assertRaises(ValueError):
                more(cap, first)

    def test_deep_paging_keeps_prefix_and_latest_block(self):
        text = "".join(f"ns={i} ACCEPT id=1 slot=2 stream=0\n" for i in range(25))
        with patch.object(transaction_scan, "_RETAIN", 8):
            cap = self.make(text)
            out = trace(cap)
            self.assertEqual(out["counts"]["overlap"], 24)

            def page(offset, hit):
                p = trace(cap, category="overlap", offset=offset, limit=4)
                self.assertEqual(p["scan"]["cache_hit"], hit)
                rows = p["examples"].get("overlap", [])
                self.assertEqual(
                    [r["line"] for r in rows], list(range(offset + 2, min(offset + 6, 26)))
                )
                return p

            page(0, True)
            page(4, True)
            page(6, False)
            page(10, True)
            page(14, False)
            page(40, True)
            page(0, True)
            self.assertTrue(trace(cap)["scan"]["cache_hit"])

    def test_dense_edge_starts_at_the_evidence_row_even_on_a_short_log(self):
        cap = self.make(REQUEST + "ns=2 IDLE\n" * 30 + EARLY + RETURN)
        nxt = trace(cap)["witness"]["next_call"]
        ctx = protocol.invoke(SimpleNamespace(capture=cap), nxt["name"], nxt["arguments"])
        self.assertEqual(ctx["rows"][0]["line"], 32)
        self.assertEqual(ctx["rows"][0]["text"], EARLY.strip())

    def test_page_budget_does_not_depend_on_cache_hit_flag(self):
        cap = self.make("".join(f"ns={i} ACCEPT id={i} slot=2 stream={i}\n" for i in range(30)))
        cold = trace(cap, limit=6)
        warm = trace(cap, limit=6)
        self.assertTrue(warm["scan"].pop("cache_hit"))
        self.assertFalse(cold["scan"].pop("cache_hit"))
        self.assertEqual(cold, warm)

    def test_view_selected_midway_follows_its_own_cursor(self):
        text = "".join(f"ns={i} ACCEPT id={i} slot=2 stream={i}\n" for i in range(5))
        with patch.object(evidence, "_MAX_LINES", 3):
            cap = self.make(text)
            first = trace(cap)
            page = trace(cap, category="overlap", offset=1, limit=2)
            self.assertTrue(page["scan"]["cache_hit"])
            self.assertNotEqual(first["next_call"], page["next_call"])
            final = more(cap, page)
            self.assertEqual([e["line"] for e in final["examples"]["overlap"]], [3, 4])
            self.assertEqual(final["next_offset"], 3)
            self.assertEqual(more(cap, page)["examples"], final["examples"])
            with self.assertRaises(ValueError):
                more(cap, first)

    def test_anchored_context_and_assertion_keep_absolute_positions(self):
        cap = self.make(
            REQUEST + EARLY + CLOSE + RETURN + "ns=5 REPLAY slot=2 stream=0 data=0x55\n"
        )
        reader = SimpleNamespace(capture=cap)
        call = lambda name, **options: protocol.invoke(reader, name, options)
        with self.assertRaises(ValueError):
            call("trace_events", from_line=2)
        with patch.object(evidence, "_MAX_LINES", 3):
            prefix = trace(cap)
            with self.assertRaises(ValueError):
                call("trace_events", from_line=4)
            full = more(cap, prefix)
            args = full["witness"]["next_call"]["arguments"]
            rows = call("trace_events", **args)["rows"]
            self.assertEqual([r["line"] for r in rows], [2, 3, 4])
            self.assertEqual(rows[0]["byte"], len(REQUEST))
            with self.assertRaises(ValueError):
                call("trace_events", from_line=2, tail=True)
            raw = call("trace_events", from_line=2, limit=1)
            self.assertTrue(raw["truncated"])
            self.assertTrue(raw["partial"])
            self.assertEqual(raw["matched"], 2)
        result = call("assertion_check", event="REPLAY", predicate="data == 0x55", from_line=2)
        self.assertEqual(result["counts"]["passed"], 1)
        self.assertEqual(result["counts"]["failed"], 1)
        self.assertEqual(result["counterexamples"][0]["line"], 2)
        self.assertEqual(result["from_line"], 2)

    def test_cli_all_and_real_stdio(self):
        self.make("note\n" * 120000 + REQUEST + EARLY + CLOSE + RETURN)
        (self.root / "demo.sv").write_text("module demo; endmodule\n", encoding="utf8")
        cmd = [sys.executable, "-IB", str(HOME / "lens.py")]
        db = ["--db", str(self.root / "demo.db")]
        cap = ["--capture", str(self.path)]
        subprocess.check_output(cmd + ["index", "--root", str(self.root)] + db)

        def query(*args):
            return json.loads(
                subprocess.check_output(cmd + ["query"] + db + cap + list(args) + ["--json"])
            )

        p = query("transaction_trace")
        self.assertFalse(p["scan"]["resumable"])
        self.assertTrue(p["partial"])
        self.assertNotIn("next_call", p)
        all_rows = query("--scan-all", "transaction_trace")
        self.assertEqual(all_rows["counts"]["replay_early"], 1)
        self.assertEqual(
            query("--scan-all", "trace_events", "from_line=120002")["rows"][0]["line"], 120002
        )
        with closing(Stdio(cmd + ["serve"] + db + cap, subprocess.DEVNULL)) as cli:
            cli.rpc("initialize", {"protocolVersion": "2025-11-25"})
            cli.rpc("notifications/initialized", {}, notify=True)
            p = cli.call("transaction_trace")
            self.assertTrue(p["scan"]["resumable"])
            nxt = p["next_call"]
            out = cli.call(nxt["name"], **nxt["arguments"])
            self.assertEqual(out["counts"], all_rows["counts"])
            self.assertEqual(out["witness"], all_rows["witness"])
            self.assertTrue(cli.call("transaction_trace")["scan"]["cache_hit"])
            self.assertTrue(cli.call("transaction_trace", **nxt["arguments"])["scan"]["cache_hit"])
            c = out["witness"]["next_call"]
            self.assertEqual(cli.call(c["name"], **c["arguments"])["rows"][0]["time"], "2")
