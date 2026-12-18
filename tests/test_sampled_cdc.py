"""Synthetic transfer records independent of any specific RTL design."""

import json
import unittest
from copy import deepcopy

from sampled_cdc import summarize


def samples(*lines):
    return [
        {"line": i, "time": s.split()[0].split("=")[-1], "text": s} for i, s in enumerate(lines, 1)
    ]


def crossing():
    return samples(
        "ns=4 WRITE scope=io.q domain=sys sample=pre valid=1 ready=1 wg_next=3 data=0x1c",
        "ns=5 FIFO scope=io.q domain=per sample=pre valid=0 ready=1 wg_r1=1 wg_r2=1 empty=1 data=28",
        "ns=7 FIFO scope=io.q domain=per sample=pre valid=0 ready=1 wg_r1=3 wg_r2=1 empty=1 data=28",
        "ns=9 FIFO scope=io.q domain=per sample=pre valid=0 ready=1 wg_r1=3 wg_r2=3 empty=1 data=28",
        "ns=11 FIFO scope=io.q domain=per sample=pre valid=1 ready=0 wg_r1=3 wg_r2=3 empty=0 data=28",
        "ns=13 FIFO scope=io.q domain=per sample=pre valid=1 ready=1 wg_r1=3 wg_r2=3 empty=0 data=28",
    )


_PUSH = "ns=4 scope=top.pipe edge=in_clk phase=pre valid=1 ready=1 wp=6 bus_wdata=10"
_POP = "ns=7 scope=top.pipe edge=out_clk phase=pre valid=1 ready=1 rp=6 bus_rdata=0xa"


class SampledCdcTests(unittest.TestCase):
    def uncertain(self, rows):
        result = summarize(rows)
        self.assertNotEqual("observed", result.get("status"), result)
        self.assertNotIn("consume", result)
        if result:
            self.assertTrue(result["gaps"])
        self.assertLessEqual(len(json.dumps(result)), 2000)

    def test_empty_and_backpressure_are_different_from_read(self):
        rows = crossing()
        old = deepcopy(rows)
        c = summarize(iter(rows))
        self.assertEqual(rows, old)
        self.assertEqual("observed", c["status"])
        self.assertEqual("sys", c["write"]["clock"])
        self.assertEqual("per", c["read_clock"])
        self.assertEqual("0x1c", c["write"]["data"])
        self.assertEqual(
            [(2, 1), (3, 1), (4, 1), (5, 0)], [(x["line"], x["empty"]) for x in c["not_consumed"]]
        )
        self.assertEqual(6, c["consume"]["line"])
        self.assertEqual("13", c["consume"]["time"])
        self.assertEqual(1, c["consume"]["valid"])
        self.assertEqual(1, c["consume"]["ready"])
        self.uncertain(rows[:-1])

    def test_phased_slot_tags_and_no_payload_proof(self):
        c = summarize(samples(_PUSH, _POP))
        self.assertEqual(["wp=rp"], c["basis"])
        self.assertEqual("0xa", c["consume"]["data"])
        base = (
            "ns=4 WRITE scope=q domain=i sample=pre valid=1 ready=1 data=55",
            "ns=6 READ scope=q domain=o sample=pre valid=1 ready=1 data=55",
        )
        self.uncertain(samples(*base))
        token = summarize(samples(*[line + " txn=job7" for line in base]))
        self.assertEqual(["txn"], token["basis"])
        self.uncertain(samples(base[0] + " txn=job7", base[1] + " txn=job8"))

    def test_scope_clocks_phase_and_handshake_required(self):
        for key, value in (
            ("top.pipe", "top.other"),
            ("edge=out_clk", "edge=in_clk"),
            ("phase=pre", "phase=post"),
            ("valid=1", "valid=0"),
            ("valid=1", "valid=X"),
            ("ready=1", "ready=0"),
            ("ready=1", "ready=2"),
            ("=0xa", "=0xb"),
            ("rp=6", "rp=5"),
            ("phase=pre", "phase=pre valid=1"),
            ("bus_rdata", "p_rdata=10 bus_rdata"),
            ("valid=1", "valid=1 empty=1"),
            ("valid=1", "valid=1 empty=x"),
            ("ns=7", "ps=7"),
            ("ns=7", "ns=3"),
            ("ns=7", "ns=4"),
        ):
            with self.subTest(key=key, value=value):
                self.uncertain(samples(_PUSH, _POP.replace(key, value)))
        self.uncertain(samples(_PUSH.replace("valid=1", "valid=0"), _POP))
        self.uncertain(samples(_PUSH.replace("ready=1", "ready=0"), _POP))
        self.uncertain(samples(_PUSH.replace("top.pipe", ""), _POP.replace("top.pipe", "")))

    def test_reset_clip_and_missing_samples(self):
        for bad in ("ns=5 RESET", "ns=5 rst_n=0", "ns=6 WRESET wrst_n=0"):
            with self.subTest(bad=bad):
                self.uncertain(samples(_PUSH, bad, _POP))
        for marker in ("clipped", "unterminated"):
            for i in (0, 1):
                rows = samples(_PUSH, _POP)
                rows[i][marker] = True
                self.uncertain(rows)
        rows = samples(_PUSH, _POP)
        rows[1]["line"] = 4
        self.uncertain(rows)
        rows = samples(_PUSH, _POP)
        rows[1].update(line=None, byte=32)
        self.uncertain(rows)
        for time in ("7", "7.0"):
            rows = samples(_PUSH, _POP, "ns=" + time + " sample=post ready=0")
            rows[-1]["unterminated"] = True
            self.uncertain(rows)
        rows = samples(_PUSH, _POP, "ns=9 status=1")
        rows[-1]["unterminated"] = True
        self.assertEqual("observed", summarize(rows)["status"])

    def test_repeated_payload_and_overlapping_writes(self):
        self.uncertain(samples(_PUSH, _PUSH.replace("=4 ", "=5 "), _POP))
        self.uncertain(samples(_PUSH, _POP, _POP))
        rows = samples(_PUSH, _POP, _PUSH.replace("=4 ", "=8 "), _POP.replace("=7 ", "=9 "))
        self.assertEqual(3, summarize(rows)["write"]["line"])
        rows = samples(_PUSH, _PUSH.replace("top.pipe", "top.other"), _POP)
        self.assertEqual(1, summarize(rows)["write"]["line"])
        rows = crossing()
        rows[2]["text"] = rows[2]["text"].replace("data=28", "data=0")
        self.uncertain(rows)
        rows = crossing()
        rows[2]["text"] = rows[2]["text"].replace("wg_r1=3", "wg_r1=1")
        self.uncertain(rows)

    def test_ambiguous_earlier_accept_cannot_be_skipped(self):
        earlier = _POP.replace("ns=7", "ns=5 READ") + " wp=7"
        bare = earlier.replace(" READ", "")
        for ambiguous in (earlier, bare, bare.split(" rp=")[0]):
            with self.subTest(row=ambiguous):
                self.uncertain(samples(_PUSH, ambiguous, _POP))
                separate = ambiguous.replace("top.pipe", "top.other")
                result = summarize(samples(_PUSH, separate, _POP))
                self.assertEqual("observed", result["status"])
                self.assertEqual(3, result["consume"]["line"])
        self.uncertain(samples(_PUSH, _POP, earlier.replace("ns=5", "ns=7")))

    def test_resets_with_probe_labels_and_input_suffixes(self):
        for marker in ("FIFO event=RESET", "rst_ni=0", "rrstn_i=0", "fifo_reset_i=1", "rst_ni=X"):
            self.uncertain(samples(_PUSH, "ns=5 " + marker, _POP))
        good = summarize(samples(_PUSH, "ns=5 rst_ni=1 fifo_reset_i=0", _POP))
        self.assertEqual("observed", good["status"])

    def test_incomplete_or_unknown_identity(self):
        for tag in ("X", "zzzz", "0xFZ", "0b1x00", "unknown"):
            write = _PUSH.replace("wp=6", "WRITE txn=" + tag)
            read = _POP.replace("rp=6", "READ txn=" + tag)
            self.uncertain(samples(write, read))
        stalled = _POP.replace("ns=7", "ns=5").replace("ready=1", "ready=0")
        self.uncertain(samples(_PUSH + " id=3", stalled + " id=4", _POP))
        self.uncertain(samples(_PUSH, stalled + " txn=B", _POP))

    def test_conflicting_flags_do_not_drain_overlap(self):
        self.uncertain(samples(_PUSH + " full=1", _POP))
        self.uncertain(
            samples(
                _PUSH,
                _PUSH.replace("ns=4", "ns=5"),
                _POP.replace("ns=7", "ns=6") + " empty=1",
                _POP,
                _PUSH.replace("ns=4", "ns=8"),
                _POP.replace("ns=7", "ns=9"),
            )
        )

    def test_rollback_and_direction_of_synchronization(self):
        for i, old, new in (
            (1, "wg_r2=1", "wg_r2=3"),
            (4, "wg_r1=3", "wg_r1=1"),
            (4, "wg_r2=3", "wg_r2=1"),
        ):
            rows = crossing()
            rows[i]["text"] = rows[i]["text"].replace(old, new)
            self.uncertain(rows)

    def test_large_file_suffix_has_offsets_without_absolute_lines(self):
        rows = samples(_PUSH, _POP)
        rows[0].update(line=None, byte=999999999)
        rows[1].update(line=None, byte=999999999 + len(_PUSH) + 2)
        result = summarize(rows)
        self.assertEqual("partial", result["status"])
        self.assertEqual(rows[1]["byte"], result["read_candidate"]["byte"])
        self.assertNotIn("consume", result)
        rows[1]["byte"] += 4
        self.assertEqual({}, summarize(rows))

    def test_no_crossing(self):
        self.assertEqual({}, summarize([]))
        self.assertEqual({}, summarize(samples("ns=1 SAMPLE valid=1 ready=1 data=0")))
        self.assertEqual({}, summarize(samples(_PUSH, _POP.replace("out_clk", "in_clk"))))
        self.assertEqual({}, summarize(samples(_PUSH, "ns=8 status=ready")))
        self.assertEqual({}, summarize(samples(_PUSH, *["ns=5 data=0"] * 512, _POP)))

    def test_reset_limits_nearby_hints(self):
        rows = samples(
            "ns=1 READ scope=top.unit.a edge=in_clk phase=pre valid=1 ready=1 data=10 ch=3",
            _PUSH.replace("top.pipe", "top.unit.b") + " ch=3",
            _POP.replace("top.pipe", "top.unit.b") + " ch=3",
            "ns=8 APB scope=top edge=out_clk phase=pre valid=0 ready=0 write=0 addr=0x55",
            "ns=9 READ scope=top.unit edge=out_clk phase=post addr=85 ch=3",
            "ns=10 APB scope=top edge=out_clk phase=pre valid=1 ready=1 write=0 addr=85 data=9",
        )
        hints = summarize(rows)["nearby"]
        self.assertEqual(1, hints["earlier_handshake"]["line"])
        self.assertEqual(4, hints["read_setup_candidate"]["line"])
        self.assertEqual(5, hints["read_post"]["line"])
        self.assertEqual(6, hints["read_response"]["line"])
        rows[3]["text"] = "ns=8 event=RESET"
        self.assertNotIn("read_response", summarize(rows)["nearby"])

    def test_overlapping_traffic_remains_ambiguous_until_drained(self):
        self.uncertain(
            samples(
                _PUSH,
                _PUSH.replace("ns=4", "ns=5"),
                _POP,
                _PUSH.replace("ns=4", "ns=8"),
                _POP.replace("ns=7", "ns=9"),
            )
        )
        self.uncertain(
            samples(_PUSH.replace("in_clk", "posedge"), _POP.replace("out_clk", "negedge"))
        )
        self.uncertain(samples(_PUSH, "ns=5 event=RESET", _POP))

    def test_bounded_omission(self):
        rows = samples(
            _PUSH,
            *[_POP.replace("ns=7", f"ns={n}").replace("valid=1", "valid=0") for n in range(5, 100)],
            _POP.replace("ns=7", "ns=100"),
        )
        c = summarize(rows)
        self.assertEqual(97, c["consume"]["line"])
        self.assertEqual(95, c["omitted"] + len(c["not_consumed"]))
        self.assertLessEqual(len(json.dumps(c)), 2000)
