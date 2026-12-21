"""Check pasted citations and candidate isolation with synthetic FIFO probes."""

import json
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import chain_coverage
import protocol
from consumption_review import check as check_transfers
from reverse_transaction import trace
from test_reverse_transaction import STALL, post, read, rows, write


def bus(tick):
    return (f"ns={tick} APB scope=node clock=dst phase=pre "
            "valid=1 ready=1 write=0 addr=0x44 data=0")


def path(*tail):
    return rows(write(1, 2), read(2, 2, STALL), read(3, 2), *tail)


class CoverageTests(unittest.TestCase):
    def check(self, data, draft, *, line=3, **extra):
        args = dict(draft=draft, **extra)
        out = dict(reverse=trace(data, [], anchor=line))
        old = deepcopy((data, args, out))
        result = chain_coverage.review(data, args, out)
        self.assertEqual(old, (data, args, out))
        self.assertTrue(result["partial"])
        self.assertLessEqual(len(json.dumps(result)), 2000)
        return result

    def test_markdown_and_prose(self):
        text = (
            "在日志第 3–5 行有变化。 log lines 7-8. L11。\n"
            "|时间(ps)|日志行|原始记录|\n"
            "|--|--|--|\n"
            "|55|**L1**|addr=12|\n"
            "|56|`第2行`|id=9|\n"
            "|57|14/15|count6|\n"
            "tb.sv:10 -> main.svh:L90，第12行，L13.2ns\n"
            "```systemverilog\n// L21\n```\n"
        )
        self.assertEqual(chain_coverage.references(text), [1, 2, 3, 4, 5, 7, 8, 11, 14, 15])
        source = "文件|行号\n---|---\ndemo.sv|14"
        self.assertEqual(chain_coverage.references(source), [])
        self.assertEqual(chain_coverage.references(source.replace("行号", "日志行")), [14])

    def test_source_line_prefix_does_not_bind_log(self):
        source = "|file|line|\n|---|---|\n|rtl.sv|L3|"
        mixed = "源码文件|行号|日志行\n---|---|---\nrtl.sv|L3|L4"
        self.assertEqual(chain_coverage.references(source), [])
        self.assertEqual(chain_coverage.references(mixed), [4])
        self.assertEqual(chain_coverage.references("rtl.sv L3，见 `ctrl.svh` L4-L6。"), [])
        self.assertEqual(chain_coverage.references("rtl.sv L3，见日志第4行。"), [4])
        self.assertEqual(chain_coverage.references("rtl.sv log lines 3–4"), [3, 4])
        with TemporaryDirectory() as folder:
            file = Path(folder) / "sim.log"
            file.write_bytes(("\n".join(r["text"] for r in path(post(3))) + "\n").encode())
            reader = SimpleNamespace()
            protocol.attach(reader, file)
            for text in (source, "rtl.sv L3"):
                result = protocol.invoke(reader, "transaction_chain",
                                         {"answer_review": {"draft": text}})
                self.assertNotIn("reverse", result)

    def test_limits(self):
        for text in ("L9-4", "日志行1-99999999", "L9007199254740992", "L9 ps",
                     "L1-32 L33", "L12abc", "L1" + "9" * 4090):
            with self.subTest(text=text[:23]):
                self.assertFalse(chain_coverage.references(text))
        self.assertEqual(len(chain_coverage.references("L1-L32")), 32)
        for prefix in ("log", "日志", "L3", "log lines"):
            self.assertFalse(chain_coverage.references(prefix + " " * 4080 + "-"))

    def test_arguments_are_not_evidence(self):
        data = path(post(3))
        r = self.check(data, "第3行写入。L1", lines=[1, 2, 3, 4], consume_lines=[3])
        self.assertEqual(r["status"], "gaps")
        self.assertEqual(r["stages"]["write"]["mentioned"], [1])
        for i, key in enumerate(("wait", "consume", "post"), 2):
            self.assertEqual(r["stages"][key]["missing"], [i])
        self.assertEqual(r["hints"]["claims_not_in_draft"], [2, 3, 4])

    def test_wait_visibility_and_post_mention(self):
        data = path(post(3))
        r = self.check(data, "L1-4 valid=0")
        self.assertIn("visible_without_accept", r["unresolved"])
        r = self.check(data, "L1\nL2 可见数据但 ready=0 未接纳。\nL3-L4")
        self.assertNotIn("visible_without_accept", r["unresolved"])
        self.assertEqual(r["hints"]["visible_without_accept"], [2])
        self.assertEqual(r["stages"]["post"]["mentioned"], [4])
        self.assertIn("checker", r["unresolved"])
        self.assertNotEqual("complete", r["status"])

    def test_wrong_transaction_ignored(self):
        data = path(post(3), write(4, 2), read(5, 2), post(5))
        out = dict(reverse=trace(data, [3]), chain=dict(groups={
            "consume": dict(mentioned=[6], missing=[]),
            "report": dict(mentioned=[8], missing=[]),
        }))
        result = chain_coverage.review(data, {"draft": "L6"}, out)
        self.assertEqual(result["stages"]["consume"]["missing"], [3])
        self.assertEqual(result["stages"]["window_report"]["missing"], [8])
        out["reverse"] = trace(data, [3, 6])
        result = chain_coverage.review(data, {"draft": "L6"}, out)
        self.assertNotIn("consume", result["stages"])
        self.assertIn("anchor", result["unresolved"])
        self.assertEqual(result["hints"]["anchor_candidates"], [3, 6])

    def test_post_time_is_never_relabelled(self):
        data = path(post("3.001"), bus(4), bus(5))
        r = self.check(data, "L1-L6")
        self.assertEqual(r["hints"]["later_post_candidate"], 4)
        self.assertEqual(r["hints"]["unlinked_readbacks"], [5, 6])
        self.assertNotIn("post", r["stages"])
        self.assertIn("post", r["unresolved"])
        r = self.check(data, "L1-L6", line=4)
        self.assertNotIn("consume", r["stages"])
        self.assertEqual(r["hints"]["consume_candidates"], [3])

    def test_no_link_across_reset_untrusted_or_intervening_edge(self):
        for probe in (
            "ns=3.01 RESET", "ns=3.01 RESET scope=node", "ns=3.01 nrst=X",
            "ns=3.01 bad bad", read("3.01", 2), "ns=2 reset_count=1",
        ):
            with self.subTest(probe=probe):
                data = path(probe, post("3.02"), bus(4))
                r = self.check(data, "L1-L6")
                self.assertNotIn("later_post_candidate", r["hints"])
                self.assertNotIn("unlinked_readbacks", r["hints"])
        data = path("ns=3.01 RESET scope=other", post("3.02"), bus(4))
        self.assertEqual(self.check(data, "L1-L6")["hints"]["unlinked_readbacks"], [6])

    def test_mismatches_and_ambiguity(self):
        for observed in (post(3), post("3.01")):
            for altered in (
                [observed.replace("scope=node", "scope=node_other")],
                [observed.replace("dst", "src")],
                [observed + " id=7"],
                [observed + " id=X"],
                [observed, observed],
            ):
                with self.subTest(altered=altered):
                    data = path(*altered)
                    data[2]["text"] += " id=8"
                    r = self.check(data, "L3")
                    self.assertNotIn("post", r["stages"])
                    self.assertNotIn("later_post_candidate", r["hints"])

    def test_readback_candidates_exclude_bad_controls_and_other_scopes(self):
        for candidate in (
            bus(4).replace("node", "node2"), bus(4).replace("ready=1", "ready=0"),
            bus(4).replace("write=0", "write=1"), bus(4).replace("dst", "src"),
            bus(4).replace("valid=1", "valid=X"), bus(4).replace("phase=pre", "phase=post"),
            bus(4).replace("addr=0x44", "addr=X"),
            bus(4) + " severity=FATAL", bus(4) + " stage=antecedent",
        ):
            with self.subTest(candidate=candidate):
                r = self.check(path(post(3), candidate), "L3")
                self.assertNotIn("unlinked_readbacks", r["hints"])
        data = path(post(3), bus(4), bus(4).replace("ready=1", "ready=0"))
        self.assertNotIn("unlinked_readbacks", self.check(data, "L3")["hints"])

    def test_channels_on_same_row(self):
        args = dict(channels=[dict(line=1, channel="aw"), dict(line=1, channel="w")])
        out = dict(consumption=dict(status="supported_on_samples", partial=False))
        r = chain_coverage.review([], dict(args, draft="L1 AWVALID=1"), out)
        self.assertEqual(r["hints"]["channel_not_named"], [[1, "w"]])
        r = chain_coverage.review([], dict(args, draft="L1 AW/W 握手"), out)
        self.assertNotIn("channel_not_named", r["hints"])
        out["consumption"]["partial"] = True
        result = chain_coverage.review([], dict(args, draft="L1"), out)
        self.assertIn("acceptance", result["unresolved"])

    def test_no_review_for_uncertain_input(self):
        args = dict(lines=[1], draft="L1")
        self.assertFalse(chain_coverage.review([], {}, {}))
        self.assertFalse(chain_coverage.review([], args, dict(window=dict(time_unit="mixed"))))
        data = path(post("3.01"))
        data[3].update(unterminated=True)
        self.assertNotIn("later_post_candidate", self.check(data, "L3")["hints"])

    def test_requested_channels_are_independent_of_anchor(self):
        raw = "ns=3 BUS scope=n clock=dst phase=pre awvalid=1 awready=1 wvalid=1 wready=1"
        data = rows(raw)
        claim = dict(line=1, role="consume")
        checks = check_transfers(data, [claim])
        args = dict(draft="L1 AW", consume_lines=[1])
        r = chain_coverage.review(data, args, dict(consumption=checks))
        self.assertIn("acceptance", r["unresolved"])
        self.assertNotIn("requested_accepts", r["stages"])
        self.assertEqual(r["hints"]["select_channels"], [[1, ["w", "aw"]]])
        claims = [dict(claim, channel=ch) for ch in ("aw", "w")]
        checks = check_transfers(data, claims)
        args = dict(draft="L1 AW", channels=claims)
        r = chain_coverage.review(data, args, dict(consumption=checks))
        self.assertEqual(r["stages"]["requested_accepts"]["mentioned"], [1])
        self.assertEqual(r["hints"]["channel_not_named"], [[1, "w"]])
        self.assertNotIn("consume", r["stages"])

    def test_public_review_binding_and_actual_draft(self):
        with TemporaryDirectory() as folder:
            data = path(post("3.01"), bus(4))
            raw = "\n".join(row["text"] for row in data) + "\nFATAL: tb.sv:303 bad\n"
            file = Path(folder) / "sim.log"
            file.write_bytes(raw.encode())
            reader = SimpleNamespace()
            protocol.attach(reader, file)
            for extra in ({}, {"lines": [1, 2, 3, 4, 5, 6], "anchor": 3}):
                args = dict(extra, draft="L3 接纳，L4 更新")
                response = protocol.invoke(reader, "transaction_chain", {"answer_review": args})
                self.assertLessEqual(len(protocol.encode(response).encode()), protocol.MAX_BYTES)
                coverage = response["coverage"]
                self.assertEqual(coverage["stages"]["wait"]["missing"], [2])
                self.assertEqual(coverage["stages"]["window_report"]["missing"], [6])
                self.assertEqual(coverage["hints"]["later_post_candidate"], 4)
                self.assertEqual(coverage["hints"]["unlinked_readbacks"], [5])
                self.assertEqual(response["submission"]["status"], "review")
