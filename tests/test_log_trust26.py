"""Capture confidence is separate from EOF, continuity and raw input counts."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import evidence
import protocol
from sample_check import check
from snapshot_codec import dumps, loads
from transaction_guidance import attach_evidence
from transaction_trace import trace


ACCEPT = "ns=1 ACCEPT id=4 slot=2 stream=0\n"
RETURN = "ns=2 RETURN id=4 data=0xdeadbeef\n"
REPLAY = "ns=3 REPLAY stream=0 slot=2 data=0xdead"
PREFIX = ACCEPT + RETURN


class LogTrustTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.path = self.root / "sim.log"

    def capture(self, text, suffix=".log"):
        self.path = self.path.with_suffix(suffix)
        self.path.write_bytes(text.encode("utf8"))
        return evidence.Source(self.path)

    def open(self, store=False):
        self.reader = SimpleNamespace()
        directory = self.root / "state" if store else None
        protocol.attach(self.reader, self.path, snapshot_dir=directory)
        return self.reader.capture

    def ask(self, tool, **args):
        out = protocol.invoke(self.reader, tool, args)
        self.assertLessEqual(len(protocol.encode(out).encode("utf8")), protocol.MAX_BYTES)
        return out

    def test_complete_scan_does_not_certify_provisional_mismatch(self):
        cap = self.capture(PREFIX + REPLAY)
        self.open()
        raw = self.ask("trace_events", terms="REPLAY")
        tail = {"line": 3, "byte": len(PREFIX), "time": "3"}
        self.assertEqual(raw["confidence"]["unterminated"], tail)
        self.assertTrue(raw["rows"][0]["unterminated"])
        self.assertTrue(raw["warnings"])
        out = self.ask("transaction_trace")
        self.assertTrue(out["scan"]["complete"])
        self.assertFalse(out["scan"]["resumable"])
        self.assertEqual(out["scan"]["confidence"], raw["confidence"])
        self.assertTrue(out["partial"])
        self.assertEqual(out["status"], "partial")
        self.assertEqual(out["counts"]["replay_mismatch"], 1)
        self.assertEqual(out["through"], "3")
        out["scan"]["confidence"].clear()
        self.assertIn("confidence", self.ask("transaction_trace")["scan"])
        self.assertEqual(check(cap, "REPLAY", "data==0xdead")["status"], "inconclusive")
        sample = self.ask("assertion_check", event="REPLAY", predicate="data==1", from_line=3)
        self.assertEqual(sample["status"], "inconclusive")
        self.assertEqual(sample["counts"]["failed"], 0)
        self.assertEqual(sample["counts"]["unknown"], 1)
        self.assertEqual(sample["confidence"], raw["confidence"])

    def test_filtered_check_preserves_earlier_violation(self):
        cap = self.capture("ns=1 ISSUE ok=0\nns=2 ISSUE ok=0")
        out = check(cap, "ISSUE", "ok")
        self.assertEqual(out["status"], "violated")
        self.assertEqual(out["counts"]["failed"], 1)
        self.assertEqual(out["counts"]["unknown"], 1)
        self.assertTrue(out["partial"])
        self.assertEqual(check(cap, "ISSUE", "ok", when="ok")["status"], "inconclusive")
        self.assertEqual(check(cap, "ISSUE", "ok==0", end="1")["status"], "holds_on_samples")

    def test_valid_final_data_stays_readable(self):
        for ending in ("\n", "\r\n", "", "\r", "\n  "):
            with self.subTest(ending=ending):
                src = self.capture(PREFIX + REPLAY + "beef" + ending)
                raw = src.query()
                uncertain = ending in ("", "\r")
                self.assertEqual("confidence" in raw, uncertain)
                self.assertEqual(raw["rows"][-1]["text"], REPLAY + "beef")
                out = trace(src)
                self.assertTrue(out["scan"]["complete"])
                self.assertEqual(out["partial"], uncertain)
                self.assertEqual(out["counts"]["replay"], 1)
                self.assertEqual(out["counts"]["replay_mismatch"], 0)

    def test_whole_json_object_is_self_delimiting(self):
        src = self.capture('{"ns":1,"event":"RESET"}', ".jsonl")
        self.assertNotIn("confidence", src.query())
        self.assertFalse(trace(src)["partial"])
        bad = self.capture('{"ns":1,"event":"RESET"', ".ndjson")
        self.assertTrue(bad.query()["partial"])
        self.assertFalse(trace(bad)["scan"]["complete"])
        vcd = self.capture("$enddefinitions $end\n#1", ".vcd")
        self.assertNotIn("confidence", vcd.query())

    def test_jsonl_scientific_times_are_exact_through_cold_readback(self):
        text = (
            '{"event":"RESET","ns":0}\n'
            '{"event":"ACCEPT","ns":1e-9,"id":4,"slot":2,"stream":0}\n'
            '{"event":"RETURN","ns":"2E-09 ns","id":4,"data":3}\n'
            '{"event":"REPLAY","ns":20.0e-10,"slot":2,"stream":0,"data":3}\n'
            '{"event":"RETIRE","ns":1.25E+1,"slot":2,"stream":0}'
        )
        self.capture(text, ".jsonl")
        for cold in (False, True):
            self.open(store=True)
            out = self.ask("transaction_trace")
            self.assertTrue(out["scan"]["complete"])
            self.assertEqual(out["scan"]["snapshot"]["restored"], cold)
            self.assertFalse(out["partial"])
            self.assertEqual(out["through"], "12.5")
            self.assertEqual(out["counts"]["replay_same_edge"], 1)
            rows = self.ask("trace_events", from_line=2, start="0.000000001", end="0.000000002")
            self.assertEqual(rows["time_unit"], "ns")
            self.assertEqual([r["time"] for r in rows["rows"]], ["0.000000001", "0.000000002", "0.000000002"])
            self.assertIn("1e-9", rows["rows"][0]["text"])

    def test_jsonl_time_boundaries_and_conflicting_labels(self):
        for raw, expected in (
            ("1e-18", "0." + "0" * 17 + "1"),
            ("1E31", "1" + "0" * 31),
            ("12345678901234567890123456789.123456789e1", "123456789012345678901234567891.23456789"),
            ("1e32", ""), ("1e-19", ""), ("1e999999999", ""), ("-1e-9", ""),
            ('"1e-9ps"', ""), ('1e-9,"time":2e-9', ""),
        ):
            with self.subTest(raw=raw):
                src = self.capture('{"ns":' + raw + ',"event":"RESET"}', ".jsonl")
                query = src.query()
                self.assertEqual(query["rows"][0]["time"], expected)
                self.assertEqual(query["partial"], not expected)
                self.assertEqual(trace(src)["scan"]["complete"], bool(expected))

    def test_jsonl_signal_floats_do_not_become_bits_or_ids(self):
        for field in ("data", "last", "id"):
            fields = dict(time=12.5, event="RETURN", id=1, data=1, last=1)
            fields[field] = 1.0
            text = (
                '{"time":1,"event":"ACCEPT","id":1,"slot":0,"stream":0}\n'
                + json.dumps(fields) + '\n{"time":13,"event":"RESET"}\n'
            )
            src = self.capture(text, ".jsonl")
            self.assertEqual(src.query()["rows"][1]["time"], "12.5")
            self.assertEqual(check(src, "RETURN", field + "==1")["status"], "inconclusive")
            out = trace(src)
            self.assertTrue(out["partial"])
            if field == "data":
                self.assertTrue(out["scan"]["complete"])
                self.assertEqual(out["counts"]["reset"], 1)
                self.assertEqual(out["unknown"]["data"], 1)
            else:
                self.assertFalse(out["scan"]["complete"])
                self.assertIn("unknown " + field, str(out["warnings"]))

    def test_utf8_tail_and_true_eof_only(self):
        head = "消息\n" * 50
        src = self.capture(head + REPLAY)
        with patch.object(evidence, "_MAX_BYTES", len(REPLAY) + 2):
            self.assertNotIn("confidence", src.query())
            out = src.query(tail=True)
            self.assertEqual(
                out["confidence"]["unterminated"],
                {"line": None, "byte": len(head.encode()), "time": "3"},
            )
        with patch.object(evidence, "_MAX_LINES", 1):
            log = self.capture(PREFIX + REPLAY)
            self.assertNotIn("confidence", log.query())
            self.assertEqual(log.query(tail=True)["confidence"]["unterminated"]["line"], 3)
            tmp = trace(log)
            while tmp["scan"]["resumable"]:
                self.assertNotIn("confidence", tmp["scan"])
                tmp = trace(log, **tmp["next_call"]["arguments"])
            self.assertEqual(tmp["scan"]["confidence"]["unterminated"]["line"], 3)

    def test_weak_source_and_explicit_override(self):
        for key in ("t", "ts", "s"):
            for suffix in (".log", ".ndjson"):
                with self.subTest(key=key, suffix=suffix):
                    if suffix == ".log":
                        text = f"{key}=4 RESET\n{key}=2 RESET\n"
                        explicit = f"{key}=5 ns=1 RESET\nt=2ns RESET\n"
                    else:
                        text = f'{{"{key}":4,"event":"RESET"}}\n{{"{key}":2,"event":"RESET"}}'
                        explicit = f'{{"{key}":5,"ns":1,"event":"RESET"}}'
                    cap = self.capture(text, suffix)
                    raw = cap.query()
                    self.assertEqual(raw["confidence"]["weak_time_fields"], [key])
                    self.assertEqual(raw["rows"][0]["weak_time_field"], key)
                    self.assertEqual(raw["time_unit"], "s" if key == "s" else "")
                    out = trace(cap)
                    self.assertTrue(out["partial"])
                    self.assertIn("Out-of-order", str(out["warnings"]))
                    self.assertIn("bare " + key, str(out["warnings"]))
                    strong = self.capture(explicit, suffix)
                    self.assertNotIn("confidence", strong.query())
                    self.assertFalse(trace(strong)["partial"])

    def test_reset_suppression_is_order_independent_and_never_bridges(self):
        reset = "ns=1 RESET\n"
        for start in (reset + ACCEPT, ACCEPT + reset):
            cap = self.capture(start + "ns=1 FLUSH\nns=2 RETIRE slot=2 stream=0\n")
            out = trace(cap, limit=6)
            self.assertTrue(out["scan"]["complete"])
            self.assertTrue(out["partial"])
            self.assertEqual(out["channels"]["accept"], 1)
            self.assertEqual(out["counts"]["accept"], 0)
            self.assertEqual(out["counts"]["flush"], 0)
            self.assertEqual(out["counts"]["reset"], 1)
            self.assertEqual(out["issues"]["reset_suppressed_accept"], 1)
            self.assertEqual(out["issues"]["reset_suppressed_flush"], 1)
            self.assertEqual(out["issues"]["retire_unmatched"], 1)
            self.assertEqual(out["issue_examples"][0]["kind"], "accept")
            self.assertEqual(out["issue_examples"][0]["line"], 1 if start == ACCEPT + reset else 2)
            restored = loads(dumps(cap.transaction_scan))
            self.assertEqual(dict(restored.stream.ledger.issues), out["issues"])
        both = trace(self.capture(reset + reset))
        self.assertFalse(both["issues"])
        self.assertEqual(both["counts"]["reset"], 1)

    def test_same_edge_split_and_cold_resume(self):
        self.capture("t=1 RESET\n" + ACCEPT.replace("ns=", "ts=") + "t=2 RESET")
        with patch.object(evidence, "_MAX_LINES", 1):
            self.open(store=True)
            first = self.ask("transaction_trace")
            self.assertNotIn("unterminated", first["scan"]["confidence"])
            self.open(store=True)
            second = self.ask("transaction_trace")
            self.assertTrue(second["scan"]["snapshot"]["restored"])
            for _ in range(2):
                second = self.ask("transaction_trace", **second["next_call"]["arguments"])
            self.assertTrue(second["scan"]["complete"])
            self.assertEqual(second["issues"], {"reset_suppressed_accept": 1})
            self.assertEqual(second["scan"]["confidence"]["weak_time_fields"], ["t", "ts"])
            self.assertIn("unterminated", second["scan"]["confidence"])
            self.open(store=True)
            restored = self.ask("transaction_trace")
            self.assertTrue(restored["scan"]["snapshot"]["restored"])
            self.assertEqual(restored["scan"]["confidence"], second["scan"]["confidence"])
            for key in ("status", "warnings", "issues", "counts", "through"):
                self.assertEqual(restored[key], second[key])

    def test_malformed_confidence_rejected(self):
        cap = self.capture(PREFIX + REPLAY)
        trace(cap)
        rows = dumps(cap.transaction_scan).splitlines(keepends=True)
        header = json.loads(rows[0])
        for value in (
            {"weak_time_fields": ["ns"]},
            {"weak_time_fields": ["t", "t"]},
            {"unterminated": {"line": 2, "byte": len(PREFIX)}},
            {"unterminated": {"line": 3, "byte": True}},
            {"unterminated": {"line": 3, "byte": 0}},
            {"unterminated": {"line": 3, "byte": len(PREFIX), "time": "invalid"}},
            {"extra": "untrusted"},
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                header[3][-1] = value
                rows[0] = json.dumps(header).encode() + b"\n"
                loads(b"".join(rows))

    def test_tail_claim_is_unknown_earlier_claim_survives(self):
        self.capture(PREFIX + REPLAY)
        self.open(store=True)
        self.assertTrue(self.ask("transaction_at", time="3")["partial"])
        claims = dict(replay_data="0xdead", return_data="0xdeadbeef")
        for _ in range(2):
            out = self.ask("transaction_chain", claims=claims)
            self.assertTrue(out["partial"])
            self.assertTrue(out["timeline"][-1]["provisional"])
            proof = out["proof"]
            self.assertEqual(proof["claims"]["replay_data"]["status"], "unknown")
            self.assertEqual(proof["claims"]["return_data"]["status"], "supported")
            self.assertIsNone(proof["links"]["matches_return"])
            audit = self.ask("transaction_chain", check=True)
            self.assertEqual(audit["status"], "inconclusive")
            self.assertTrue(audit["assertions"]["rules"]["replay_data"]["provisional"])
            self.open(store=True)

    def test_tail_as_delayed_confirmation(self):
        self.capture(ACCEPT + REPLAY.replace("ns=3", "ns=2") + "\nns=3 RETURN id=4 data=0x0")
        self.open()
        out = self.ask("transaction_chain", check=True)
        self.assertTrue(out["partial"])
        self.assertEqual(out["status"], "inconclusive")
        self.assertTrue(out["assertions"]["rules"]["replay_after_return"]["provisional"])
        view = self.ask("transaction_trace")
        self.assertTrue(view["witness"]["provisional"])
        self.assertTrue(view["examples"]["replay_early"][0]["provisional"])
        focused = self.ask("transaction_at", time="3")
        self.assertTrue(focused["witness"]["provisional"])
        self.assertTrue(focused["candidates"][0]["provisional"])

    def test_untimed_fragment_can_hide_a_simultaneous_retirement(self):
        head = ACCEPT + "ns=2 PICK slot=2 busy=0\n"
        for fragment in ("n", "ns", "ignored\nn", "ns=2 X"):
            with self.subTest(fragment=fragment):
                self.capture(head + fragment)
                self.open(store=True)
                for cold in (False, True):
                    out = self.ask("transaction_chain", check=True)
                    self.assertEqual(out["status"], "inconclusive")
                    rule = out["assertions"]["rules"]["pick_free"]
                    self.assertTrue(rule["provisional"])
                    self.assertEqual(rule["provisional_violations"], 1)
                    if cold:
                        self.assertTrue(out["scan"]["snapshot"]["restored"])
                    tail = out["scan"]["confidence"]["unterminated"]
                    if fragment.startswith("ns=2"):
                        self.assertEqual(tail["time"], "2")
                        self.assertNotIn("possible_time", tail)
                    else:
                        self.assertNotIn("time", tail)
                        self.assertEqual(tail["possible_time"], "2")
                    self.open(store=True)
        self.capture(head + "ns=2 RETIRE stream=0 slot=2\n")
        self.open()
        clean = self.ask("transaction_chain", check=True)
        self.assertEqual(clean["assertions"]["rules"]["pick_free"]["violations"], 0)

    def test_untimed_fragment_keeps_confirmed_earlier_edge_across_restart(self):
        head = ACCEPT + "ns=2 PICK slot=2 busy=0\n"
        for later in ("", "ns=3 X\n", "ns=3 ACCEPT id=1 slot=4 stream=3\n"):
            with self.subTest(later=later), patch.object(evidence, "_MAX_LINES", 1):
                self.capture(head + later + "n")
                self.open(store=True)
                for _ in range(2 + int(bool(later))):
                    out = self.ask("transaction_trace")
                    if out["scan"]["cache_hit"]:
                        out = self.ask("transaction_trace", **out["next_call"]["arguments"])
                    self.assertTrue(out["scan"]["resumable"])
                    self.open(store=True)
                prior = self.ask("transaction_trace")
                resumed = self.ask("transaction_trace", **prior["next_call"]["arguments"])
                self.assertTrue(resumed["scan"]["complete"])
                self.open(store=True)
                out = self.ask("transaction_chain", check=True)
                self.assertTrue(out["scan"]["snapshot"]["restored"])
                rule = out["assertions"]["rules"]["pick_free"]
                self.assertEqual(out["status"], "violated" if later else "inconclusive")
                self.assertEqual(bool(rule.get("provisional")), not later)

    def test_untimed_fragment_limits_only_evidence_from_affected_timestamp(self):
        self.capture(PREFIX + REPLAY + "\nn")
        self.open()
        result = self.ask(
            "transaction_chain", claims={"replay_data": "0xdead", "return_data": "0xdeadbeef"}
        )
        claims = result["proof"]["claims"]
        self.assertEqual(claims["replay_data"]["status"], "unknown")
        self.assertEqual(claims["return_data"]["status"], "supported")
        self.assertTrue(result["timeline"][-1]["provisional"])
        focused = self.ask("transaction_at", time="3")
        self.assertTrue(focused["candidates"][0]["provisional"])
        self.capture(ACCEPT + REPLAY.replace("ns=3", "ns=2") + "\nns=3 RETURN id=4 data=0x0\nn")
        self.open()
        out = self.ask("transaction_chain", check=True)
        self.assertEqual(out["status"], "inconclusive")
        self.assertTrue(out["assertions"]["rules"]["replay_after_return"]["provisional"])
        self.assertTrue(self.ask("transaction_trace")["witness"]["provisional"])

    def test_missing_time_snapshot_cannot_drop_or_invent_uncertainty(self):
        cap = self.capture(PREFIX + REPLAY + "\nn")
        trace(cap)
        rows = dumps(cap.transaction_scan).splitlines(keepends=True)
        for edit in ({}, {"possible_time": "2"}, {"possible_time": "3", "time": "3"}):
            header = json.loads(rows[0])
            tail = header[3][-1]["unterminated"]
            tail.pop("possible_time")
            tail.update(edit)
            with self.assertRaises(ValueError):
                loads(json.dumps(header).encode() + b"\n" + b"".join(rows[1:]))

    def test_automatic_packets_keep_confidence_and_skip_provisional_links(self):
        demo = Path(__file__).resolve().parents[1] / "dev" / "ownership"
        source = (demo / "chain.txt").read_text(encoding="utf8")
        for text, role in (
            (PREFIX + REPLAY, "replay"),
            ("\n".join(source.splitlines()[:16]), "consume"),
            (source.replace("ns=", "ts="), None),
        ):
            with self.subTest(role=role):
                self.capture(text)
                self.reader = SimpleNamespace()
                protocol.attach(self.reader, self.path, chain_map=demo / "chain.map")
                for budget in (14500, 4400, 640):
                    auto = attach_evidence(self.reader.capture, "overview", {}, {}, budget)
                    self.assertLessEqual(len(protocol.encode(auto).encode()), budget)
                    packet = auto["transaction_evidence"]
                    if not role:
                        self.assertFalse(packet["partial"])
                        self.assertEqual(packet["confidence"]["weak_time_fields"], ["ts"])
                        continue
                    self.assertTrue(packet["partial"])
                    self.assertIn("unterminated", packet["confidence"])
                    if "steps" in packet:
                        self.assertTrue(packet["steps"][-1]["provisional"])
                    if budget == 14500:
                        selected = packet["path"]["selected"]
                        self.assertIn(role + " | provisional", str(selected))
                        self.assertFalse(packet["consume_observed"])
                        if role == "replay":
                            self.assertNotIn("matches_return=False", str(selected))
                            self.assertNotIn("replay", packet["ownership_lifecycle"])
                            self.assertIsNone(packet["links"]["matches_return"])

    def test_self_check_rejects_unsupported_termination(self):
        self.capture("ns=1 ISSUE clock=a id=1\nns=2 TAKE clock=a id=1\nns=3 DONE clock=a id=1")
        self.open()
        steps = [
            dict(line=1, event="ISSUE", role="source", time=1, fields={"id": 1}),
            dict(line=2, event="TAKE", role="consume", time=2, fields={"id": 1}),
            dict(line=3, event="DONE", role="terminal", time=3, fields={"id": 3}),
        ]
        out = self.ask("transaction_chain", self_check=steps)
        self.assertEqual(out["status"], "inconclusive")
        self.assertIn("newline", str(out["issues"]))

    def test_large_response_keeps_limits_and_quality_flags(self):
        text = "".join(
            f"t={n} ACCEPT id={n} slot=0 stream={n}\n"
            f"t={n + 1} REPLAY slot=0 stream={n} data=0x{'f' * 64}\n"
            f"t={n + 2} RETURN id={n} data=0x{'e' * 64}\n"
            for n in range(1, 300, 3)
        )
        self.capture(text.rstrip())
        self.open()
        for tool, args in (
            ("transaction_trace", {"limit": 6}),
            ("transaction_at", {"time": "300", "limit": 6}),
            ("transaction_chain", {"review": True}),
            ("transaction_chain", {"check": True}),
            ("transaction_chain", {}),
        ):
            with self.subTest(tool=tool, args=args):
                out = self.ask(tool, **args)
                self.assertTrue(out["partial"])
                self.assertEqual(out["scan"]["confidence"]["unterminated"]["line"], 300)

    def test_weak_time_does_not_shadow_unit_conflicts(self):
        cap = self.capture("s=2ns RESET\n")
        self.assertTrue(cap.query()["partial"])
        self.assertFalse(trace(cap)["scan"]["complete"])

    def test_weak_time_is_an_advisory_even_with_bounds(self):
        src = self.capture("t=2 ISSUE ok=1\n")
        out = check(src, "ISSUE", "ok", start="1")
        self.assertEqual(out["status"], "holds_on_samples")
        self.assertEqual(out["confidence"]["weak_time_fields"], ["t"])
        self.assertIn("bare t", str(out["warnings"]))
        demo = Path(__file__).resolve().parents[1] / "dev" / "ownership"
        for key in ("t", "ts", "s"):
            self.capture((demo / "chain.txt").read_text(encoding="utf8").replace("ns=", key + "="))
            self.reader = SimpleNamespace()
            protocol.attach(self.reader, self.path, chain_map=demo / "chain.map")
            for tool, args in (
                ("transaction_trace", {}),
                ("transaction_at", {"time": "20"}),
                ("transaction_chain", {}),
            ):
                with self.subTest(key=key, tool=tool):
                    result = self.ask(tool, **args)
                    self.assertEqual(result["scan"]["confidence"]["weak_time_fields"], [key])
                    self.assertFalse(result["partial"])

    def test_complete_edge_survives_and_same_time_is_provisional(self):
        for tick in ("3.00", "4"):
            self.capture(PREFIX + REPLAY + "\nns=" + tick + " RETIRE slot=2 stream=0")
            self.open()
            got = self.ask("transaction_chain", claims={"replay_data": "0xdead"})
            verdict = got["proof"]["claims"]["replay_data"]["status"]
            self.assertEqual(verdict, "unknown" if tick == "3.00" else "supported")
            checks = self.ask("transaction_chain", check=True)
            expected = "inconclusive" if tick == "3.00" else "violated"
            self.assertEqual(checks["status"], expected)
            self.assertTrue(checks["partial"])

    def test_same_time_request_and_data(self):
        self.capture((PREFIX + REPLAY).replace("ns=2", "ns=1").replace("ns=3", "ns=1"))
        self.open()
        got = self.ask("transaction_chain", claims={"accept_line": 1, "return_data": "0xdeadbeef"})
        self.assertTrue(got["partial"])
        self.assertTrue(all(c["status"] == "unknown" for c in got["proof"]["claims"].values()))

    def test_reordered_confirmation_preserves_confirmed_rule_failure(self):
        self.capture(
            "ns=1 ACCEPT id=1 slot=1 stream=1\nns=2 ACCEPT id=2 slot=2 stream=2\n"
            "ns=3 REPLAY slot=1 stream=1\nns=4 REPLAY slot=2 stream=2\n"
            "ns=5 RETURN id=2\nns=6 RETURN id=1"
        )
        for _ in range(2):
            self.open(store=True)
            out = self.ask("transaction_chain", check=True)
            self.assertEqual(out["status"], "violated")
            rule = out["assertions"]["rules"]["replay_after_return"]
            self.assertEqual(rule["first_failure"]["line"], 3)
            self.assertTrue(rule["provisional"])
            self.assertEqual(rule["violations"], 2)
            self.assertEqual(rule["provisional_violations"], 1)

    def test_bad_provisional_failure_counts_are_rejected(self):
        cap = self.capture(PREFIX + REPLAY)
        trace(cap)
        rows = dumps(cap.transaction_scan).splitlines(keepends=True)
        header = json.loads(rows[0])
        for counts in ({}, {"replay_data": 2}, {"replay_data": True}, {"unknown_rule": 1}):
            header[5][-1] = counts
            rows[0] = json.dumps(header).encode() + b"\n"
            with self.assertRaises(ValueError):
                loads(b"".join(rows))

    def test_evidence_summary_is_bounded(self):
        # Large repeating events must not make the confidence packet grow per record.
        src = self.capture("t=1 RESET\n" * 1024)
        raw = src.query(limit=64)
        self.assertEqual(raw["confidence"], {"weak_time_fields": ["t"]})
        self.assertLessEqual(len(protocol.encode(raw).encode()), protocol.MAX_BYTES)
        result = trace(src)
        self.assertTrue(result["partial"])
        self.assertIn("More than 128 events", str(result["warnings"]))
