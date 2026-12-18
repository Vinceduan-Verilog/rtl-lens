"""Independent, synthetic FIFO monitor records for the cited-line review."""

import json
import unittest
from copy import deepcopy

from reverse_transaction import trace


def write(tick, slot, controls="valid=1 ready=1", data="0x21"):
    return (f"ns={tick} WRITE scope=node.rx edge=src phase=pre {controls} "
            f"wp={slot} wdata={data}")


def read(tick, slot, controls="valid=1 ready=1", data="33"):
    return (f"ns={tick} READ scope=node.rx edge=dst phase=pre {controls} "
            f"rp={slot} rdata={data}")


def post(tick):
    return f"ns={tick} FLAGS scope=node clock=dst phase=post done=1"


def rows(*lines):
    return [dict(line=i, time=text.split()[0].split("=")[-1], text=text)
            for i, text in enumerate(lines, 1)]


STALL = "valid=1 ready=0"


class ReverseTests(unittest.TestCase):
    def review(self, data, refs=(), **kwargs):
        old = deepcopy((data, refs))
        result = trace(iter(data), refs, **kwargs)
        self.assertEqual(old, (data, refs))
        self.assertLessEqual(len(json.dumps(result).encode()), 3000)
        return result

    def test_cited_pre_and_post_win_over_later_identical_traffic(self):
        data = rows(
            write(1, 0), read(2, 0), post(2),
            write(3, 1), read(4, 1, "valid=0 ready=1 empty=1"), read(5, 1, STALL),
            read(6, 1), post("6.0"), write(7, 1), read(8, 1), post(8),
        )
        for refs, anchor in [([7], None), ([8], None), ([7, 8, 10], None),
                             ([10, 11], 8), ([6], None), ([], 7)]:
            with self.subTest(refs=refs, anchor=anchor):
                out = self.review(data, refs, anchor=anchor)
                self.assertEqual(out["status"], "candidate", out)
                self.assertEqual(out["write"]["line"], 4)
                self.assertEqual(out["write"]["data"], "0x21")
                self.assertEqual(out["consume"]["line"], 7)
                self.assertEqual(out["post"]["time"], "6.0")
                self.assertEqual(out["post"]["done"], 1)
                self.assertEqual([p["line"] for p in out["not_consumed"]], [5, 6])
                self.assertEqual(out["missing_lines"], sorted(set(range(4, 9)) - set(refs)))
                self.assertEqual(out["basis"], ["wp=rp"])
        both = self.review(data, [7, 10])
        self.assertTrue(both["partial"])
        self.assertNotIn("consume", both)
        self.assertEqual({p["line"] for p in both["anchor_candidates"]}, {7, 10})
        self.assertEqual({}, self.review(data))
        self.assertEqual({}, self.review(data, [1]))

    def test_distinguish_outstanding_items_without_data_similarity(self):
        data = rows(
            write(1, 2) + " txn=one", write(2, 3) + " txn=two",
            read(3, 2) + " txn=one", read(4, 3, STALL) + " txn=two",
            read(5, 3) + " txn=two", post(5),
        )
        self.assertEqual(self.review(data, [3])["write"]["line"], 1)
        second = self.review(data, [6])
        self.assertEqual(second["write"]["line"], 2)
        self.assertEqual(second["basis"], ["txn", "wp=rp"])
        self.assertEqual(second["not_consumed"][0]["line"], 4)
        self.assertEqual(second["write"]["clock"], "src")
        self.assertEqual(second["consume"]["clock"], "dst")

    def test_sibling_event_and_post_require_destination_domain(self):
        event = "ns=3 EVENT scope=node.status clock=dst phase=pre ch=5"
        state = post("3.00").replace("scope=node", "scope=node.status")
        data = rows(write(1, 0) + " ch=5", read(2, 0, STALL) + " ch=5",
                    read(3, 0) + " ch=5", event, state,
                    write(4, 0), read(5, 0), post(5))
        for line in (4, 5):
            out = self.review(data, anchor=line)
            self.assertEqual(out["write"]["line"], 1)
            self.assertEqual(out["not_consumed"][0]["line"], 2)
            self.assertEqual(out["consume"]["line"], 3)
            self.assertEqual(out["post"]["line"], 5)
            self.assertTrue(out["partial"])
            self.assertIn("scope", str(out["gaps"]))
        for old, new in (("dst", "other"), ("node.status", "else.status"), ("ch=5", "ch=0")):
            changed = deepcopy(data)
            changed[3]["text"] = event.replace(old, new)
            self.assertNotIn("consume", self.review(changed, anchor=4))
        # Another FIFO on the same destination edge needs independent evidence.
        other = read(3, 0).replace("node.rx", "node.peer")
        multiple = rows(write(1, 0), read(3, 0), other, event, state)
        self.assertNotIn("consume", self.review(multiple, anchor=4))
        multiple[1]["text"] += " ch=5"
        multiple[2]["text"] += " ch=6"
        self.assertEqual(self.review(multiple, anchor=4)["consume"]["line"], 2)

    def test_wrap_requires_a_fresh_write_and_known_clocks(self):
        previous = [write(1, 0), read(2, 0), write(3, 1), read(4, 1)]
        for suffix in ([], [write(5, 0, STALL)], [write(5, 0)]):
            data = rows(*previous, *suffix, read(6, 0), post(6))
            expected = 5 if suffix == [write(5, 0)] else None
            self.assertEqual(self.review(data, anchor=len(data)).get("write", {}).get("line"),
                             expected)
        for history in (
            [write(1, 0) + " txn=old", write(2, 0) + " txn=new"],
            [write(1, 0) + " txn=new", read(2, 0) + " txn=old"],
            [write(1, 1).replace("src", "different"), write(2, 0) + " txn=new"],
            [write(1, 0) + " txn=new", read(2, 0, STALL).replace("dst", "different")],
        ):
            out = self.review(rows(*history, read(3, 0) + " txn=new", post(3)), [3])
            self.assertTrue(out["partial"], history)
            self.assertNotIn("write", out)

    def test_synchronizer_progress_and_reversion(self):
        w = write(1, 1).replace("wp=1", "wg_next=2")
        first = read(2, 1, "valid=0 ready=1 empty=1").replace("rp=1", "wg_r1=2 wg_r2=0")
        blocked = read(3, 1, STALL).replace("rp=1", "wg_r1=2 wg_r2=2")
        last = read(4, 1).replace("rp=1", "wg_r1=2 wg_r2=2")
        out = self.review(rows(w, first, blocked, last, post(4)), [4])
        self.assertEqual(out["write"]["line"], 1)
        self.assertIn("sync1", str(out["basis"]))
        for line in (first.replace("r1=2", "r1=0"), first.replace("r2=0", "r2=2")):
            self.assertNotIn("write", self.review(rows(w, line, blocked, last, post(4)), [4]))
        rollback = blocked.replace("r1=2", "r1=0")
        self.assertNotIn("write", self.review(rows(w, first, rollback, last, post(4)), [4]))

    def test_wait_stops_at_reuse_or_a_conflicting_edge(self):
        data = rows(read(1, 0, "valid=0 ready=1 empty=1"), write(2, 0),
                    read(3, 0, STALL), read(4, 0), post(4))
        out = self.review(data, [3])
        self.assertEqual([p["line"] for p in out["not_consumed"]], [3])
        self.assertEqual(out["write"]["line"], 2)
        for conflict in (write("3.5", 0), read(3, 0), read("3.5", 0, "valid=X ready=1")):
            data = rows(write(2, 0), read(3, 0, STALL), conflict, read(4, 0), post(4))
            self.assertNotIn("consume", self.review(data, anchor=2))
        rising = read(3, 0).replace("edge=dst", "clock=dst edge=posedge")
        falling = post(3) + " edge=negedge"
        self.assertNotIn("consume", self.review(rows(write(2, 0), rising, falling), [3]))
        data = rows(write(2, 0), read(3, 0, STALL) + " ch=1", read(4, 0) + " ch=2")
        self.assertNotIn("write", self.review(data, [3]))

    def test_duplicate_slot_or_payload_cannot_select_writer(self):
        overlap = self.review(rows(write(1, 2), write(2, 2), read(3, 2), post(3)), [1, 3])
        self.assertTrue(overlap["partial"])
        self.assertNotIn("write", overlap)
        self.assertEqual({w["line"] for w in overlap["write_candidates"]}, {1, 2})
        # A repeated pop without another push cannot recycle the same observation.
        twice = self.review(rows(write(1, 2), read(2, 2), read(3, 2)), [3])
        self.assertNotIn("write", twice)
        w = write(1, 2).replace("wp=2", "")
        r = read(2, 2).replace("rp=2", "")
        for suffix in ("", " id=3", " txn=X", " token=unknown"):
            out = self.review(rows(w + suffix, r + suffix, post(2)), anchor=2)
            self.assertNotIn("write", out)
            self.assertTrue(out["partial"])
        for suffix in (" token=chart", " txn=17", " tag=step"):
            self.assertEqual(self.review(rows(w + suffix, r + suffix), [2])["write"]["line"], 1)

    def test_unstable_rows_stop_linkage(self):
        for bad in (
            "ns=2 RESET", "ns=2 event=FLUSH", "ns=2 fifo_reset_i=1", "ns=2 rst_n=X",
            "ns=2 flush=1", "ns=2 malformed duplicate duplicate", "ps=2 MARK",
            "ns=5 MARK", "t=2 MARK", read(2, 7, "ready=X valid=1"),
            read(2, 7, "valid=1 ready=1 ready=1"), read(2, 7) + " wp=7",
        ):
            with self.subTest(bad=bad):
                out = self.review(rows(write(1, 7), bad, read(3, 7), post(3)), anchor=3)
                self.assertTrue(out["partial"])
                self.assertNotIn("write", out)
        for marker in ("weak_time_field", "clipped", "unterminated"):
            for i in range(3):
                data = rows(write(1, 7), read(2, 7), post("2.00"))
                data[i][marker] = True
                out = self.review(data, anchor=2)
                self.assertNotIn("write", out)
                if i:
                    self.assertNotIn("consume", out)

    def test_disagreement_is_retained_for_inspection(self):
        for bad in (
            read(2, 0, STALL, data=99), read(2, 1, STALL),
            read(2, 0, STALL) + " txn=other",
        ):
            out = self.review(rows(write(1, 0), bad, read(3, 0), post(3)), [4])
            self.assertNotIn("write", out)
            self.assertTrue(out["partial"])
            self.assertEqual(out["write_candidates"][0]["line"], 1)
        mismatch = self.review(rows(write(1, 0), read(3, 0, data=99), post(3)), [2])
        self.assertEqual(mismatch["consume"]["data"], "0x63")
        self.assertEqual(mismatch["write_candidates"][0]["data"], "0x21")
        self.assertTrue(any("payload" in s for s in mismatch["gaps"]))

    def test_no_read_from_post_unknown_or_blocked_gates(self):
        for line in (
            read(2, 0, STALL), read(2, 0, "ready=1"), read(2, 0, "pop=1"),
            read(2, 0, "empty=1 pop=1"), read(2, 0, "valid=1 ready=1 fire=0"),
            read(2, 0, "valid=1 ready=1 wready=1"), read(2, 0) + " sample=post",
            read(2, 0).replace("pre", "post"), read(2, 0).replace("dst", "posedge"),
            read(2, 0) + " stage=post", read(2, 0).replace("edge=dst", "clock=dst edge=0"),
            read(2, 0).replace("READ", "ASSERTION_FAILED"),
            read(2, 0).replace("READ", "SVA_ANTECEDENT"), read(2, 0) + " severity=ERROR",
        ):
            with self.subTest(line=line):
                out = self.review(rows(write(1, 0), line, post(2)), anchor=2)
                self.assertTrue(out["partial"])
                self.assertNotIn("consume", out)
        for blocked in ("push=1 full=1", "valid=1 ready=1 fire=0", STALL):
            out = self.review(rows(write(1, 0, blocked), read(2, 0), post(2)), [2])
            self.assertNotIn("write", out)
        out = self.review(rows(write(1, 0, "push=1 full=0"),
                               read(2, 0, "pop=1 empty=0"), post(2)), [3])
        self.assertEqual(out["status"], "candidate")

    def test_concurrent_probes_cannot_be_joined(self):
        conflict = rows(write(1, 3), read(2, 3), read("2.0", 3, STALL), post(2))
        self.assertNotIn("consume", self.review(conflict, [2]))
        self.assertNotIn("write", self.review(rows(write(1, 3), read(1, 3), post(1)), [3]))
        for field in ("dst", "node"):
            wrong = rows(write(1, 3), read(2, 3), post(2).replace(field, "other"))
            self.assertNotIn("consume", self.review(wrong, [3]))
        later = self.review(rows(write(1, 3), read(2, 3), post(3)), [3])
        self.assertNotIn("consume", later)
        self.assertEqual(later["consume_candidates"][0]["line"], 2)
        reversed_order = self.review(rows(write(1, 0), post(2), read(2, 0)), [2])
        self.assertEqual(reversed_order["consume"]["line"], 3)
        sibling = read(2, 3).replace("node.rx", "node.tx")
        peers = rows(write(1, 3), read(2, 3), sibling, post(2))
        self.assertNotIn("consume", self.review(peers, [4]))
        self.assertEqual(self.review(peers, [2], anchor=4)["consume"]["line"], 2)

    def test_unlabeled_and_json_rows(self):
        plain = rows(write(1, 3).replace("WRITE", ""), read(2, 3).replace("READ", ""), post(2))
        self.assertEqual(self.review(plain, [2])["write"]["line"], 1)
        for p in plain:
            fields = {}
            for word in p["text"].split():
                key, sep, value = word.partition("=")
                if sep:
                    fields[key] = int(value) if value.isdecimal() else value
                else:
                    fields["event"] = key
            p["text"] = json.dumps(fields)
        self.assertEqual(self.review(plain, [2])["status"], "candidate")
        for token in (None, ["a"], {}, "X"):
            changed = deepcopy(plain)
            changed[0]["text"] = json.dumps(dict(json.loads(changed[0]["text"]), txn=token))
            self.assertNotIn("write", self.review(changed, [2]))

    def test_bound_and_physical_lines(self):
        data = rows(write(1, 0), read(2, 0), post(2), *["ns=4 MARK"] * 512)
        for anchor in (1, 2, 3, False, 999, -1):
            result = self.review(data, [2], anchor=anchor)
            self.assertTrue(result["partial"])
            self.assertNotIn("consume", result)
        for line in (None, True, 1, 4):
            data = rows(write(1, 0), read(2, 0))
            data[1].update(line=line, byte=2)
            self.assertNotIn("consume", self.review(data, anchor=2))
        data = rows(write(1, 0), *(read(i, 0, STALL) for i in range(2, 511)),
                    read(511, 0), post(511))
        out = self.review(data, [511, 510])
        self.assertTrue(out["partial"])
        self.assertEqual(out["not_consumed_omitted"] + len(out["not_consumed"]), 509)
        self.assertIn(510, [p["line"] for p in out["not_consumed"]])
        for p in data:
            p["text"] += " txn=" + "a" * 128 + " tag=" + "b" * 60 + " token=" + "c" * 60
        self.assertTrue(self.review(data, [511])["truncated"])
