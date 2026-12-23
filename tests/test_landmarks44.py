"""Lossless small timelines with optional physical event pointers."""

import unittest

import cdc_identity
import event_table
import evidence
import protocol
import reverse_transaction
from test_cdc_identity40 import samples
import test_timeline43 as timeline


def sample(time, event, scope, clock, payload, phase="pre"):
    return f"ns={time} {event} scope={scope} clock={clock} sample={phase} {payload}\n"


_CROSSING = [
    sample(1, "WRITE", "fifo", "fast", "valid=1 ready=1 wp=3 data=22"),
    sample(3, "READ", "fifo", "slow", "valid=0 ready=1 rp=3 data=22 empty=1"),
    sample(7, "READ", "fifo", "slow", "valid=0 ready=1 rp=3 data=22 empty=1"),
    sample(9, "READ", "fifo", "slow", "valid=1 ready=1 rp=3 data=22 empty=0"),
]


class Landmarks(unittest.TestCase):
    setUp = timeline.Timeline.setUp
    attach = timeline.Timeline.attach
    ask = timeline.Timeline.ask
    check_samples = timeline.Timeline.check_samples

    def test_no_match_across_cancel_instance_or_generation_reuse(self):
        w, r = _CROSSING[0].strip(), _CROSSING[-1].strip()
        markers = [
            sample(5, "CANCEL", "fifo", "fast", "cancel=1"),
            sample(5, "ABORT", "fifo", "fast", "abort=x"),
            sample(5, "MARK", "fifo", "slow", "epoch=2"),
            sample(5, "WATCH", "fifo", "fast", "inst=core_b"),
            sample(9, "CANCEL", "fifo", "slow", "cancel=1"),
        ]
        same = " epoch=1 inst=core_a"
        for group in ([w + " inst=a", r + " inst=b"],
                      [w + " instance_id=x", r + " instance_id=x"],
                      *([w + same, m.strip(), r + same] for m in markers)):
            with self.subTest(group=group):
                self.attach("\n".join(group) + "\n")
                self.assertNotIn("cdc_candidates", self.ask(timeline=True).get("landmarks", {}))
                self.assertNotIn("write", cdc_identity.review(samples(*group)))
                self.assertNotIn("write", reverse_transaction.trace(samples(*group), [len(group)]))

    def test_new_write_can_start_after_change_unrelated_cancel_does_not_stop_it(self):
        w, r = _CROSSING[0].strip(), _CROSSING[-1].strip()
        group = [w + " epoch=1", w.replace("ns=1", "ns=2") + " epoch=2",
                 sample(4, "ABORT", "other", "fast", "abort=1").strip(), r + " epoch=2"]
        data = samples(*group)
        self.assertEqual(cdc_identity.review(data)["write"], 2)
        self.assertEqual(reverse_transaction.trace(data, [4])["write"]["line"], 2)
        self.attach("\n".join(group) + "\n")
        self.assertEqual(self.ask(timeline=True)["landmarks"]["cdc_candidates"], [dict(write=2, read=4)])

    def test_probes_and_independent_gates(self):
        rows = _CROSSING + [
            sample(10, "CORE", "decode", "slow", "start=1 valid=1 ready=0 addr=8"),
            sample(13, "CORE", "decode", "slow", "start=0 valid=1 ready=1 addr=8"),
            sample(14, "BUS", "out", "slow", "awvalid=1 awready=1 wvalid=1 wready=0"),
            sample(15, "BUS", "out", "slow", "awvalid=0 awready=1 wvalid=1 wready=1"),
            sample(16, "BUS", "out", "slow", "wvalid=1 wready=1 commit=1", "post"),
            sample(17, "CMP", "check", "slow", "expected=9 actual=7"),
        ]
        self.attach("".join(rows))
        packet = self.ask(timeline=True)
        self.check_samples(packet, rows, range(1, len(rows) + 1))
        hints = packet["landmarks"]
        self.assertEqual(hints["cdc_candidates"], [
            dict(write=1, read=4, blocked_first=2, blocked_last=3, blocked_samples=2)])
        self.assertEqual(hints["pre_high"], {"start": [5]})
        self.assertEqual(hints["pre_gate_samples"], dict(local_default=[6], aw=[7], w=[8]))
        self.assertEqual(hints["inspect"][0]["compare"], 10)
        self.assertLess(len(protocol.encode(packet).encode()), protocol.MAX_BYTES)
        for more in (dict(lines=[1, 2, 3, 4]), dict(limit=10), dict(start="1")):
            self.assertNotIn("landmarks", self.ask(timeline=True, **more))

    def test_no_shortcuts_across_unknowns_or_boundaries(self):
        for replacement in (
            _CROSSING[1].replace("rp=3", "rp=2"),
            _CROSSING[1].replace("data=22", "data=x"),
            _CROSSING[1].replace("valid=0", "valid=x"),
            _CROSSING[1].replace("ns=3", "ns=11"),
            _CROSSING[1].rstrip() + " rst_n=0\n",
            "ns=3 invalid\n",
        ):
            self.attach("".join([_CROSSING[0], replacement, *_CROSSING[2:]]))
            self.assertNotIn("cdc_candidates", self.ask(timeline=True).get("landmarks", {}))
        self.attach("".join(_CROSSING).rstrip())
        self.assertNotIn("landmarks", self.ask(timeline=True))

    def test_optional_fields_cannot_excise_a_row(self):
        self.attach("".join(_CROSSING))
        source = evidence.Source(self.path)
        args = dict(timeline=True)
        full = event_table.query(source, args, 14500)
        self.assertIn("landmarks", full)
        full.pop("landmarks")
        bare = event_table.query(source, args, event_table._size(full) + 128)
        self.assertEqual(full, bare)
        rows = _CROSSING + [sample(i, "CORE", "out", "fast", "commit=1") for i in range(10, 523)]
        self.attach("".join(rows))
        result = self.ask(timeline=True)
        self.assertTrue(result["truncated"])
        self.assertNotIn("landmarks", result)
        self.assertEqual(result["returned"], 512)
