"""A sampled route can start upstream of a FIFO. Never promote it to proof."""
import unittest

from test_reverse_transaction import write, read, post, STALL
import test_submission31

SAMPLES = [
    "ns=1 BUS scope=u clock=src sample=pre bvalid=1 bready=1",
    write(2, 2), read(3, 2, STALL), read(4, 2),
    "ns=4 CHECK scope=node clock=dst phase=pre busy=2 hits=0",
    "ns=4.1 FLAGS scope=node clock=dst phase=post busy=0 hits=1",
    "ns=5 APB scope=test clock=dst sample=pre valid=1 ready=1 write=0 addr=4 data=1"
]


def ask(samples=SAMPLES, **kwargs):
    return test_submission31.Submission().ask("\n".join(samples)+"\n", **kwargs).get("segments")


class Segments(unittest.TestCase):
    def test_route_from_independent_interface(self):
        out = ask(draft="L1", anchor=1, channels=[dict(line=1, channel="b")])
        self.assertEqual(out["status"], "inspect")
        self.assertTrue(out["partial"])
        self.assertEqual(out["missing"], [2, 3, 4, 5, 6, 7])
        self.assertEqual({s["stage"]: s["lines"] for s in out["stages"]}, dict(
            anchor=[1], transfers=[1], enqueue=[2], visible_blocked=[3], accept=[4],
            sample_before_update=[5], later_state_candidate=[6], readback_candidates=[7]))
        self.assertEqual(out["state_comparison"],
                         dict(pre=5, post=6, fields=dict(busy=["0x2", "0x0"], hits=["0x0", "0x1"])))

    def test_citations_are_not_explanations(self):
        out = ask(draft="L1-L7")
        self.assertEqual(out["missing"], [])
        self.assertEqual(out["unexplained_waits"], [3])
        self.assertNotIn("unexplained_waits", ask(draft="L1-L7\nL3 数据可见，ready=0 仍未消费。"))

    def test_reset_gap_and_mutated_payload(self):
        for text in ("ns=3 RESET scope=node.rx clock=dst phase=pre reset=1", "unparsed header",
                     read(3, 2, STALL, "0x20")):
            with self.subTest(text=text):
                rows = list(SAMPLES)
                rows[2] = text
                if "rdata" in text:
                    rows[3] = read(4, 2, data="0x20")
                stages = (ask(rows, draft="L1") or {}).get("stages", [])
                self.assertFalse({"accept", "enqueue"} & {s["stage"] for s in stages})

    def test_ambiguity_and_backpressure(self):
        rows = SAMPLES[:4] + [write(6, 3), read(7, 3)]
        out = ask(rows, anchor=1)
        self.assertEqual(out["write_candidates"], [2, 5])
        self.assertNotIn("accept", [s["stage"] for s in out["stages"]])
        for last in ("write=1", "write=x", "write=0 ready=0"):
            rows = SAMPLES[:-1] + [SAMPLES[-1].replace("write=0", last)]
            out = ask(rows, anchor=1)
            self.assertNotIn("readback_candidates", [s["stage"] for s in out["stages"]])

    def test_preload_and_channels(self):
        rows = ["ns=0 BUS scope=u clock=src sample=pre load=1", SAMPLES[0]+" wvalid=1 wready=0"]
        stages = {s["stage"]: s for s in ask(rows, draft="L2")["stages"]}
        self.assertEqual(stages["prior_control"]["lines"], [1])
        self.assertEqual(stages["transfers"]["channels"], {"2": ["b"]})
        self.assertIsNone(ask(rows, draft="RTL L2"))
