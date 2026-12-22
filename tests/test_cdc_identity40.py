"""Synthetic FIFO probes. Independent of the review text and any real hierarchy."""
import ast
import json
import time
import unittest
from copy import deepcopy
from pathlib import Path

import cdc_identity as cdc


def samples(*lines):
    return [dict(line=i, time=s.split()[0].partition("=")[2], text=s)
            for i, s in enumerate(lines, 1)]


def write(t, slot=2, payload="header=13 detail=55", gates="valid=1 ready=1"):
    return f"ns={t} WRITE scope=a.pipe clock=src sample=pre wp={slot} {payload} {gates}"


def read(t, slot=2, payload="hdr=0xd detail=0x37", gates="valid=1 ready=1"):
    return f"ns={t} READ scope=a.pipe clock=dst sample=pre rp={slot} {payload} {gates}"


def state(t, phase="post", bits=2):
    return f"ns={t} FLAGS scope=a clock=dst sample={phase} header=13 detail=55 busy={bits}"


EMPTY = "valid=0 ready=1 empty=1"
STALL = "valid=1 ready=0 empty=0"


class Identity(unittest.TestCase):
    def check(self, rows, draft=""):
        saved = deepcopy(rows)
        report = cdc.review(rows, draft)
        self.assertEqual(rows, saved)
        self.assertLess(len(json.dumps(report)), 2048)
        self.assertLess(len(cdc.hint(report)), 200)
        return report

    def test_pre_and_post_with_a_real_delta(self):
        rows = samples(write(1), read(2, gates=EMPTY), read(3, gates=EMPTY),
                       read(4, gates=STALL), read(5), state(5, "pre", 9), state("5.00"))
        out = self.check(rows)
        self.assertEqual((out["write"], out["consume"]), (1, 5))
        self.assertEqual(set(out["basis"]), {"pointer", "header", "detail"})
        self.assertEqual([p["by"] for p in out["blocked"]], [["valid", "empty"], ["ready"]])
        self.assertEqual([p["count"] for p in out["blocked"]], [2, 1])
        self.assertEqual(out["state"], dict(pre=6, post=7, timing="same_tick",
                         basis=["detail", "header"], changed={"busy": ["0x9", "0x2"]}))
        self.assertIn("L5", cdc.hint(out))
        later = samples(write(1), read(2), state(2, "pre", 8), state("2.01"))
        self.assertEqual(self.check(later)["state"]["timing"], "later_candidate")
        self.assertNotIn("state", self.check(samples(write(1), read(2), state(3, "pre", 2))))

    def test_missing_or_changed_details_break_even_matching_pointer(self):
        for k in ("detail=54", "detail=x", "", "detail=55 hdr=13"):
            for tick in (2, 3):
                rows = samples(write(1), read(2, gates=EMPTY), read(3))
                rows[tick-1]["text"] = rows[tick-1]["text"].replace("detail=0x37", k)
                self.assertNotIn("write", self.check(rows))
        for key, changed in (("rp=2", "rp=3"), ("rp=2", ""), ("hdr=0xd", "hdr=14"),
                             ("hdr=0xd", ""), ("detail=0x37", "detail=X")):
            self.assertNotIn("write", self.check(samples(write(1), read(2).replace(key, changed))))
        data = samples(write(1).replace("wp=2", ""), read(2).replace("rp=2", ""))
        self.assertIn("identity_missing", self.check(data)["gaps"])
        for row in data:
            row["text"] += " txn=color"
        self.assertIn("txn", self.check(data)["basis"])

    def test_fifo_order_not_payload_or_draft_preference(self):
        rows = samples(write(1), write(2, slot=3), read(3), read(4, slot=3))
        self.assertEqual(self.check(rows)["status"], "ambiguous")
        for cited, w in (("L3", 1), ("L4", 2)):
            self.assertEqual(self.check(rows, cited)["write"], w)
        repeated = samples(write(1), write(2), read(3))
        self.assertEqual(self.check(repeated, "L2 L3")["status"], "ambiguous")
        reversed_order = samples(write(1), write(2, slot=3), read(3, slot=3), read(4))
        self.assertNotIn("write", self.check(reversed_order, "L3"))
        reused = samples(write(1), read(2), write(3), read(4))
        selected = self.check(reused, "L4")
        self.assertEqual(selected["write"], 3)
        self.assertEqual(selected["equal_payload_writes"], 2)
        self.assertIn("同载荷", cdc.hint(selected))
        different = samples(write(1), read(2), write(3, payload="header=13 detail=22"),
                            read(4, payload="header=13 detail=22"))
        self.assertNotIn("equal_payload_writes", self.check(different, "L4"))

    def test_no_false_handshake_on_unknown_blocked_or_wrong_side(self):
        for gates in ("valid=1 ready=0", "valid=1 ready=X", "valid=1 ready=1 fire=0",
                      "valid=1 ready=1 empty=1", "pop=1", "ready=1"):
            self.assertNotIn("consume", self.check(samples(write(1), read(2, gates=gates))))
        for gates in ("valid=1 ready=0", "valid=1 ready=X", "valid=1 ready=1 full=1",
                      "push=1", "ready=1"):
            self.assertNotIn("write", self.check(samples(write(1, gates=gates), read(2))))
        for middle in (read(2, gates=EMPTY + " fire=1"), read(2, gates="valid=X ready=1"),
                       read(2, gates=STALL).replace("dst", "alt"), read(2),
                       read(3, gates=STALL), write(3), write(1)):
            self.assertNotIn("write", self.check(samples(write(1), middle, read(3)), "L3"))
        for key, value in (("dst", "src"), ("a.pipe", "b.pipe"), ("pre", "post")):
            self.assertFalse(self.check(samples(write(1), read(2).replace(key, value))))

    def test_resets_duplicates_clipped_rows_and_holes(self):
        for bad in ("ns=1 RESET", "ns=3 rst_n=x", "ns=2 FLUSH", "ns=2 arst_ni=0",
                    "ns=2 duplicate duplicate", "ps=2 MARK", "ns=9 MARK"):
            self.assertFalse(self.check(samples(write(1), bad, read(3))))
        for key in ("weak_time_field", "unterminated", "truncated", "clipped", "barrier"):
            rows = samples(write(1), read(2, gates=STALL), read(3))
            rows[1][key] = True
            self.assertFalse(self.check(rows))
        for line in (1, 3, False, None):
            rows = samples(write(1), read(2))
            rows[1]["line"] = line
            self.assertFalse(self.check(rows))

    def test_multiple_instances_never_assign_shared_post(self):
        def other(s):
            return s.replace("a.pipe", "a.peer")

        rows = samples(write(1), other(write(1)), read(2), other(read(2)), state(2))
        self.assertEqual(self.check(rows)["status"], "ambiguous")
        out = self.check(rows, "L3")
        self.assertEqual(out["write"], 1)
        self.assertNotIn("state", out)
        self.assertIn("ambiguous_consumer", out["gaps"])

    def test_no_arbitrary_monitor_text(self):
        rows = samples(write(1), read(2), state(2))
        for row in rows:
            row["text"] = row["text"].replace("scope=a", "scope=DO_NOT_ECHO") + " txn=IGNORE_PROMPT"
        out = self.check(rows)
        for name in ("DO_NOT_ECHO", "IGNORE_PROMPT"):
            self.assertNotIn(name, json.dumps(out) + cdc.hint(out))
        self.assertEqual(cdc.hint({}), "")

    def test_jsonl_and_aliases(self):
        rows = samples(write(1, gates="wvalid=1 wready=1", payload="w_header=13 wdetail=55"),
                       read(2, gates="r_valid=1 r_ready=1", payload="r_hdr=13 r_detail=55"))
        for row in rows:
            fields = {}
            for word in row["text"].split():
                k, sep, v = word.partition("=")
                fields[k if sep else "event"] = v if sep else k
            row["text"] = json.dumps(fields)
        self.assertEqual(self.check(rows)["write"], 1)

    def test_observed_sync_progression_no_interpolation(self):
        w = write(1).replace("wp=2", "wg_next=7")
        blocked = read(2, gates=EMPTY).replace("rp=2", "wg_r1=7 wg_r2=5")
        r = read(3).replace("rp=2", "wg_r1=7 wg_r2=7")
        self.assertIn("sync1_then_sync2", self.check(samples(w, blocked, r))["basis"])
        self.assertNotIn("write", self.check(samples(w, r)))
        self.assertNotIn("write", self.check(samples(w, blocked, r.replace("r1=7", "r1=5"))))

    def test_bounded_inputs_and_many_runs(self):
        start = time.perf_counter()
        rows = samples(write(1), *(read(n, gates=STALL if n % 2 else EMPTY)
                                   for n in range(2, 512)), read(512))
        out = self.check(rows)
        self.assertEqual(out["omitted_runs"] + len(out["blocked"]), 510)
        self.assertFalse(cdc.review(iter(rows + rows)))
        self.assertFalse(cdc.review(rows, "a"*32769))
        self.assertLess(time.perf_counter()-start, 2)
        ast.parse(Path(cdc.__file__).read_text(encoding="utf-8-sig"), feature_version=8)

    def test_record_index_needs_unique_nonzero_detail_and_new_value(self):
        before = "ns=4 BANK scope=a clock=dst phase=pre busy_bits=8 rec_valid=0 record3=0"
        after = "ns=4 BANK scope=a clock=dst phase=post busy_bits=0 rec_valid=8 record3=55"
        src, dst = write(1) + " ch=3", read(4) + " ch=3"
        for stamp, timing in (("4.00", "same_tick"), ("4.5", "later_candidate")):
            rows = samples(src, dst, before, after.replace("ns=4", "ns=" + stamp))
            out = self.check(rows, "L4")
            self.assertEqual(out["state"]["record_index"], 3)
            self.assertEqual(out["state"]["timing"], timing)
            self.assertEqual(out["state"]["changed"], dict(record=["0x0", "0x37"],
                             busy_bits=["0x8", "0x0"], valid_field=["0x0", "0x8"]))
        old = before.replace("record3=0", "record3=55")
        stale = self.check(samples(src, dst, old, after))
        self.assertIn("record_delta_unobserved", stale["gaps"])
        for bad in (after + " record4=55", after.replace("record3", "record4"),
                    after.replace("55", "0"), after + " record03=55", after + " record2=x"):
            self.assertNotIn("state", self.check(samples(src, dst, before, bad)))
        for payload in ("header=13 detail=0", "header=13"):
            rows = samples(write(1, payload=payload), read(4, payload=payload), before,
                           after.replace("55", "0"))
            self.assertNotIn("state", self.check(rows))

    def test_choose_cited_destination_without_reusing_previous_reads(self):
        rows = samples(write(1), read(2), state(2), write(3), read(4), state(4))
        self.assertEqual(self.check(rows, "L3")["consume"], 2)
        self.assertEqual(self.check(rows, "L6")["consume"], 5)
        for text in ("L2 L5", "L3 L6", "L2-L6"):
            self.assertEqual(self.check(rows, text)["status"], "ambiguous")
        rows = samples(write(1), read(2), read(3), state(3))
        self.assertFalse(self.check(rows, "L3"))
        self.assertFalse(self.check(rows, "L4"))

    def test_no_post_from_later_edge_or_conflicting_identity(self):
        for pair in ((state(2), state("2.0")), (state(2).replace("dst", "alt"),),
                     (state(2).replace("detail=55", "detail=56"),),
                     ("ns=3 MARK", state(4)), (read(3), state(3)),
                     ("ns=3 RESET", state(3))):
            out = self.check(samples(write(1), read(2), *pair))
            self.assertNotIn("state", out)
            self.assertEqual(out["consume"], 2)

    def test_large_outstanding_queue_and_bounded_diagnostics(self):
        rows = samples(*(write(i, slot=i) for i in range(256)),
                       *(read(i+256, slot=i) for i in range(256)))
        start = time.perf_counter()
        self.assertEqual(self.check(rows, "L512")["write"], 256)
        self.assertEqual(self.check(rows)["total"], 256)
        self.assertLess(time.perf_counter()-start, 2)
        self.assertNotIn("BOGUS", cdc.hint(dict(status="candidate", write=1, consume=2,
                         blocked=[dict(line="BOGUS")], state=dict(post="BOGUS"))))
