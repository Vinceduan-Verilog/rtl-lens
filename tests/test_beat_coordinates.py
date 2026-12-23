"""Same-time pointers must never change row evidence or count sampled edges."""

import unittest

import event_table
import protocol
import test_timeline43 as timeline
from test_beats45 import sample


class BeatCoordinates(unittest.TestCase):
    setUp = timeline.Timeline.setUp
    attach = timeline.Timeline.attach
    ask = timeline.Timeline.ask
    check_samples = timeline.Timeline.check_samples

    def views(self, records):
        self.attach("".join(records))
        timeline = self.ask(timeline=True)
        self.check_samples(timeline, records, range(1, len(records) + 1))
        summary = timeline["landmarks"]["beats"]
        page = self.ask(beats=True)
        self.assertEqual(summary["rows"], page["rows"])
        self.assertEqual(summary.get("same_time_lines"), page.get("same_time_lines"))
        return summary

    def test_independent_pre_ports_and_post_observations_on_sparse_log(self):
        records = [
            sample("7.0", "valid=1 ready=1 txn=a", "INPUT"),
            sample(7, "valid=1 ready=0 txn=b", "OUTPUT"),
            sample("7.000", "valid=1 ready=1 done=1", "STATUS", phase="post"),
            sample(19, "valid=1", "SOURCE"),
            sample(19, "ready=1", "SINK"),
            sample(37, "busy=0", "STATUS", phase="post"),
            sample(37, "a_valid=1 a_ready=1 b_valid=1 b_ready=1", "PORTS"),
        ]
        table = self.views(records)
        self.assertEqual(table["same_time_lines"], [
            dict(pre=[1, 2], post=[3]), dict(pre=[4, 5]), dict(pre=[7], post=[6])])
        self.assertIn("go:default txn=a", table["rows"][0])
        self.assertIn("wait:default txn=b", table["rows"][1])
        self.assertIn("go:a,b", table["rows"][6])
        self.assertFalse(any("go:" in row for row in table["rows"][2:6]))
        self.assertIn("Don't count pre/post as edges", table["scope"])
        self.assertIn("No period from gaps/GCD", table["scope"])
        self.assertEqual(set(table), {"scope", "rows", "omitted", "same_time_lines"})

    def test_no_rounding_or_cross_scope_edge_instance_or_cycle_matches(self):
        t = "7.000000000000000001"
        base = "edge=pos inst_id=1 epoch=3 cycle=8"
        rows = [sample(t, "valid=1 ready=0 " + base)]
        for suffix, kwargs in [
                (base, dict(clock="other")), (base, dict(scope="d.io.next")),
                (base.replace("pos", "neg"), {}), (base.replace("edge=pos ", ""), {}),
                (base.replace("id=1", "id=2"), {}), (base.replace("epoch=3", "epoch=4"), {}),
                (base.replace("cycle=8", "cycle=9"), {}), (base.replace("inst_id=1 ", ""), {})]:
            rows.append(sample(t, "done=1 " + suffix, phase="post", **kwargs))
        rows.append(sample("7.000000000000000002", "done=0 " + base, phase="post"))
        self.assertNotIn("same_time_lines", self.views(rows))
        rows.insert(2, sample(t, "cycle=8 epoch=3 inst_id=1 edge=pos busy=0", phase="post"))
        self.assertEqual(self.views(rows)["same_time_lines"], [dict(pre=[1], post=[3])])

    def test_only_visible_lines_and_no_guard_raw_or_unknown_context(self):
        a = sample(4, "valid=1 ready=1", "IN")
        b = sample(4, "valid=1 ready=0", "IN")
        c = sample(4, "done=1", "FLAGS", phase="post")
        self.attach(a + b + c)
        page = self.ask(beats=True, lines=[1, 3])
        self.assertEqual(page["same_time_lines"], [dict(pre=[1], post=[3])])
        self.assertNotIn("go:", page["rows"][0])
        last = self.ask(beats=True, limit=2)
        self.assertEqual(last["same_time_lines"], [dict(pre=[2], post=[3])])
        self.assertNotIn("same_time_lines", self.ask(beats=True, lines=[3]))
        for extra in (sample(4, "rst_n=0", "MARK", scope="d"), "ns=4 malformed\n"):
            self.attach(a + c + extra)
            page = self.ask(beats=True, lines=[1, 2])
            self.assertNotIn("same_time_lines", page)
            self.assertTrue(all("check:peer" in row for row in page["rows"]))
        rows = [s.replace("scope=", "inst_id=X scope=") for s in (a, c)]
        self.assertNotIn("same_time_lines", self.views(rows))

    def test_byte_pagination_never_points_to_the_previous_page(self):
        fields = ("data", "addr", "payload", "expected", "actual", "status", "count")
        values = " ".join(key + "=0x" + "a" * 24 for key in fields)
        self.attach(sample(5, values, "WIDE") + sample(5, "valid=1 ready=1", "INPUT")
                    + sample(5, "done=1", "STATUS", phase="post"))
        capture = self.reader.capture
        args = dict(beats=True)
        full = event_table.query(capture, args, protocol.MAX_BYTES)
        self.assertEqual(full.pop("same_time_lines"), [dict(pre=[1, 2], post=[3])])
        page = event_table.query(capture, args, event_table._size(full) + 127)
        self.assertEqual(page["rows"], full["rows"][1:])
        self.assertEqual(page["same_time_lines"], [dict(pre=[2], post=[3])])
        previous = self.ask(**page["next_call"]["arguments"])
        self.assertEqual(previous["rows"], full["rows"][:1])
        self.assertNotIn("same_time_lines", previous)

    def test_budget_drops_index_before_any_row_in_either_view(self):
        for control in ("", " start=1"):
            self.attach(sample(1, "valid=1 ready=1" + control) + sample(1, "done=1", phase="post"))
            for args in (dict(timeline=True), dict(beats=True)):
                capture = self.reader.capture
                full = event_table.query(capture, args, protocol.MAX_BYTES)
                size = event_table._size(full) + 128
                if "timeline" in args:
                    # The caller fits landmarks as a standalone JSON object.
                    size += 1
                    table = full["landmarks"]["beats"]
                    self.assertEqual("pre_high" in full["landmarks"], bool(control))
                else:
                    table = full
                self.assertEqual(event_table.query(capture, args, size), full)
                self.assertEqual(table.pop("same_time_lines"), [dict(pre=[1], post=[2])])
                self.assertEqual(event_table.query(capture, args, size - 1), full)
