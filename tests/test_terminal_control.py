"""Renamed topology and sampled windows for the optional RTL control packet."""

import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import protocol
from navigate import Reader
from terminal_control import terminal_control
from transaction_chain import chain
from transaction_trace import _size

HOME = Path(__file__).resolve().parents[1]
DEMO = HOME / "dev" / "ownership"

TOP = """
module producer(input core, output logic [7:0] address, output logic [7:0] index);
    always_ff @(posedge core) begin
        address <= address + 1;
        index <= index + 1;
    end
endmodule

module machine(input core, input failed, input fetching);
    wire [7:0] position, step;
    producer worker(.core(core), .address(position), .index(step));
    wire drained = !fetching;
    logic running, remembered;
    wire finished_vld = running && drained && failed;
    wire finished_rdy;
    always_ff @(posedge core) begin
        if (running && !remembered && failed)
            remembered <= 1;
        if (finished_vld && finished_rdy) running <= 0;
    end
    mux m(.core(core), .issue(finished_vld), .grant(finished_rdy));
endmodule
"""

ROUTE = """
module mux(input core, input issue, output grant);
    wire enabled = 1'b1;
    wire marked = issue && enabled;
    wire queue_valid = marked;
    wire queue_ready;
    assign grant = queue_ready && marked;
    sink q(.clk(core), .offer(queue_valid), .room(queue_ready));
endmodule

module sink(input clk, input offer, output room);
    logic entry;
    wire busy = 1'b0;
    wire payload = offer;
    assign room = !busy;
    always_ff @(posedge clk)
        if (offer && room)
            entry <= payload;
endmodule
"""


class TerminalControl(unittest.TestCase):
    def build(self, top=TOP, route=ROUTE):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.top = self.root / "unit.sv"
        self.route = self.root / "route.sv"
        self.top.write_text(top, encoding="utf8")
        self.route.write_text(route, encoding="utf8")
        db = self.root / "unit.db"
        subprocess.check_output(
            [
                sys.executable,
                "-IB",
                str(HOME / "lens.py"),
                "index",
                "--db",
                str(db),
                "--root",
                str(self.root),
                "--source",
                "unit.sv",
                "--source",
                "route.sv",
            ]
        )
        self.reader = Reader(db)
        self.addCleanup(self.reader.db.close)
        self.log = self.root / "capture.log"
        self.log.write_bytes((DEMO / "crossing.txt").read_bytes())
        protocol.attach(self.reader, self.log, chain_map=DEMO / "chain.map")
        self.result = chain(self.reader.capture)

    def packet(self, budget=3000):
        return terminal_control(self.reader, self.result, budget)

    def test_control_path_keeps_guards_and_sample_scope(self):
        self.build()
        before = json.dumps(self.result)
        packet = self.packet()
        self.assertEqual(packet["status"], "candidates")
        self.assertTrue(packet["partial"])
        self.assertEqual(packet["sampled"]["capture_post"]["time"], "24")
        self.assertEqual(packet["sampled"]["write_pre"]["time"], "27")
        self.assertNotIn("idle", packet["sampled"])
        self.assertIn("WRITE alone", str(packet["gaps"]))
        rtl = packet["rtl"]
        for name, source in (("unit.sv", TOP), ("route.sv", ROUTE)):
            for line, detail in rtl[name].items():
                self.assertIn(source.splitlines()[int(line) - 1].strip(), detail)
        for text in ("remembered <= 1", "running && drained", "finished_vld && finished_rdy"):
            self.assertIn(text, str(rtl["unit.sv"]))
        for text in ("grant = queue_ready", "queue_valid = marked", "offer && room", "entry <="):
            self.assertIn(text, str(rtl["route.sv"]))
        self.assertEqual(json.dumps(self.result), before)
        for budget in (100, 700, 1200, 2100, 4000):
            with self.subTest(budget=budget):
                small = self.packet(budget)
                self.assertLessEqual(_size(small), budget)
                if budget >= 700:
                    self.assertIn("finished_vld", str(small["rtl"]))

    def test_stale_capture_source_and_missing_map(self):
        self.build()
        self.assertIsNone(terminal_control(None, self.result))
        self.result["clock_crossing"]["anchored"] = False
        self.assertIsNone(self.packet())
        self.result["clock_crossing"]["anchored"] = True
        self.route.write_text("module changed; endmodule", encoding="utf8")
        stale = self.packet()
        self.assertEqual(stale["status"], "unresolved")
        self.assertNotIn("rtl", stale)
        self.assertIn("sampled", stale)
        self.log.write_bytes(b"changed")
        self.assertIsNone(self.packet())
        protocol.attach(self.reader, self.log)
        self.assertIsNone(self.packet())

    def test_ambiguous_origin_is_not_selected(self):
        self.build(TOP + TOP.split("module machine")[0].replace("producer", "copy_source"))
        packet = self.packet()
        self.assertEqual(packet["status"], "unresolved")
        self.assertNotIn("rtl", packet)

    def test_never_cross_instances_by_matching_ports(self):
        self.build(
            TOP.replace(
                ".issue(finished_vld), .grant(finished_rdy)",
                ".issue(finished_vld), .grant(unrelated));\n    mux n(.issue(spare), .grant(finished_rdy)",
            )
        )
        self.assertNotIn("route.sv", self.packet()["rtl"])

    def test_no_positive_handshake_from_stall_condition(self):
        self.build(TOP.replace("&& finished_rdy", "&& !finished_rdy"))
        self.assertEqual(self.packet()["status"], "unresolved")

    def test_interrupted_sql_retains_only_samples(self):
        self.build()
        self.reader.db.set_progress_handler(lambda: 1, 1)
        try:
            out = self.packet()
        finally:
            self.reader.db.set_progress_handler(None, 0)
        self.assertEqual(out["status"], "unresolved")
        self.assertNotIn("rtl", out)
        self.assertEqual(out["sampled"]["write_pre"]["ch"], 10)

    def test_mapped_traffic_and_protocol_views(self):
        self.build()
        mapping = self.root / "events.map"
        mapping.write_text(
            "PICK pick slot=slot busy=busy\n"
            "ACCEPT accept slot=slot stream=stream id=id addr=addr\n"
            "RETURN return id=id slot=slot data=data\n"
            "REPLAY replay slot=slot stream=stream data=data\n"
            "RETIRE retire slot=slot stream=stream\n",
            encoding="utf8",
        )
        events = self.log.read_text(encoding="utf8")
        self.log.write_text(
            events.replace(
                "ns=27 CDC_WRITE link=result txn=work8 domain=core sample=pre",
                "ns=25 ACCEPT slot=3 stream=0 id=9 addr=0x80\n"
                "ns=26 RETURN slot=3 id=9 data=0x17\n"
                "ns=27 CDC_WRITE link=result txn=work8 domain=core sample=pre",
            ),
            encoding="utf8",
        )
        protocol.attach(self.reader, self.log, event_map=mapping, chain_map=DEMO / "chain.map")
        for name, options in (
            ("transaction_chain", {}),
            ("transaction_chain", {"review": True}),
            ("trace_events", {"tail": True, "limit": 2}),
        ):
            with self.subTest(name=name, options=options):
                reply = protocol.invoke(self.reader, name, options)
                self.assertLessEqual(_size(reply), protocol.MAX_BYTES)
                packet = reply.get("transaction_evidence", reply)["terminal_control"]
                samples = packet["sampled"]["nearby_mapped_traffic_unattributed"]
                self.assertEqual(samples[0]["accept"]["id"], 9)
                self.assertEqual(samples[1]["return"]["slot"], 3)
                self.assertNotIn("last", samples[1]["return"])
                self.assertFalse(self.reader.db.in_transaction)
