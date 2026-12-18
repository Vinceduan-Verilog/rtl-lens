"""Independent sample gates with no protocol map or project-specific signals."""

import json
import unittest
from copy import deepcopy
from itertools import product

from consumption_review import check

BASE = "ns=9 SNAP scope=top.q clock=clk sample=pre "
YES = "supported_on_samples"
NO = "contradicted"
UNKNOWN = "unknown"


def row(gates, line=1, time="9", base=BASE, **extra):
    return dict(line=line, time=time, text=base + gates, **extra)


def claim(channel, line=1, **extra):
    return dict(line=line, role="consume", channel=channel, **extra)


class ChannelTests(unittest.TestCase):
    def edges(self, rows, claims, expected):
        before = deepcopy((rows, claims))
        result = check(iter(rows), claims)
        self.assertEqual(before, (rows, claims))
        edges = {edge.get("channel"): edge for edge in result["edges"]}
        self.assertEqual({k: e["status"] for k, e in edges.items()}, expected, result)
        self.assertEqual(sum(result["counts"].values()), len(claims))
        return edges

    def test_multiple_claims_on_one_physical_row(self):
        gates = "AWVALID=1 AWREADY=0 wvalid=1 wready=1 bvalid=0 bready=1 valid=1 ready=1"
        rows = [row(gates)]
        claims = [claim(c) for c in ("AW", "w", "b", "default")]
        edges = self.edges(rows, claims, {"aw": NO, "w": YES, "b": NO, "default": YES})
        self.assertIn("ready=0", edges["aw"]["reason"])
        self.assertIn("valid=0", edges["b"]["reason"])
        result = check(rows, claims)
        self.assertEqual(result["status"], NO)
        self.assertFalse(result["partial"])
        self.assertEqual(result["counts"], {YES: 2, NO: 2})
        self.assertEqual(result["edges"][0]["status"], NO)

    def test_each_channel_obeys_three_valued_controls_independently(self):
        for a, b in product((0, 1, "X", 2), repeat=2):
            expected = YES if a == b == 1 else NO if a in (0, 1) and b in (0, 1) else UNKNOWN
            for prefix in ("ar", "R_", "term_", "rd_", "rx_port2_"):
                channel = prefix.rstrip("_").lower()
                with self.subTest(prefix=prefix, valid=a, ready=b):
                    gates = f"{prefix}valid={a} {prefix}ready={b} wvalid=X wready=1 pop=0"
                    self.edges([row(gates)], [claim(channel)], {channel: expected})

    def test_explicit_event_and_fifo_controls(self):
        for controls, expected in (
            ("stream_q_fire=1", YES),
            ("stream_q_fire=0", NO),
            ("stream_q_fire=X", UNKNOWN),
            ("stream_q_paired=1", YES),
            ("stream_q_paired=0", NO),
            ("stream_q_paired=Z", UNKNOWN),
            ("stream_q_pop=1 stream_q_empty=0", YES),
            ("stream_q_pop=1 stream_q_empty=1", NO),
            ("stream_q_pop=0", NO),
            ("stream_q_pop=1 empty=0", UNKNOWN),
            ("stream_q_pop=1 other_empty=0", UNKNOWN),
            ("stream_q_pop=1 stream_q_empty=X", UNKNOWN),
            ("stream_q_valid=1 stream_q_ready=1 stream_q_paired=0", NO),
            ("stream_q_valid=1 stream_q_ready=0 stream_q_fire=1", NO),
            ("stream_q_ready=1", UNKNOWN),
            ("stream_q_ready=0", UNKNOWN),
            ("stream_q_valid=1 stream_q_fire=1", UNKNOWN),
            ("paired=1", UNKNOWN),
        ):
            with self.subTest(controls=controls):
                self.edges([row(controls)], [claim("stream_q")], {"stream_q": expected})
        self.edges([row("paired=1")], [claim("default")], {"default": UNKNOWN})

    def test_missing_and_unqualified_channel_hints(self):
        rows = [row("wvalid=1 wready=1 rd_ready=1 req_fire=0 valid=1 ready=1")]
        legacy = {"line": 1, "role": "consume"}
        edges = self.edges(rows, [legacy, claim("wrong")], {None: UNKNOWN, "wrong": UNKNOWN})
        for edge in edges.values():
            self.assertEqual(set(edge["available_channels"]), {"w", "rd", "req", "default"})
        for controls in ("wvalid=1 wready=1", "read_paired=1", "pop=1 empty=0 read_paired=0"):
            self.edges([row(controls)], [legacy], {None: UNKNOWN})
        self.edges([row("rvalid=1 rready=1")], [legacy], {None: YES})

    def test_never_mix_aliases_or_cross_prefixes(self):
        for gates in (
            "bvalid=1 b_ready=1",
            "b_valid=1 bready=1",
            "bpop=1 b_empty=0",
            "bvalid=1 bready=1 b_valid=1",
            "bvalid=1 bready=1 BREADY=0",
            "bvalid=1 bready=1 bready=0",
            "bvalid=1 awready=1",
            "bvalid=1 ready=1",
            "bready=1 valid=1",
            "bready=1 b_data=1 fire=1",
            "bvalid=1\nbready=1",
        ):
            with self.subTest(gates=gates):
                self.edges([row(gates)], [claim("b")], {"b": UNKNOWN})
        rows = [row("bvalid=1"), row("bready=1", 2)]
        out = check(rows, [claim("b"), claim("b", 2)])
        self.assertEqual(out["counts"], {UNKNOWN: 2})

    def test_same_edge_conflict_is_local_to_the_selected_group(self):
        base = "bvalid=1 bready=1 awvalid=1 awready=1"
        for gates in (
            "bready=0", "B_READY=0", "b_fire=0", "b_paired=0", "b_pop=0", "b_empty=1",
            "bvalid=1 bready=0", "bready=X",
        ):
            with self.subTest(gates=gates):
                rows = [row(base), row(gates, 2, "9.00", BASE.replace("9", "9.00"))]
                edges = self.edges(rows, [claim("b"), claim("aw")], {"b": UNKNOWN, "aw": YES})
                self.assertIn("Conflicting", edges["b"]["reason"])
                self.assertEqual(check(rows, [claim("b", 2)])["status"], "inconclusive")
        for original, replacement in (
            ("pre", "post"), ("top.q", "top.other"), ("clk", "other"), ("SNAP", "OTHER")
        ):
            rows = [row(base), row("bready=0", 2, base=BASE.replace(original, replacement))]
            self.edges(rows, [claim("b")], {"b": YES})
        for other in ("bready=0", "bvalid=0", "b_paired=Z", "flush=1", "reset=1"):
            rows = [row("b_fire=1"), row(other, 2)]
            self.edges(rows, [claim("b")], {"b": UNKNOWN})
        no_scope = BASE.replace("scope=top.q ", "")
        rows = [row(base, base=no_scope), row("bready=0", 2, base=no_scope)]
        self.edges(rows, [claim("b")], {"b": UNKNOWN})
        for event in ("RESET", "FLUSH"):
            other = BASE.replace("SNAP", event)
            self.edges([row(base), row("", 2, base=other)], [claim("b")], {"b": UNKNOWN})
            post = row("", 2, base=other.replace("pre", "post"))
            self.edges([row(base), post], [claim("b")], {"b": YES})

    def test_report_reset_and_sampling_quality_block_all_positive_gates(self):
        gates = "rd_valid=1 rd_ready=1"
        for suffix in (
            "reset=1", "aresetn=0", "rst_ni=X", "flush=1", "rd_flush=Z", "phase=post",
            "severity=UVM_ERROR", "consequent=1", "domain=other", "edge=X", "stage=post",
            "Phase=post", "phase=post_nba",
        ):
            with self.subTest(suffix=suffix):
                self.edges([row(gates + " " + suffix)], [claim("rd")], {"rd": UNKNOWN})
        for event in (
            "UVM_ERROR", "UVM_FATAL", "REPORT", "ASSERT_FAIL", "SVA_ANTECEDENT", "SVA", "X", "Z",
        ):
            sample = row(gates, base=BASE.replace("SNAP", event))
            self.edges([sample], [claim("rd")], {"rd": UNKNOWN})
        for meta in ("clipped", "truncated", "unterminated", "weak_time_field"):
            sample = row(gates, **{meta: True})
            self.edges([sample], [claim("rd")], {"rd": UNKNOWN})
        for meta in ("clipped", "truncated", "unterminated"):
            tail = row("rd_ready=0", line=2, **{meta: True})
            self.edges([row(gates), tail], [claim("rd")], {"rd": UNKNOWN})
        for old, new in (("pre", "post"), ("sample=pre", ""), ("clock=clk", "")):
            sample = row(gates, base=BASE.replace(old, new))
            self.edges([sample], [claim("rd")], {"rd": UNKNOWN})
        self.edges([row(gates + " rst_ni=1 flush=0")], [claim("rd")], {"rd": YES})

    def test_json_and_other_claim_fields_still_bind_to_the_raw_row(self):
        fields = dict(ns=9, clock="clk", phase="pre", term_valid=True, term_ready=1, data=7)
        rows = [row(json.dumps(fields), base="")]
        for extra, expected in (
            (dict(fields={"data": 7}), YES),
            (dict(fields={"data": 4}), NO),
            (dict(clock="other"), NO),
            (dict(time="8.0"), NO),
            (dict(fields={"no_such_field": 1}), UNKNOWN),
        ):
            self.edges(rows, [claim("term", **extra)], {"term": expected})
        duplicate = json.dumps(fields)[:-1] + ', "term_ready": 1}'
        self.edges([row(duplicate, base="")], [claim("term")], {"term": UNKNOWN})

    def test_invalid_selector_never_falls_back_to_default(self):
        rows = [row("valid=1 ready=1")]
        for invalid in ("", None, False, 0, [], {}, "rd.ready", "d" * 65, "default\n", "9a"):
            result = check(rows, [claim(invalid)])
            self.assertEqual(result["counts"], {UNKNOWN: 1})
        out = check(rows, [dict(claim("default"), role="step")])
        self.assertEqual(out["counts"], {})
        self.assertEqual(out["status"], "inconclusive")

    def test_output_budget_preserves_late_contradictions_and_unknowns(self):
        channels = ["s" + str(i).zfill(63) for i in range(32)]
        gates = " ".join(f"{name}_fire={int(i < 30)}" for i, name in enumerate(channels))
        rows = [row(gates)]
        result = check(rows, [claim(c) for c in channels])
        self.assertEqual(result["counts"], {YES: 30, NO: 2})
        self.assertEqual(result["status"], NO)
        self.assertEqual(result["edges"][0]["channel"], channels[30])
        self.assertTrue(result["partial"])
        self.assertEqual(len(result["edges"]) + result["omitted"], 32)
        self.assertLessEqual(len(json.dumps(result).encode()), 2000)
        out = check(rows, [claim("unbound" + str(i)) for i in range(32)])
        self.assertEqual(out["counts"], {UNKNOWN: 32})
        self.assertLessEqual(len(json.dumps(out).encode()), 2000)
