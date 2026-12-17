"""Synthetic transaction identity, missing evidence and sampled-edge boundaries."""

import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import protocol
from transaction_chain import chain
from transaction_proof import MAX_CLAIMS, proof

DEMO = Path(__file__).resolve().parents[1] / "dev" / "ownership"


def example(stages=True):
    reader = SimpleNamespace()
    protocol.attach(reader, DEMO / "chain.txt", chain_map=DEMO / "chain.map" if stages else None)
    return chain(reader.capture)


class ProofTests(unittest.TestCase):
    def test_selected_request_and_same_slot_misattribution(self):
        source = example()
        before = deepcopy(source)
        claims = {
            "previous_accept_line": 2,
            "previous_addr": "0x0240",
            "previous_return_time": "17.0",
            "current_accept_line": 2,
            "current_addr": 384,
            "current_id": 4,
            "released_id": 4,
            "released_accept_line": 2,
            "remaining_accept_time": 13,
            "physical_writer_accept_line": 4,
            "consume_line": 15,
            "retire_line": 15,
            "replay_before_return": True,
            "same_as_previous_return": True,
            "transform_time": 23,
            "report_line": 18,
        }
        result = proof(source, claims)
        self.assertEqual(source, before)
        self.assertEqual(set(claims), set(result["claims"]))
        for name, verdict in result["claims"].items():
            expected = "supported"
            if name in ("previous_accept_line", "current_accept_line", "consume_line"):
                expected = "contradicted"
            if name == "physical_writer_accept_line":
                expected = "unknown"
            self.assertEqual(verdict["status"], expected, name)
        self.assertEqual(result["claims"]["previous_accept_line"]["observed"], 4)
        self.assertEqual(result["claims"]["current_accept_line"]["observed"], 10)
        self.assertEqual(result["claims"]["consume_line"]["observed"], 16)
        self.assertTrue(result["links"]["matches_previous"])
        self.assertFalse(result["links"]["matches_return"])
        self.assertFalse(result["links"]["released_is_previous"])
        self.assertTrue(result["links"]["consume_on_retire_edge"])
        for name in ("transform", "report"):
            self.assertEqual(result["events"][name]["scope"], "correlation_only")
        self.assertNotIn("raw", str(result))

    def test_retirement_does_not_establish_consumption(self):
        source = example(False)
        result = proof(source, {"retire_time": 22, "consume_time": 22})
        self.assertEqual(result["claims"]["retire_time"]["status"], "supported")
        self.assertEqual(result["claims"]["consume_time"]["status"], "unknown")
        self.assertIsNone(result["links"]["consume_on_retire_edge"])

    def test_same_edge_and_exact_time(self):
        source = example()
        points = {p["action"]: p for p in source["timeline"]}
        points["replay"]["time"] = "98765432109876543210.000000000000000001"
        points["return"]["time"] = points["replay"]["time"]
        self.assertFalse(proof(source)["links"]["replay_before_return"])
        points["return"]["time"] = "98765432109876543210.000000000000000002"
        self.assertTrue(proof(source)["links"]["replay_before_return"])
        points["return"]["beat"] += 1
        points["previous_return"]["beat"] += 1
        result = proof(source)["links"]
        for key in ("replay_before_return", "matches_return", "matches_previous"):
            self.assertIsNone(result[key])

    def test_identity_includes_accept_line_and_ambiguous_survivors(self):
        source = example()
        context = source["release_context"]
        context["remaining"]["accept"]["line"] += 1
        self.assertFalse(proof(source)["links"]["same_as_previous_return"])
        context["survivors"] = 2
        result = proof(source, {"same_as_previous_return": False})
        self.assertEqual(result["claims"]["same_as_previous_return"]["status"], "unknown")
        self.assertNotIn("remaining", result["requests"])
        source.pop("release_context")
        self.assertNotIn("released", proof(source)["requests"])
        drop = next(p for p in source["timeline"] if p["action"] == "retire_with_survivor")
        drop["releases"] = 2
        result = proof(source, {"release_line": 6, "release_time": 16})
        self.assertEqual(result["claims"]["release_line"]["status"], "unknown")
        self.assertEqual(result["claims"]["release_time"]["status"], "supported")

    def test_non_selected_and_missing_fields(self):
        source = example()
        source["transaction"].pop("addr")
        self.assertEqual(
            proof(source, {"current_addr": 0})["claims"]["current_addr"]["status"], "unknown"
        )
        for status in ("stale", "indexing", "seeking", "no_match"):
            source["status"] = status
            result = proof(source, {"previous_accept_line": 4, "replay_before_return": False})
            self.assertEqual(result["events"], {})
            self.assertEqual(result["requests"], {})
            self.assertTrue(all(v["status"] == "unknown" for v in result["claims"].values()))

    def test_invalid_claims(self):
        for claims in (
            [],
            {"previous_accept_line": True},
            {"consume_line": 0},
            {"previous_id": []},
            {"current_addr": "0xZZ"},
            {"consume_time": "22ns"},
            {"report_time": 1.0},
            {"same_as_previous_return": 1},
            {"unsupported": 3},
            {str(i): i for i in range(MAX_CLAIMS + 1)},
        ):
            with self.subTest(claims=claims), self.assertRaises(ValueError):
                proof({}, claims)
