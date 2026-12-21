"""Synthetic sampled interfaces, without a mapped protocol or design dependency."""

import json
import unittest
from copy import deepcopy
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory

from consumption_review import check
from evidence import Source

BASE = "ns=42 TAKE scope=top.q clock=dst sample=pre "
CLAIM = {"line": 1, "role": "consume"}
SUPPORT = "supported_on_samples"


def row(text, line=1, time="42", **extra):
    return dict(line=line, time=time, text=text, **extra)


class ConsumptionTests(unittest.TestCase):
    def review(self, text, status, reason="", claim=CLAIM, **extra):
        rows = [row(text, **extra)]
        before = deepcopy((rows, claim))
        out = check(iter(rows), [claim])
        self.assertEqual(before, (rows, claim))
        self.assertEqual(out["status"], status, out)
        self.assertEqual(len(out["edges"]), 1)
        edge = out["edges"][0]
        self.assertEqual(edge["line"], 1)
        self.assertIn(reason, edge["reason"])
        if status == "inconclusive":
            self.assertEqual(edge["status"], "unknown")
            self.assertTrue(out["partial"])
        return edge

    def test_full_claim_including_bit_selection(self):
        claim = dict(
            CLAIM,
            time="42.00",
            event="TAKE",
            fields={"scope": "top.q", "id": 2, "data": 27, "mask[id]": 1},
            clock="dst",
            sample="pre",
        )
        text = BASE + "valid=1 ready=0b1 data=0x1b id=2 mask=4"
        edge = self.review(text, SUPPORT, "valid=1 ready=1", claim)
        self.assertEqual((edge["clock"], edge["time"], edge["scope"]), ("dst", "42", "top.q"))
        for field, different in (
            ("time", 44),
            ("clock", "src"),
            ("sample", "post"),
            ("event", "OTHER"),
            ("fields", {"scope": "other.q"}),
            ("fields", {"data": 28}),
            ("fields", {"mask[0]": 1}),
        ):
            with self.subTest(field=field):
                self.review(text, "contradicted", claim={**claim, field: different})
        self.review(text, "inconclusive", claim=dict(claim, fields={"missing": 1}))

    def test_three_valued_handshake(self):
        for valid, ready in product((None, 0, 1, "X", "Z", "2"), repeat=2):
            gates = dict(valid=valid, ready=ready)
            text = BASE + " ".join(f"{k}={v}" for k, v in gates.items() if v is not None)
            expected = "inconclusive"
            if valid in (0, 1) and ready in (0, 1):
                expected = SUPPORT if valid and ready else "contradicted"
            with self.subTest(valid=valid, ready=ready):
                self.review(text, expected)

    def test_backpressure_empty_pop_and_fire(self):
        for gates, reason in (
            ("valid=1 ready=0 fire=1 data=9", "visible"),
            ("valid=0 ready=1 data=9", "valid=0"),
            ("rready=1 rvalid=1 empty=1", "empty=1"),
            ("pop=1 empty=1", "empty=1"),
            ("pop=0 empty=0", "pop=0"),
            ("valid=1 ready=1 pop=0", "pop=0"),
            ("valid=1 ready=1 fire=0", "fire=0"),
        ):
            self.review(BASE + gates, "contradicted", reason)
        for gates in ("pop=1 empty=0", "fire=1", "rvalid=1 rready=1 empty=0"):
            self.review(BASE + gates, SUPPORT)
        for gates in (
            "pop=1",
            "valid=1 fire=1",
            "ready=1 pop=1 empty=0",
            "valid=1 ready=1 empty=X",
            "pop=Z empty=0",
            "data=0x1",
        ):
            self.review(BASE + gates, "inconclusive")

    def test_post_nba_and_assertion_context(self):
        pre = BASE + "valid=1 ready=1"
        for old, new, reason in (
            ("pre", "post", "NBA"),
            ("sample=pre", "", "pre-edge"),
            ("sample=pre", "phase=pre sample=post", "pre/post"),
            ("TAKE", "ANTECEDENT", "antecedent"),
            ("TAKE", "CONSEQUENT", "consequent"),
            ("sample=pre", "phase=consequent", "consequent"),
        ):
            self.review(pre.replace(old, new), "inconclusive", reason)
        self.review(BASE + "antecedent=1", "inconclusive", "antecedent")
        self.review(BASE + "consequent=0", "inconclusive", "consequent")
        self.review(pre.replace("TAKE", "SVA_CONSEQUENT"), "inconclusive", "consequent")
        self.review(
            pre.replace("pre", "post"), "contradicted", "NBA", dict(CLAIM, sample="pre")
        )
        out = check(
            [row(pre), row(pre.replace("pre", "post"), line=2)],
            [dict(CLAIM, line=2)],
        )
        self.assertEqual("inconclusive", out["status"])
        rows = [row(BASE.replace("pre", "post") + "q=99")]
        out = check(rows, [dict(CLAIM, role="terminal")])
        self.assertIn("NBA", out["edges"][0]["reason"])

    def test_no_transfer_by_combining_independent_probes(self):
        for changes in ({"top.q": "peer.q"}, {"dst": "src"}, {}):
            other = BASE + "ready=1"
            for old, new in changes.items():
                other = other.replace(old, new)
            rows = [row(BASE + "valid=1"), row(other, line=2)]
            out = check(rows, [CLAIM, dict(CLAIM, line=2)])
            self.assertEqual(out["counts"], {"unknown": 2})
        for gates in (
            "valid=1 rready=1",
            "rvalid=1 ready=1",
            "valid=1 ready=1 rvalid=0 rready=0",
            "valid=1 ready=1 wvalid=0 wready=0",
            "rvalid=1 rready=1 rd_ready=0",
            "fire=1 req_valid=0 req_ready=0",
            "valid=1 ready=1 edge=X",
            "a.valid=1 b.ready=1",
            "ready=0 ready=1 valid=1",
            "scope=peer.q valid=1 ready=1",
            "unexpected prose valid=1 ready=1",
            "rst_ni=X valid=1 ready=1",
            "reset=1 valid=1 ready=1",
            "flush=1 valid=1 ready=1",
        ):
            self.review(BASE + gates, "inconclusive")

    def test_clock_and_unlabeled_rows(self):
        for clock in (
            "",
            "clk=X",
            "edge=posedge",
            "clock=dst domain=src",
            "clk=0",
            "clock=pos",
            "clk=" + "z" * 64,
        ):
            text = BASE.replace("clock=dst", clock) + "valid=1 ready=1"
            self.review(text, "inconclusive", "clock")
        for clock in ("clk=dst", "edge=dst", "domain=dst edge=negedge"):
            text = BASE.replace("clock=dst", clock).replace("TAKE ", "") + "fire=1"
            self.review(text, SUPPORT, claim=dict(CLAIM, event="@fields"))

    def test_raw_evidence_and_json(self):
        item = dict(ns=42, event="TAKE", clock="clk", sample="pre", valid=True, ready=True)
        with TemporaryDirectory() as directory:
            for ext, text in (("log", BASE + "valid=1 ready=1"), ("jsonl", json.dumps(item))):
                path = Path(directory) / ("sample." + ext)
                path.write_bytes((text + "\n").encode())
                rows = []
                page = Source(path).query(visit=rows.append)
                self.assertFalse(page["partial"])
                self.assertEqual(check(rows, [CLAIM])["status"], SUPPORT)
        duplicate = json.dumps(item)[:-1] + ', "ready": false}'
        self.review(duplicate, "inconclusive")
        for change in (dict(clock=[]), dict(valid=None), dict(scope={}), dict(phase={})):
            self.review(json.dumps({**item, **change}), "inconclusive")

    def test_untrusted_window_and_provisional_tail(self):
        text = BASE + "valid=1 ready=1"
        for flag in ("clipped", "weak_time_field", "unterminated"):
            self.review(text, "inconclusive", **{flag: True})
        good = row(text)
        for rows in (
            [],
            [row(text, line=None, byte=1)],
            [good, good],
            [good, row("ns=42.00", line=2, time="42.00", unterminated=True)],
            [good, *[row(text, line=i) for i in range(2, 514)]],
        ):
            self.assertEqual("inconclusive", check(rows, [CLAIM])["status"])
        self.review(text, "inconclusive", time="")
        self.review(text + " " * 8192, "inconclusive")

    def test_metadata_is_not_transfer_evidence(self):
        text = BASE + "valid=1 ready=0"
        self.review(text, "contradicted", "scope", dict(CLAIM, fields={"scope": "peer.q"}))
        self.review(
            text.replace("scope=top.q", ""),
            "inconclusive",
            "scope",
            dict(CLAIM, fields={"scope": "top.q"}),
        )
        good = row(BASE + "valid=1 ready=1")
        for malformed in (dict(CLAIM, line=True), dict(CLAIM, role=[]), True, {}):
            out = check([good], [CLAIM, malformed])
            self.assertTrue(out["partial"])
            self.assertEqual(out["status"], "inconclusive")

    def test_conflicting_pre_samples_cannot_be_cherry_picked(self):
        text = BASE + "valid=1 ready=1"
        for gates in ("valid=1 ready=0", "ready=0", "pop=0", "fire=0", "empty=1"):
            second = BASE.replace("ns=42", "ns=42.00") + gates
            rows = [row(text), row(second, 2, "42.00"), row(text, 3)]
            out = check(rows, [dict(CLAIM, line=n) for n in (1, 2, 3)])
            self.assertEqual(out["counts"], {"unknown": 3}, gates)
            self.assertIn("Conflicting", out["edges"][0]["reason"])
            self.assertEqual(check(rows, [CLAIM])["status"], "inconclusive")
            self.assertEqual(check(rows, [dict(CLAIM, line=2)])["status"], "inconclusive")

    def test_independent_samples_do_not_disqualify_an_edge(self):
        text = BASE + "valid=1 ready=1"
        other = BASE + "valid=1 ready=0"
        for peer in (
            text,
            other.replace("pre", "post"),
            other.replace("top.q", "peer.q"),
            other.replace("dst", "src"),
            other.replace("TAKE", "OTHER"),
        ):
            self.assertEqual(check([row(text), row(peer, 2)], [CLAIM])["status"], SUPPORT, peer)
        at_43 = row(other.replace("ns=42", "ns=43"), 2, "43")
        self.assertEqual(check([row(text), at_43], [CLAIM])["status"], SUPPORT)

    def test_unknown_peer_gates_disqualify_both_legacy_and_default(self):
        for prefix in (BASE, BASE.replace("scope=top.q ", "")):
            for claim in (CLAIM, dict(CLAIM, channel="default")):
                for gate in ("fire=X", "pop=Z", "empty=x", "valid=z", "ready=2"):
                    with self.subTest(prefix=prefix, claim=claim, gate=gate):
                        data = [row(prefix + "valid=1 ready=1"), row(prefix + gate, 2)]
                        self.assertEqual(check(data, [claim])["edges"][0]["status"], "unknown")
                low = [row(prefix + "fire=1"), row(prefix + "ready=0", 2)]
                self.assertEqual(check(low, [claim])["status"], "inconclusive")
                other = [row(prefix + "fire=1"), row(prefix + "aw_valid=X data=Z", 2)]
                self.assertEqual(check(other, [claim])["status"], SUPPORT)

    def test_report_is_not_a_monitor_edge(self):
        for event in ("UVM_FATAL", "UVM_ERROR", "ERROR", "ASSERT_FAIL"):
            self.review(BASE.replace("TAKE", event) + "valid=1 ready=1", "inconclusive")

    def test_context_never_supplies_a_missing_consume(self):
        rows = [row(BASE + "valid=1 ready=0"), row(BASE + "valid=1 ready=1", 2)]
        context = [{"line": 1, "role": "sync"}]
        self.assertEqual(check(rows, context)["edges"][0]["status"], "unknown")
        rows[1] = row(BASE.replace("ns=42", "ns=43") + "valid=1 ready=1", 2, "43")
        out = check(rows, context)
        self.assertEqual(out["status"], "inconclusive")
        self.assertEqual(out["edges"][0]["status"], "not_consumed")
        out = check(rows, context + [dict(CLAIM, line=2)])
        self.assertEqual(out["status"], SUPPORT)
        self.assertEqual(out["counts"], {SUPPORT: 1})
        bad_clock = [{"line": 2, "role": "step", "clock": "other"}]
        out = check(rows, bad_clock)
        self.assertNotEqual(out["edges"][0]["status"], "not_consumed")

    def test_budget_cannot_hide_a_late_contradiction(self):
        text = BASE.replace("top.q", "a" * 128).replace("dst", "k" * 64) + "valid=1 ready="
        rows = [row(text + str(int(i < 32)), i) for i in range(1, 33)]
        claims = [dict(CLAIM, line=i) for i in range(1, 33)]
        self.assertEqual(check(rows, claims)["counts"], {"unknown": 32})
        rows[-1] = row(text.replace("ns=42", "ns=43") + "0", 32, "43")
        out = check(rows, claims)
        self.assertLessEqual(len(json.dumps(out).encode()), 2000)
        self.assertEqual(out["status"], "contradicted")
        self.assertEqual(out["edges"][0]["line"], 32)
        self.assertEqual(out["counts"], {SUPPORT: 31, "contradicted": 1})
        self.assertTrue(out["partial"])
        self.assertEqual(len(out["edges"]) + out["omitted"], 32)
