"""End-to-end checks for statement ranking on small, light and crowded indexes."""

from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

import catalog
import debug_clues
import debug_replica
from debug_words import Keywords
from navigate import Reader
from protocol import encode, invoke, MAX_BYTES


class Selection(unittest.TestCase):
    def project(self, files, tier="full"):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        db = root / "index.db"
        with closing(sqlite3.connect(str(db))) as conn:
            conn.executescript(catalog.TABLES + "PRAGMA user_version=9021;")
            conn.executemany(
                "INSERT INTO meta VALUES (?,?)",
                [("root", str(root)), ("schema", catalog.SCHEMA), ("state", "ready")],
            )
            for i, (name, text) in enumerate(files.items(), 1):
                p = root / name
                p.write_bytes(text.encode())
                st = p.stat()
                conn.execute(
                    "INSERT INTO src(id,path,lang,mtime,size,lines,tier) VALUES(?,?,'sv',?,?,?,?)",
                    (i, name, st.st_mtime_ns, st.st_size, len(text.splitlines()), tier),
                )
                rows = catalog.emit(text, "sv")
                if tier == "units":
                    rows = (r for r in rows if r[0] == "module")
                catalog.write_facts(conn, i, rows)
            conn.commit()
        self.reader = Reader(db)
        self.addCleanup(self.reader.db.close)

    def ask(self, symptom, **args):
        result = invoke(self.reader, "debug_start", dict(symptom=symptom, **args))
        self.assertLessEqual(len(encode(result).encode("utf8")), MAX_BYTES)
        for row in result["signals"]:
            self.assertNotIn("_operation", row)
        return result

    def test_late_scope_by_internal_name(self):
        filler = "".join(f"module tile{i}; endmodule\n" for i in range(4100))
        self.project(
            {
                "array.v": filler + "module leaf;\nreg [15:0] tmr;\n"
                "always @(posedge clk) if (advance) tmr <= tmr - 1;\nendmodule\n"
            }
        )
        result = self.ask("The watchdog timer counts down twice.")
        self.assertTrue(result["coverage"]["declaration_cap_hit"])
        self.assertLessEqual(result["coverage"]["modules_sampled"], 24)
        self.assertGreater(result["coverage"]["scopes_from_names"], 0)
        self.assertEqual(result["signals"][0]["line"], 4103)
        self.assertEqual(result["signals"][0]["module"], "leaf")
        self.assertFalse(self.ask("timer", module="not_present")["signals"])

    def test_case_preserving_pins_are_local(self):
        filler = "".join(f"module tile{i}; endmodule\n" for i in range(50))
        self.project(
            {
                "a.v": filler + "module node; assign arbPendingQ = d; endmodule",
                "b.v": "module node; assign other = d; endmodule",
            }
        )
        hit = self.ask("unknown symptom", terms="arbPendingQ")
        self.assertEqual(hit["signals"][0]["signal"], "arbPendingQ")
        self.assertEqual(hit["signals"][0]["file"], "a.v")
        restricted = self.ask("unknown symptom", terms="arbPendingQ", file="b.v")
        self.assertFalse(any(s["file"] == "a.v" for s in restricted["signals"]))

    def test_state_changes_and_multiple_write_sites_in_both_tiers(self):
        code = """module tracker(input clk, clear, tick, input [7:0] reload);
reg [7:0] packet_count;
always @(posedge clk)
 if (clear) packet_count <= 0;
 else if (tick) packet_count <= packet_count + 1;
 else packet_count <= reload;
endmodule
"""
        for tier in ("units", "full"):
            self.project({"tracker.sv": code}, tier)
            data = self.ask("Packet counter increments twice")
            item = data["signals"][0]
            self.assertEqual(
                (item["tier"], item["signal"], item["line"]), (tier, "packet_count", 5)
            )
            self.assertEqual(item["other_write_lines"], [4, 6])
            self.assertIn("tick", item["detail"])
            self.assertEqual(bool(data["focus_candidates"]), tier == "units")
            if tier == "full":
                self.assertEqual(data["coverage"]["driver_rows_sampled"], 3)
            else:
                self.assertEqual(data["coverage"]["unit_previews"], 1)

    def test_ambiguous_definitions_do_not_merge_writes(self):
        text = (
            "module bridge; always @(posedge clk) if (rst) cnt<=0;\nelse cnt<=cnt+1;\nendmodule\n"
        )
        self.project({"a.sv": text, "b.sv": text})
        result = self.ask("counter increment", module="bridge")
        self.assertEqual({r["file"] for r in result["signals"]}, {"a.sv", "b.sv"})
        self.assertFalse(any("other_write_lines" in r for r in result["signals"]))

    def test_same_actual_needs_distinct_instances(self):
        self.project(
            {
                "bus.sv": """module stack;
  leaf a(.x(held_data),.y(held_data),.z(mid_data));
  leaf b(.x(other_data),.y(mid_data),.z(bus[3]));
endmodule
"""
            }
        )
        result = self.ask("Where is the payload passed between stages?", module="stack")
        row = result["signals"][0]
        self.assertEqual(row["signal"], "mid_data")
        self.assertEqual(set([row["line"]] + row["other_binding_lines"]), {2, 3})
        for candidate in result["signals"][1:]:
            self.assertNotIn("other_binding_lines", candidate)

    def test_alternative_lines_are_directly_usable(self):
        code = (
            "module wide;\nalways @* begin\n"
            + "".join(f" if (sel[{n}]) next_state = state{n};\n" for n in range(40))
            + "end\nendmodule\n"
        )
        self.project({"wide.sv": code})
        item = self.ask("Which next state is selected?")["signals"][0]
        lines = item["other_write_lines"]
        self.assertEqual(len(lines), 5)
        self.assertNotIn(item["line"], lines)
        snippet = invoke(
            self.reader,
            "snippet",
            dict(file=item["file"], line=item["line"], also=lines, context=0),
        )
        self.assertEqual(len(snippet["anchors"]), 6)
        self.assertFalse(snippet["truncated"])

    def test_compiled_terms_preserve_priority(self):
        words = Keywords(["count", "counter", "pending", "foo_bar", "addr", "x"])
        self.assertEqual(words.first("pendingWord packetCount3"), "count")
        self.assertEqual(words.first("eventCounter"), "counter")
        self.assertEqual(words.first("ctrl_foo_bar_active"), "foo_bar")
        self.assertEqual(words.first("araddr"), "addr")
        self.assertFalse(words.first("index"))
        self.assertFalse(Keywords([]).first("anything"))

    def test_observation_endpoint_alone_is_not_a_direction_hint(self):
        def qualifiers(text):
            return debug_clues.qualifiers(text, debug_clues.topics(text))

        self.assertNotIn("dest", qualifiers("按目的地址比对，散写数据有误"))
        self.assertNotIn("dst", qualifiers("compare the destination address after a copy"))
        self.assertIn("dst", qualifiers("destination address has the wrong row stride"))

    def test_replica_number_is_not_a_width_address_or_range(self):
        for phrase in (
            "12 bytes",
            "address 0x21",
            "lane 12-14",
            "channel 9 and 11",
            "通道 8、9",
            "port 1.5",
            "lane 0x10",
            "bank 1 and bank 2",
        ):
            self.assertIsNone(debug_replica.parse(phrase), phrase)
        replica = debug_replica.parse("第一个错误出现在通道 8")
        for name in ("lane08_count", "rxCh8Data", "tx_channel_8"):
            self.assertTrue(replica.matches(name), name)
        for name in ("channel80_count", "arch8", "byte8"):
            self.assertFalse(replica.matches(name), name)
        selector = debug_replica.parse("bank 6")
        self.assertTrue(selector.case([("case", "src_bank : 3'd6")]))
        for test in (
            "src_bank : 2'd6",
            "bank : 60",
            "bank : default",
            "bank_ctrl : 4'h6",
            "other : 6",
        ):
            self.assertFalse(selector.case([("case", test)]))
        self.assertFalse(selector.case([("else", "bank : 6")]))

    def test_explicit_queue_and_case_value_rank_the_right_assignment(self):
        body = ["module queue_mux(input [3:0] bank, input a,b);"]
        for i in range(96):
            body.extend(
                [
                    f"reg queue_{i}_value;",
                    "always @* case(bank)",
                    f"  0: queue_{i}_value = a;",
                    f"  3: queue_{i}_value = b;",
                    f"  default: queue_{i}_value = 0;",
                    "endcase",
                ]
            )
        body.append("endmodule")
        self.project({"u.sv": "\n".join(body)})
        # A single selector is sufficient to prefer the matching write among
        # equally named candidates. Verify the line, not just the base name.
        result = self.ask("bank 3", terms="queue_53_value")
        row = result["signals"][0]
        self.assertEqual(row["signal"], "queue_53_value")
        self.assertIn("= b;", body[row["line"] - 1])
        self.assertIn("case matches", row["reason"])
        result = self.ask("queue 53 readback is stale")
        self.assertEqual(result["signals"][0]["signal"], "queue_53_value")

    def test_explicit_terms_survive_replica_and_keyword_limits(self):
        source = """module tile0; endmodule
module tile1; endmodule
module tile2;
assign muxReadyFlag = a;
assign q = b;
assign ready0 = a;
assign ready1 = b;
assign ready2 = c;
endmodule
"""
        for tier in ("units", "full"):
            self.project({"demo.v": source}, tier)
            for term in ("q", "muxReadyFlag"):
                first = self.ask("?", terms=term)["signals"][0]
                self.assertEqual((first["module"], first["signal"]), ("tile2", term))
            names = ["ready0", "ready1", "ready2"]
            found = self.ask("?", terms=" ".join(names))["signals"]
            self.assertTrue(set(names).issubset(row["signal"] for row in found))

    def test_same_name_in_another_branch_supplies_no_direction_or_sink(self):
        source = """module alt(output probe); assign sink=probe; endmodule
module alt; assign probe=hidden; endmodule
"""
        self.project({"branches.v": source})
        rows = self.ask("?", terms="probe")["signals"]
        self.assertTrue(rows)
        for row in rows:
            self.assertIn("duplicate definition", row["reason"])
            self.assertNotIn("feeds sink", row["reason"])
            if row["kind"] == "driver":
                self.assertNotIn("output port", row["reason"])

    def test_bindings_with_same_name_do_not_hide_exact_signal(self):
        filler = "".join(f"module leaf{i}; endmodule\n" for i in range(42))
        ports = ",".join(f".in{n}(din)" for n in range(24))
        self.project(
            {
                "one.v": filler + f"module a; device needle({ports}); endmodule\n"
                "module mystery; assign needle=value; endmodule\n"
            }
        )
        row = self.ask("?", terms="needle")["signals"][0]
        self.assertEqual((row["module"], row["signal"]), ("mystery", "needle"))


if __name__ == "__main__":
    unittest.main()
