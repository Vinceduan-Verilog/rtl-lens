"""Physical, independent gate projections over unmapped monitor text."""

import itertools
import unittest
from unittest.mock import patch

import event_table
import evidence
import protocol
import test_timeline43 as timeline


def sample(t, fields, label="PORT", scope="d.io", clock="sclk", phase="pre"):
    return f"ns={t} {label} scope={scope} clock={clock} sample={phase} {fields}\n"


def number(text):
    return int(text.split("@", 1)[0][1:])


class BeatRows(unittest.TestCase):
    setUp = timeline.Timeline.setUp
    attach = timeline.Timeline.attach
    ask = timeline.Timeline.ask
    check_samples = timeline.Timeline.check_samples

    def table(self, *rows, **args):
        self.attach("".join(rows))
        result = self.ask(beats=True, **args)
        self.assertEqual("beats", result["view"])
        self.assertEqual(result["returned"], len(result["rows"]))
        self.assertEqual(result["matched"], result["returned"] + result["omitted"])
        return {number(text): text for text in result["rows"]}

    def test_auto_summary_preserves_exact_sample_tokens_and_orders_global_lines(self):
        data = [
            sample(1, "awvalid=1 awready=0 wvalid=0 wready=1 awid=0x02"),
            sample(2, "valid=1 ready=1 slot=3 txn=aa", clock="other"),
            sample(4, "awvalid=1 awready=1 wvalid=1 wready=0 awid=0x02"),
            sample(4, "busy=0 done=1 slot=3", phase="post"),
            sample(7, "awvalid=0 awready=0 wvalid=1 wready=1 awid=0x03"),
        ]
        result = self.table(*data)
        page = self.ask(timeline=True)
        self.check_samples(page, data, range(1, 6))
        table = page["landmarks"]["beats"]
        self.assertEqual(table["rows"], list(result.values()))
        self.assertEqual(table["omitted"], 0)
        self.assertIn("wait:aw off:w awid=0x02", result[1])
        self.assertIn("L2@2 pre other d.io PORT go:default slot=3 txn=aa", result[2])
        self.assertIn("go:aw wait:w", result[3])
        self.assertIn("L4@4 post sclk d.io PORT", result[4])
        self.assertNotIn("go:", result[4])
        self.assertIn("off:aw go:w", result[5])
        self.assertNotIn("landmarks", self.ask(timeline=True, limit=4))

    def test_independent_channels_never_fill_missing_gates(self):
        fields = [
            "valid=1 ready=0 m_valid=1 m_ready=1 awvalid=1 awready=0",
            "valid=1 af_ready=1", "fire=1", "issue_fire=1",
            "rvalid=1 rready=1 r_fire=0", "wvalid=1 w_ready=1", "r_valid=1 rvalid=1 rready=1",
            "valid=1 ready=x", "valid=1 ready=2", "valid=1 ready=1 paired=0",
            "valid=1 ready=1 advance=0", "valid=1 ready=1 active=X",
            "valid=1 ready=1 stage=post", "valid=1 ready=1 severity=UVM_ERROR",
            "done=1 awfire=0x3", "valid=1 ready=1 issue_fire=0",
        ]
        result = self.table(*(sample(i, text) for i, text in enumerate(fields, 1)))
        self.assertIn("wait:default,aw go:m", result[1])
        for i in range(2, 16):
            self.assertNotIn("go:", result[i], fields[i-1])
        self.assertIn("fire=1", result[3])
        self.assertIn("issue_fire=1", result[4])
        self.assertIn("awfire=0x3", result[15])
        self.assertIn("go:default", result[16])
        self.assertIn("issue_fire=0", result[16])

    def test_pre_gate_truth_table_over_concurrent_aw_and_w(self):
        inputs = list(itertools.product("01x", "01x", "01", "01"))
        data = [sample(i, f"awvalid={a} awready={b} wvalid={c} wready={d}")
                for i, (a, b, c, d) in enumerate(inputs)]
        for (a, b, c, d), row in zip(inputs, self.table(*data).values()):
            flags = {name: token.split(":")[0] for token in row.split()[5:]
                     for name in token.split(":")[1].split(",")}
            self.assertEqual(flags["aw"] == "go", a == b == "1")
            self.assertEqual(flags["w"] == "go", c == d == "1")
            self.assertEqual(flags["aw"] == "?", "x" in (a, b))

    def test_fifo_direction_and_apb_access(self):
        rows = [
            sample(1, "RVALID=1 RREADY=1 EMPTY=1 AWVALID=1 AWREADY=1", label="FIFO"),
            sample(2, "rvalid=1 rready=1 empty=0", label="FIFO"),
            sample(3, "wvalid=1 wready=1 full=1", label="FIFO"),
            sample(4, "push=1 full=0 wp=8", label="WRITE"),
            sample(5, "pop=1 empty=0 rp=8", label="READ"),
            sample(6, "pop=1 empty=1 rp=8", label="READ"),
            sample(7, "pop=1", label="READ"),
            sample(8, "valid=1 ready=1 empty=1", label="READ"),
            sample(9, "psel=1 penable=0 pready=1", label="APB"),
            sample(10, "psel=1 penable=1 pready=0", label="APB"),
            sample(11, "psel=1 penable=1 pready=1 paddr=8 prdata=0x10", label="APB"),
            sample(12, "psel=1 penable=1 pready=1", label="APB", phase="post"),
            sample(13, "psel=1 pready=1", label="APB"),
        ]
        result = self.table(*rows)
        self.assertIn("?:r go:aw", result[1])
        self.assertIn("go:r", result[2])
        self.assertIn("go:default wp=8", result[4])
        self.assertIn("go:default rp=8", result[5])
        self.assertIn("wait:default", result[6])
        self.assertIn("off:apb", result[9])
        self.assertIn("wait:apb", result[10])
        self.assertIn("go:apb paddr=8 prdata=0x10", result[11])
        for i in (3, 7, 8, 12, 13):
            self.assertNotIn("go:", result[i])

    def test_cdc_same_value_does_not_join_or_fill_post(self):
        data = [
            sample(1, "valid=1 ready=1 wp=3 data=0x5", "WRITE", clock="a"),
            sample(2, "valid=1 ready=0 rp=3 data=0x5", "READ", clock="b"),
            sample(3, "valid=1 ready=1 rp=3 data=0x5", "READ", clock="b"),
            sample("3.000001", "valid=1 ready=1 busy=0", "FLAGS", clock="b", phase="post"),
        ]
        result = self.table(*data)
        self.assertIn("pre a d.io WRITE go:default wp=3", result[1])
        self.assertIn("pre b d.io READ wait:default rp=3", result[2])
        self.assertIn("pre b d.io READ go:default rp=3", result[3])
        self.assertIn("L4@3.000001 post b d.io FLAGS", result[4])
        self.assertNotIn("go:", result[4])
        self.assertNotIn("rp=3", result[4])
        self.assertEqual(self.ask(timeline=True)["landmarks"]["cdc_candidates"], [
            dict(write=1, read=3, blocked_first=2, blocked_last=2, blocked_samples=1)
        ])

    def test_filtered_guard_checks_both_sides_of_page_and_siblings(self):
        good = sample(4, "valid=1 ready=1 slot=7")
        for fields in ("rst_n=0", "reset=X", "abort=1", "flush=1", "cancel=X"):
            for reverse in (False, True):
                records = [sample("4.00", fields, "MARK", scope="d"), good]
                if reverse:
                    records.reverse()
                n = 1 if reverse else 2
                for args in (dict(lines=[n]), dict(terms="PORT"),
                             dict(before_line=2) if reverse else dict(limit=1)):
                    self.assertIn("check:peer", self.table(*records, **args)[n])
        self.assertIn("go:default", self.table(
            sample(4, "reset=1", "MARK", scope="d.other"), good, lines=[2])[2])
        self.assertIn("check:peer", self.table("ns=4 RESET\n", good, lines=[2])[2])

    def test_conflicts_do_not_mix_clocks_instances_channels_or_phases(self):
        good = sample(1, "awvalid=1 awready=1 wvalid=1 wready=1")
        bad = "awvalid=1 awready=0"
        for other in (sample(1, bad, clock="b"), sample(1, bad, scope="other"),
                      sample(1, bad, phase="post")):
            self.assertIn("go:aw,w", self.table(good, other, lines=[1])[1])
        # The hidden AW conflict has no bearing on W.
        check = self.table(good, sample("1.0", bad), lines=[1])[1]
        self.assertIn("?:aw", check)
        self.assertIn("go:w", check)
        for item in (sample(1, "awvalid=1 awready=1 awid=x"), sample(1, "awvalid=x"),
                     sample(1, bad + " awready=0"), sample(1, bad).rstrip()):
            self.assertNotIn("go:aw", self.table(good, item, lines=[1])[1])

    def test_raw_fallback_and_boundaries(self):
        pairs = "valid=1 ready=1"
        rows = [
            "plain informational row\n",
            sample(1, pairs, label="UVM_ERROR"),
            sample(2, pairs + " phase=post"),
            sample(3, pairs + " RST=1"),
            sample(4, " ".join(f"x{i}_valid=1 x{i}_ready=1" for i in range(9))),
            sample(5, pairs, label="ASSERTION"),
            sample(6, pairs),
            sample(6, "busy=0", phase="post").rstrip(),
        ]
        result = self.table(*rows)
        self.assertEqual(len(result), len(rows))
        self.assertIn("check:untimed", result[1])
        self.assertIn("check:guard", result[4])
        self.assertIn("check:wide", result[5])
        self.assertIn("check:peer", result[7])
        self.assertIn("check:unterminated", result[8])
        self.assertFalse(any("go:" in text for text in result.values()))
        self.assertIn("check:time_order", self.table(sample(2, pairs), sample(1, pairs))[1])
        self.assertIn("check:untimed_guard", self.table("RESET\n", sample(1, pairs))[2])
        self.assertIn("check:partial", self.table(sample(1, pairs), "ps=5 UVM_FATAL\n")[1])
        self.assertIn("check:crowded", self.table(*([sample(1, pairs)] * 36), lines=[2])[2])

    def test_only_table_pages_preserve_exact_filter_and_yield_each_match_once(self):
        data = [sample(i // 2, "valid=1 ready=1 id=" + str(i),
                       label="IN" if i % 2 else "OUT") for i in range(140)]
        self.attach("".join(data))
        args = dict(beats=True, limit=9, terms=" IN ", start="15", end="67")
        wanted = list(range(32, 137, 2))
        while wanted:
            page = self.ask(**args)
            self.assertEqual(page["matched"], len(wanted))
            chunk = [number(text) for text in page["rows"]]
            self.assertEqual(chunk, wanted[-9:])
            self.assertTrue(all("go:default" in text for text in page["rows"]))
            wanted = wanted[:-9]
            if wanted:
                self.assertEqual(page["next_call"], dict(
                    name="trace_events", arguments=dict(args, before_line=chunk[0])))
                args = page["next_call"]["arguments"]
            else:
                self.assertFalse(page["truncated"])
                self.assertNotIn("next_call", page)
        self.assertEqual(self.ask(beats=True, before_line=1)["rows"], [])
        self.assertEqual(self.ask(beats=True, terms="none")["status"], "no_match")

    def test_dense_multi_page_no_silent_loss_on_byte_and_row_caps(self):
        data = [sample(i, f"awvalid=1 awready={i % 2} awid={i} awaddr=0x{i:018x} " +
                       "wvalid=1 wready=0 wdata=0xFFFFFFFFFFFF") for i in range(601)]
        self.attach("".join(data))
        args = dict(beats=True)
        remaining = list(range(1, len(data) + 1))
        while True:
            page = self.ask(**args)
            self.assertEqual(page["matched"], len(remaining))
            lines = [number(s) for s in page["rows"]]
            self.assertGreater(len(lines), 0)
            self.assertEqual(lines, remaining[-len(lines):])
            remaining = remaining[:-len(lines)]
            self.assertEqual(len(remaining), page["omitted"])
            if not remaining:
                self.assertNotIn("next_call", page)
                break
            args = page["next_call"]["arguments"]
        timeline_page = self.ask(timeline=True)
        self.assertNotIn("landmarks", timeline_page)
        self.assertTrue(timeline_page["truncated"])

    def test_line_list_retries_keep_original_line_numbers(self):
        values = " ".join(f"cfg_{i}=" + "1" * 28 for i in range(7))
        records = [sample(i, "valid=1 ready=1 " + values, scope="stream." + "a" * 72)
                   for i in range(46)]
        self.attach("".join(records))
        page = self.ask(lines=[99, 85, *range(46, 0, -1)], beats=True)
        self.assertEqual(page["missing_lines"], [85, 99])
        left = page["omitted_lines"]
        self.assertTrue(left)
        self.assertEqual(left + [number(text) for text in page["rows"]], list(range(1, 47)))
        self.assertEqual(page["next_call"]["arguments"], dict(lines=left, beats=True))
        self.assertEqual([number(text) for text in self.ask(**page["next_call"]["arguments"])["rows"]],
                         left)

    def test_anchors_and_optional_extras_cannot_displace_original_rows(self):
        data = [sample(i, f"valid=1 ready={int(i == 47)} slot=9 data=5") for i in range(48)]
        self.attach("".join(data))
        page = self.ask(timeline=True)
        self.check_samples(page, data, range(1, 49))
        table = page["landmarks"]["beats"]
        self.assertGreater(table["omitted"], 0)
        self.assertEqual(len(table["rows"]) + table["omitted"], len(data))
        self.assertLessEqual(event_table._size(table), 1800)
        self.assertTrue(table["rows"][0].startswith("L1@0 "))
        self.assertTrue(table["rows"][-1].startswith("L48@47 "))
        args = dict(timeline=True)
        capture = self.reader.capture
        full = event_table.query(capture, args, protocol.MAX_BYTES)
        full.pop("landmarks")
        bound = event_table._size(full) + 128
        self.assertEqual(event_table.query(capture, args, bound), full)
        with self.assertRaises(ValueError):
            event_table.query(capture, {"beats": True}, 255)

    def test_line_count_tail_byte_tail_and_stale_service(self):
        self.attach("".join(sample(i, "valid=1 ready=1") for i in range(5)))
        with patch.object(evidence, "_MAX_LINES", 2):
            out = self.ask(beats=True, lines=[1, 2, 4, 5, 6])
            self.assertEqual(out["unavailable_lines"], [1, 2])
            self.assertEqual(out["missing_lines"], [6])
            self.assertIn("check:tail_boundary", out["rows"][0])
            self.assertIn("go:default", out["rows"][1])
        with patch.object(evidence, "_MAX_BYTES", 24):
            self.assertIn("byte", self.ask(error=True, beats=True))
            self.path.write_bytes(b"ns=1 UPDATED\n")
            self.assertEqual(self.ask(beats=True)["status"], "stale")

    def test_no_incompatible_modes_and_verbatim_view_unaffected(self):
        data = sample(4, "valid=1 ready=0")
        self.attach(data)
        for opts in (dict(beats=False), dict(beats=1), dict(beats=True, tail=False),
                     dict(beats=True, lines=[1], terms="PORT"),
                     dict(beats=True, lines=[1], before_line=2),
                     dict(beats=True, compact=True), dict(beats=True, timeline=True),
                     dict(beats=True, from_line=1), dict(before_line=1),
                     dict(beats=True, before_line=True), dict(beats=True, before_line=0),
                     dict(beats=True, before_line=2**53), dict(beats=True, start="2", end="1"),
                     dict(beats=True, terms="x " * 17)):
            self.ask(error=True, **opts)
        self.assertEqual(self.ask(lines=[1])["rows"][0]["text"], data.strip())
        self.reader.capture.event_rules = {}
        self.ask(error=True, beats=True)

    def test_queue_directions_and_alias_styles_are_not_interchangeable(self):
        bad = [
            "full=0 pop=1", "empty=0 push=1",
            "r_pop=1 empty=0", "pop=1 r_empty=0",
            "wpush=1 w_full=0", "w_push=1 wfull=0",
            "wfull=0 push=1", "full=0 w_push=1",
            "valid=0 ready=0 pop=1 empty=0",
            "wvalid=1 wready=1 w_full=0 wfull=0",
            "q_valid=1 q_ready=1 q_full=1",
            *["wvalid=1 wready=1 " + guard for guard in (
                "wfull=1", "w_full=1", "wpush=0", "w_push=0",
                "w_full=x", "full=1", "full=0 full=1")],
        ]
        for fields in bad:
            row = self.table(sample(1, fields, "FIFO"))[1]
            self.assertNotIn("go:", row, fields)
        good = [
            "wpush=1 wfull=0", "q_push=1 q_full=0",
            "r_pop=1 r_empty=0", "wvalid=1 wready=1 wfull=0",
            "wvalid=1 wready=1 full=0", "pop=1 empty=1 push=1 full=0",
        ]
        for fields in good:
            row = self.table(sample(1, fields, "FIFO"))[1]
            self.assertIn("go:", row, fields)
        self.assertIn("wait:pop go:push", row)
        apb = sample(1, "valid=1 ready=1 psel=1 penable=0 pready=1", "APB")
        self.assertNotIn("go:", self.table(apb)[1])

    def test_time_reversals_and_crowding_cannot_create_automatic_hints(self):
        good = sample(2, "valid=1 ready=1 data=9")
        for extra in (sample(1, "valid=1 ready=1"), sample(2, "busy=1", "FLAGS") * 32):
            self.assertNotIn("go:", self.table(good, extra, lines=[1])[1])
            self.assertNotIn("landmarks", self.ask(timeline=True))
        self.attach(good + sample("2.0", "valid=1 ready=0 data=9"))
        hints = self.ask(timeline=True)["landmarks"]
        self.assertNotIn("pre_gate_samples", hints)
        self.assertFalse(any("go:" in s for s in hints["beats"]["rows"]))

    def test_timed_unparsed_noise_does_not_connect_or_hide_other_ticks(self):
        data = [sample(1, "valid=1 ready=1 slot=2"), "ns=1 malformed field=value\n",
                sample(3, "awvalid=1 awready=1 id=4"), "ns=5 ERROR end\n"]
        self.attach("".join(data))
        page = self.ask(timeline=True)
        self.check_samples(page, data, range(1, 5))
        hints = page["landmarks"]
        self.assertEqual(set(hints), {"beats"})
        self.assertEqual(hints["beats"]["omitted"], 3)
        self.assertIn("L3@3 pre sclk d.io PORT go:aw", hints["beats"]["rows"][0])
        self.assertIn("check:peer", self.ask(beats=True, lines=[1])["rows"][0])
