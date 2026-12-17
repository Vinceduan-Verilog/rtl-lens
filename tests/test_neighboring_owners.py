"""A replay with other slot traffic must not borrow another request's debt."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

import protocol

DEMO = Path(__file__).resolve().parents[1] / "dev" / "ownership"


class NeighborTests(unittest.TestCase):
    def query(self, extra):
        with TemporaryDirectory() as d:
            capture = Path(d) / "neighbors.txt"
            rows = (DEMO / "chain.txt").read_text().splitlines() + extra
            rows.sort(key=lambda row: float(row.split()[0][3:]))
            capture.write_bytes(("\n".join(rows) + "\n").encode())
            reader = SimpleNamespace()
            protocol.attach(reader, capture, chain_map=DEMO / "chain.map")
            obj = protocol.invoke(reader, "transaction_chain", {})
            self.assertTrue(obj["consume_observed"])
            return obj["ownership_lifecycle"]

    def test_retiring_request_was_previously_a_survivor(self):
        life = self.query(
            [
                "ns=8 ACCEPT slot=2 stream=3 id=6",
                "ns=9 RETURN slot=2 id=6 data=0x5",
                "ns=10 REPLAY slot=2 stream=3 data=0x5",
                "ns=12 RETIRE slot=2 stream=3",
            ]
        )
        prior = life["prior_release"]
        self.assertEqual(prior["time"], "12")
        self.assertEqual(prior["retiring_accept"]["time"], "8")
        self.assertEqual(prior["still_live_accept"]["time"], "11")
        self.assertEqual(
            prior["still_live_accept"]["line"], life["release"]["released_accept_line"]
        )
        self.assertEqual(life["release"]["time"], "16")

    def test_same_id_peer_already_returned(self):
        traffic = [
            "ns=12 ACCEPT slot=3 stream=4 id=8",
            "ns=14 RETURN slot=3 id=8 data=0xaa",
            "ns=21 ACCEPT slot=3 stream=5 id=8",
            "ns=22 REPLAY slot=3 stream=4 data=0xaa",
            "ns=23 RETIRE slot=3 stream=4",
            "ns=24 RETURN slot=3 id=8 data=0xbb",
        ]
        life = self.query(traffic)
        other = life["independent_replay"]
        self.assertEqual(
            (other["returned"], other["time"], other["other_return"]), ("14", "22", "24")
        )
        self.assertEqual(other["slot"], 3)
        self.assertNotEqual(other["accept_line"], other["other_accept_line"])
        self.assertNotIn("independent_replay", self.query(traffic[:-1]))
        self.assertNotIn(
            "independent_replay", self.query(traffic[:-1] + [traffic[-1].replace("ns=24", "ns=22")])
        )
