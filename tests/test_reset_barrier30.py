"""Regression tests for explicit and unmarked reset boundaries."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import protocol
from clock_crossing import crossing
from consumption_review import check
from evidence import Source
from reset_barrier import affects
from reverse_transaction import trace
from sampled_cdc import summarize
from transaction_trace import trace as replay

_WRITE = "ns=1 WRITE scope=ip.q clock=in sample=pre valid=1 ready=1 wp=3 txn=A data=8"
_READ = "ns=3 READ scope=ip.q clock=out sample=pre valid=1 ready=1 rp=3 txn=A data=8"
_ACCEPT = "ns=1 ACCEPT id=1 slot=3 stream=0\n"
_PICK = "ns=3 PICK slot=3 busy=0\n"
_DEMO = Path(__file__).resolve().parents[1] / "dev" / "ownership"


def rows(*texts):
    return [dict(line=i, time=s.split()[0].partition("=")[2], text=s)
            for i, s in enumerate(texts, 1)]


class ResetBoundaryTests(unittest.TestCase):
    def capture(self, text, suffix="log", **maps):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        path = Path(root.name, "fixture." + suffix)
        path.write_bytes(text.encode())
        paths = {}
        for name, rules in maps.items():
            paths[name] = path.with_name(name)
            paths[name].write_bytes(rules.encode())
        reader = SimpleNamespace()
        protocol.attach(reader, path, **paths)
        return reader

    def blocked(self, data, anchor):
        crossing = summarize(data)
        self.assertNotIn("consume", crossing)
        self.assertNotEqual(crossing.get("status"), "observed")
        result = trace(data, [anchor], anchor=anchor)
        self.assertNotIn("write", result)
        self.assertNotIn("write_candidates", result)

    def correlated(self, data, anchor, write=1):
        crossing = summarize(data)
        self.assertEqual(crossing["status"], "observed")
        self.assertEqual(crossing["write"]["line"], write)
        self.assertEqual(trace(data, [anchor], anchor=anchor)["write"]["line"], write)

    def test_active_unknown_and_inactive_values(self):
        low = ("nrst", "nreset", "rst_async_n", "rst_sync_n", "reset_sync_n", "rst_b",
               "reset_b", "por_n", "RST_NI", "n_rst", "axi_aresetn", "npor", "fifo_rst_n_i")
        high = ("srst", "reset", "rreset_i", "core_rst_async", "POR", "flush", "rd_flush_i")
        for key in low + high:
            inactive = int(key in low)
            with self.subTest(key=key):
                def data(value):
                    return rows(_WRITE, f"ns=2 {key}={value}", _READ)

                for value in (1 - inactive, "X", "z", "0bxx", 2):
                    self.blocked(data(value), 3)
                self.correlated(data(inactive), 3)
        self.correlated(rows(_WRITE, "ns=2 reset_count=9 burst=9 first=1 porch=0", _READ), 3)

    def test_same_tick_in_both_orders_and_hidden_reset(self):
        for lines, anchor in (
            (("ns=1.00 RESET", _WRITE, _READ), 3),
            ((_WRITE, "ns=1 event=RESET", _READ), 3),
            ((_WRITE, "ns=3 nrst=0", _READ), 3),
            ((_WRITE, _READ, "ns=3.00 FLUSH"), 2),
            ((_WRITE, "ns=2 META rst_n=1 event=RESET", _READ), 3),
            ((_WRITE + " nrst=X", _READ), 2),
            ((_WRITE, _READ + " rst_b=0"), 2),
        ):
            with self.subTest(lines=lines):
                self.blocked(rows(*lines), anchor)
        self.correlated(rows(_WRITE, _READ, "ns=4 nrst=0"), 2)

    def test_scope_reuse_and_distinct_clocks(self):
        for suffix in (".q", "[0]", "/q", ":q"):
            self.assertTrue(affects("ip", "ip" + suffix))
            self.assertTrue(affects("ip" + suffix, "ip"))
        for suffix in ("0", "_A"):
            self.assertFalse(affects("ip", "ip" + suffix))
        for scope in ("ip", "ip.q", "ip.q.reader", "X"):
            self.blocked(rows(_WRITE, f"ns=2 RESET scope={scope} clock=ctrl", _READ), 3)
        self.correlated(rows(_WRITE, "ns=2 RESET scope=ip.q0", _READ), 3)
        self.correlated(rows(_WRITE, "ns=1.5 RESET", _WRITE.replace("ns=1", "ns=2"), _READ),
                        4, write=3)
        # A waiting read cannot be joined to a later transaction reusing its tag and slot.
        wait = _READ.replace("ns=3", "ns=1.5").replace("ready=1", "ready=0")
        fixture = rows(_WRITE, wait, "ns=2 RESET", _WRITE.replace("ns=1", "ns=2.5"), _READ)
        self.assertNotIn("consume", trace(fixture, [2], anchor=2))
        self.correlated(fixture, 5, write=4)

    def test_hidden_and_unclocked_same_edge_controls(self):
        claim = dict(role="consume", line=1, channel="bus")
        data = _READ.replace("valid=", "bus_valid=").replace("ready=", "bus_ready=")
        for text in ("ns=3 nrst=0", "ns=3 RESET scope=ip", "ns=3 RESET clock=ctrl scope=ip.q"):
            with self.subTest(text=text):
                self.assertEqual(check(rows(data, text), [claim])["status"], "inconclusive")
        for text in ("ns=3 RESET scope=ip.other", "ns=3 rst_sync_n=1", "ns=4 RESET"):
            self.assertEqual(check(rows(data, text), [claim])["status"], "supported_on_samples")
        bare = dict(role="consume", line=1)
        for sample in (_READ, _READ.replace("scope=ip.q ", "")):
            for text in ("ns=3 RESET", "ns=3 nrst=0 nrst=1"):
                self.assertEqual(check(rows(sample, text), [bare])["status"], "inconclusive")

    def test_unknown_tail_does_not_invalidate_earlier_edge(self):
        tail = dict(line=3, time="", text="n", unterminated=True)
        data = rows(_WRITE, _READ) + [tail]
        self.blocked(data, 2)
        self.assertEqual(check(data, [dict(line=2, role="consume")])["status"], "inconclusive")
        self.correlated(rows(_WRITE, _READ, "ns=4 NOTE") + [dict(tail, line=4)], 2)

    def test_public_trace_and_review(self):
        for reset, match in (("por_n=0", False), ("por_n=1", True)):
            text = "\n".join((_WRITE, "ns=2 " + reset, _READ, ""))
            reader = self.capture(text)
            page = protocol.invoke(reader, "trace_events", dict(limit=1, tail=True))
            self.assertEqual("sampled_cdc" in page.get("capture_review", {}), match)
            result = protocol.invoke(reader, "transaction_chain", {"answer_review": {"anchor": 3}})
            self.assertEqual("write" in result["reverse"], match)

    def test_explicit_ledger_reset_and_unmodelled_controls(self):
        for marker in ("ns=2 nrst=0", "ns=2 rst_b=X", "ns=2 event=RESET_SYNC_N"):
            out = replay(self.capture(_ACCEPT + marker + "\n" + _PICK).capture)
            self.assertTrue(out["partial"])
            self.assertEqual(out["counts"]["reset"], 0)
            self.assertEqual(out["counts"]["pick_risk"], 0)
            self.assertIn("Unmapped reset", str(out["warnings"]))
        safe = replay(self.capture(_ACCEPT + "ns=2 rst_b=1 reset=0\n" + _PICK).capture)
        self.assertEqual(safe["counts"]["pick_risk"], 1)
        mapped = "ACCEPT accept id=id slot=slot stream=stream; R reset if=active; PICK pick slot=slot"
        rows = _ACCEPT + "ns=2 R active=1 rst_b=0\n" + _PICK
        out = replay(self.capture(rows, event_map=mapped).capture)
        self.assertEqual(out["counts"]["reset"], 1)
        self.assertEqual(out["counts"]["pick_risk"], 0)
        disabled = _ACCEPT + "ns=2 RESET active=0 rst_b=1\n" + _PICK
        mapping = mapped.replace("R reset", "RESET reset")
        out = replay(self.capture(disabled, event_map=mapping).capture)
        self.assertEqual(out["counts"]["pick_risk"], 1)
        self.assertEqual(out["counts"]["reset"], 0)

    def test_tagged_and_ordinary_reset_records(self):
        data = Source(_DEMO / "crossing.txt").query(limit=64)["rows"]
        for marker in ("RESET", "FLUSH", "nrst=0", "rst_async_n=X", "CDC_RESET link=result"):
            boundary = dict(line=30, text="ns=34 " + marker, time="34")
            out = crossing(data[:29] + [boundary] + data[29:])
            self.assertNotIn("outcome", out)
        for index in (17, 27, 32):
            revised = data.copy()
            revised[index] = dict(data[index], text=data[index]["text"] + " reset_b=0")
            self.assertNotIn("outcome", crossing(revised))

    def test_standalone_window_keeps_mapped_and_unmapped_boundaries(self):
        demo = (_DEMO / "crossing.txt").read_text("utf8")
        for marker, mapped, match in (
            ("RESET", {}, False), ("rst_b=0", {}, False), ("rst_b=1", {}, True),
            ("INIT enable=1", {"event_map": "INIT reset if=enable"}, False),
            ("INIT enable=0", {"event_map": "INIT reset if=enable"}, True),
        ):
            with self.subTest(marker=marker):
                text = demo.replace("ns=28 CDC_SYNC", "ns=28 " + marker + "\nns=28 CDC_SYNC")
                reader = self.capture(text, **mapped)
                clock = protocol.invoke(reader, "transaction_chain", {"clock_line": 18})
                self.assertEqual("outcome" in clock["clock_crossing"], match)

    def test_json_boundary_prevents_stale_owner_replay(self):
        records = [
            dict(ns=1, event="ACCEPT", id=1, stream=0, slot=3),
            dict(ns=2, por_n=False),
            dict(ns=3, event="PICK", slot=3, busy=0),
        ]
        text = "".join(json.dumps(r) + "\n" for r in records)
        out = replay(self.capture(text, "jsonl").capture)
        self.assertTrue(out["partial"])
        self.assertEqual(out["counts"]["pick_risk"], 0)

    def test_reset_printed_before_selected_clock_line(self):
        demo = (_DEMO / "crossing.txt").read_text("utf8")
        for reset, match in (("RESET", False), ("CDC_RESET link=result", False),
                             ("CDC_RESET link=other", True)):
            text = demo.replace("ns=23 CDC_SOURCE", f"ns=23 {reset}\nns=23 CDC_SOURCE", 1)
            out = protocol.invoke(self.capture(text), "transaction_chain", {"clock_line": 19})
            self.assertEqual("outcome" in out["clock_crossing"], match)

    def test_same_edge_outer_boundaries_in_self_check(self):
        demo = ("ns=1 WRITE clock=a id=1 data=8\n"
                "ns=2 TAKE clock=a id=1 data=8 valid=1 ready=1\n"
                "ns=3 DONE clock=a id=1 data=8\n")
        for before, after, match in (("ns=1 RESET\n", "", False), ("", "ns=3 RESET\n", False),
                                     ("ns=0 RESET\n", "ns=4 RESET\n", True)):
            steps = [
                dict(line=i + int(bool(before)), role=role, event=event, fields={"id": 1},
                     time=i, **(dict(link={"id": "id"}, value={"data": "data"}) if i > 1 else {}))
                for i, (role, event) in enumerate((
                    ("source", "WRITE"), ("consume", "TAKE"), ("terminal", "DONE")), 1)
            ]
            out = protocol.invoke(self.capture(before + demo + after), "transaction_chain",
                                  {"self_check": steps})
            self.assertEqual(out["status"] == "consistent_on_samples", match, out)
