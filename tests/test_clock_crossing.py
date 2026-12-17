"""Two-domain sampled status path, using only the public synthetic capture."""

import json
import unittest
from copy import deepcopy
from pathlib import Path

from clock_crossing import crossing
from evidence import Source

DEMO = Path(__file__).resolve().parents[1] / "dev" / "ownership" / "crossing.txt"


def sample():
    page = Source(DEMO).query(limit=64)
    assert not page["partial"] and not page["truncated"]
    return page["rows"]


def replace(rows, line, old, new):
    row = rows[line - 1]
    assert old in row["text"]
    row["text"] = row["text"].replace(old, new)


def move(rows, line, time):
    row = rows[line - 1]
    replace(rows, line, "ns=" + row["time"], "ns=" + time)
    row["time"] = time


class CrossingTests(unittest.TestCase):
    def partial(self, rows, message=None):
        out = crossing(rows)
        self.assertEqual(out["status"], "partial", out)
        self.assertTrue(out["gaps"])
        self.assertNotIn("outcome", out)
        if message:
            self.assertIn(message, out["gaps"][0])
        return out

    def test_public_capture(self):
        rows = sample()
        before = deepcopy(rows)
        out = crossing(rows)
        self.assertEqual(before, rows)
        self.assertLess(len(json.dumps(out)), 2560)
        self.assertEqual((out["status"], out["gaps"], out["outcome"]), ("complete", [], "error"))
        self.assertEqual((out["link"], out["txn"], out["anchor"]), ("result", "work8", 17))
        self.assertEqual((out["source_domain"], out["destination_domain"]), ("core", "bus"))
        self.assertEqual((out["ch"], out["bit"], out["mask"]), (10, 2, "0x4"))
        events = out["events"]
        self.assertEqual(out["source_time"], rows[out["anchor"] - 1]["time"])
        self.assertEqual(events["source_pre"]["code"], "0x0")
        self.assertEqual(events["source_post"]["code"], "0x5")
        self.assertEqual(events["capture_post"]["code"], "0x5")
        self.assertEqual(events["write_pre"]["token"], "0x1a")
        self.assertEqual(events["read_pre"]["detail"], "0x805")
        self.assertEqual(events["update_post"]["error"], "0x4")
        self.assertEqual(events["pre_update_busy"]["data"], "0x4")
        self.assertEqual(events["poll_busy"]["data"], "0x0")
        self.assertEqual(events["poll_error"]["reg"], "0x28")
        self.assertEqual(events["poll_error"]["data"], "0x4")
        for name, point in events.items():
            self.assertEqual(rows[point["line"] - 1]["time"], point["time"], name)
        self.assertEqual(crossing(rows[:17])["status"], "no_match")
        self.assertEqual(crossing(rows, txn="other")["status"], "no_match")

    def test_done_without_error_capture_or_valid_code(self):
        rows = sample()
        for row in rows:
            for old, new in [
                ("fault=1", "fault=0"),
                ("code=0x5", "code=0"),
                ("token=0x1a", "token=0xa"),
                ("detail=0x805", "detail=0"),
            ]:
                row["text"] = row["text"].replace(old, new)
        replace(rows, 30, "valid=1 code=0", "valid=0 code=xx")
        replace(rows, 30, "done=0 error=0x4", "done=0x4 error=0")
        replace(rows, 32, "data=0", "data=0x4")
        replace(rows, 33, "data=0x4", "data=0")
        self.partial(rows)
        rows = [row for row in rows if "CDC_CAPTURE" not in row["text"]]
        out = crossing(rows)
        self.assertEqual((out["status"], out["outcome"]), ("complete", "done"))
        self.assertNotIn("capture_post", out["events"])
        self.assertNotIn("code", out["events"]["update_post"])

    def test_missing_duplicate_and_untrusted_tags(self):
        original = sample()
        for i, row in enumerate(original):
            if "CDC_" not in row["text"]:
                continue
            with self.subTest(line=i + 1):
                self.partial(original[:i] + [row] + original[i:])
                if i + 1 != 29:  # The same-edge poll is optional.
                    self.partial(original[:i] + original[i + 1 :])
                for field in ("domain", "sample", "link", "txn"):
                    rows = deepcopy(original)
                    replace(rows, i + 1, field + "=", "other=")
                    self.partial(rows)
        for old, new in (("ch=10", "ch=10 ch=9"), ("anchor=17", "anchor=0")):
            rows = deepcopy(original)
            replace(rows, 18, old, new)
            self.partial(rows)
        rows = deepcopy(original)
        rows[-1]["clipped"] = True
        self.partial(rows, "Clipped")

    def test_equal_payload_different_identity(self):
        rows = sample()
        for name in ("link", "txn"):
            other = deepcopy(rows)
            for row in other:
                row["text"] = row["text"].replace(name + "=", name + "=other")
            combined = [row for pair in zip(rows, other) for row in pair]
            self.assertEqual(crossing(combined), crossing(rows))
            self.assertEqual(
                crossing(combined, **{name: "other" + crossing(rows)[name]}), crossing(other)
            )
            self.partial(rows[:27] + other[27:])

    def test_edge_order_and_clock_identity(self):
        for line, stamp in [
            (19, "23.1"),
            (21, "23"),
            (24, "28"),
            (25, "27"),
            (26, "28"),
            (27, "30"),
            (28, "32"),
            (30, "35"),
            (31, "34"),
        ]:
            with self.subTest(line=line):
                rows = sample()
                move(rows, line, stamp)
                self.partial(rows)
        rows = sample()
        move(rows, 25, "27.000000000000000001")
        self.assertEqual(crossing(rows)["status"], "complete")
        rows[24]["time"] = ""
        self.partial(rows, "Missing time")
        rows = sample()
        replace(rows, 26, "ns=", "ps=")
        self.partial(rows, "Mixed")
        rows = sample()
        replace(rows, 25, "domain=bus", "domain=core")
        self.partial(rows, "destination domain")
        rows = sample()
        replace(rows, 26, "domain=bus", "domain=extra")
        self.partial(rows, "Unexpected domain")

    def test_field_mismatches(self):
        original = sample()
        for line, old, new in [
            (18, "fault=1", "fault=x"),
            (18, "ch=10", "ch=11"),
            (19, "sample=post", "sample=pre"),
            (21, "fault=1", "fault=0"),
            (22, "code=0x5", "code=0x6"),
            (22, "valid=1", "valid=0"),
            (23, "ready=1", "ready=0"),
            (23, "ch_bits=4", "ch_bits=256"),
            (23, "valid=1", "valid=0"),
            (23, "code=0x5", "code=0"),
            (24, "ptr=6", "ptr=7"),
            (25, "s2=2", "s2=6"),
            (26, "empty=1", "empty=0"),
            (26, "s2=6", "s2=2"),
            (27, "valid=1", "valid=0"),
            (27, "empty=0", "empty=1"),
            (28, "busy=1", "busy=0"),
            (28, "ch=10", "ch=2"),
            (28, "fault=1", "fault=0"),
            (28, "detail=0x805", "detail=5"),
            (28, "token=0x1a", "token=0xa"),
            (28, "ready=1", "ready=0"),
            (28, "error=0", "error=4"),
            (29, "data=0x4", "data=0"),
            (30, "code=0x5", "code=0x6"),
            (30, "width=8", "width=2"),
            (30, "base=8", "base=0"),
            (30, "done=0", "done=0x4"),
            (30, "error=0x4", "error=0x8"),
            (30, "error_reg=0x28", "error_reg=0x20"),
            (31, "ready=1", "ready=0"),
            (31, "reg=0x20", "reg=0x24"),
            (32, "err=0", "err=1"),
            (32, "reg=0x24", "reg=0x28"),
            (33, "reg=0x28", "reg=0x2c"),
            (33, "data=0x4", "data=0x104"),
            (33, "data=0x4", "data=2"),
            (33, "sample=pre", "sample=post"),
        ]:
            with self.subTest(line=line, before=old, after=new):
                rows = deepcopy(original)
                replace(rows, line, old, new)
                self.partial(rows)
        rows = deepcopy(original)
        for line in (23, 28):
            replace(rows, line, "token=0x1a", "token=0xa")
        self.partial(rows, "Token layout")

    def test_optional_source_metadata_and_independent_bits(self):
        rows = sample()
        replace(rows, 18, "anchor=17 ch=10 ", "")
        replace(rows, 23, " ch_bits=4", "")
        replace(rows, 28, "done=0", "done=0x8")
        replace(rows, 30, "error=0x4", "error=0x5")
        replace(rows, 33, "data=0x4", "data=0x84")
        out = crossing(rows)
        self.assertEqual(out["status"], "complete")
        self.assertNotIn("anchor", out)
        self.assertEqual(out["ch"], 10)

    def test_reset_and_later_reads(self):
        rows = sample()
        reset = {"line": 34, "time": "34", "text": "ns=34 CDC_RESET link=result"}
        self.partial(rows[:28] + [reset] + rows[28:], "Reset")
        other = dict(reset, text="ns=34 CDC_RESET link=other")
        self.assertEqual(crossing(rows[:28] + [other] + rows[28:]), crossing(rows))
        self.partial(rows[:30] + rows[31:], "busy")
        rows.append(dict(rows[-1], line=34))
        move(rows, 34, "41")
        self.assertEqual(crossing(rows)["status"], "complete")
        replace(rows, 34, "data=0x4", "data=0")
        stopped = self.partial(rows, "line 34")["stopped_at"]
        self.assertEqual((stopped["reg"], stopped["data"]), ("0x28", "0x0"))


if __name__ == "__main__":
    unittest.main()
