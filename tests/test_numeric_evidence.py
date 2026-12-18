"""Independent unsigned arithmetic and end-to-end sampled evidence checks."""

import json
import random
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import protocol
from numeric_evidence import numeric_diff

DEMO = Path(__file__).resolve().parents[1] / "dev" / "ownership"


class NumericEvidence(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def ask(self, text, options, suffix="log", chain=None):
        path = self.root / ("capture." + suffix)
        path.write_bytes(text.encode("utf8"))
        reader = SimpleNamespace()
        protocol.attach(reader, path, chain_map=chain)
        out = protocol.invoke(reader, "transaction_chain", options)
        encoded = protocol.encode(out)
        self.assertLessEqual(len(encoded.encode("utf8")), protocol.MAX_BYTES)
        self.assertNotIn("_comparison", encoded)
        return out

    def sample(self, text, fields, suffix="log", event="SNAP", **params):
        step = dict(line=1, event=event, time=10, role="source", fields=fields, **params)
        return self.ask(text, {"self_check": [step]}, suffix)

    def test_bitmap_moved_by_one_nibble(self):
        out = self.sample("ns=10 SNAP clk=p mask=0x0000002000000002\n", {"mask": "0x200000002"})
        self.assertEqual(out["status"], "contradicted")
        conflict = out["issues"][0]
        self.assertIn("after base conversion", conflict["detail"])
        diff = conflict["numeric_diff"]
        self.assertEqual(diff["expected"], {"decimal": "8589934594", "hex": "0x200000002"})
        self.assertEqual(diff["observed"], {"decimal": "137438953474", "hex": "0x2000000002"})
        self.assertEqual(diff["xor_hex"], "0x2200000000")
        self.assertEqual(diff["expected_only_bits"], [33])
        self.assertEqual(diff["observed_only_bits"], [37])

    def test_equal_values_zero_padding_bool_and_binary_256(self):
        mask = 1 << 255
        out = self.sample(
            f"ns=10 SNAP clk=p a={mask} b=0010 c=0X0A d=0B1\n",
            {"a": bin(mask), "b": "0x0A", "c": "0b1010", "d": True},
        )
        self.assertNotIn("contradicted", out["issue_counts"])
        self.assertEqual(out["timeline"][0]["status"], "unknown")  # Incomplete path.
        self.assertNotIn("numeric_diff", str(out))

    def test_adjacent_256_bit_integers_jsonl_stay_exact(self):
        high = (1 << 256) - 1
        text = json.dumps({"ns": 10, "event": "SNAP", "domain": "xclk", "data": high})
        out = self.sample(text, {"data": hex(high - 1)}, "jsonl")
        diff = out["issues"][0]["numeric_diff"]
        self.assertEqual(diff["expected"]["decimal"], str(high - 1))
        self.assertEqual(diff["observed"]["decimal"], str(high))
        self.assertEqual(diff["expected_only_bits"], [])
        self.assertEqual(diff["observed_only_bits"], [0])

    def test_bit_selection_references_scalar_and_physical_bit(self):
        text = "ns=10 SNAP clk=a tag=63 mask=0x8000000000000000\n"
        out = self.sample(text, {"mask[tag]": 0, "mask[65]": 1})
        a, b = [i["numeric_diff"] for i in out["issues"] if "numeric_diff" in i]
        self.assertEqual((a["selected_source_bit"], a["observed_only_bits"]), (63, [0]))
        self.assertEqual((b["selected_source_bit"], b["expected_only_bits"]), (65, [0]))

    def test_random_and_dense_vectors_independent_bit_oracle(self):
        rng = random.Random(4096)
        for width in (1, 4, 32, 63, 64, 80, 127, 256):
            for count in range(17):
                a, b = rng.getrandbits(width), rng.getrandbits(width)
                if count == 0:
                    a, b = 0, (1 << width) - 1
                diff = numeric_diff(str(a), hex(b))
                if a == b:
                    self.assertIsNone(diff)
                    continue
                self.assertEqual(int(diff["xor_hex"], 16), a ^ b)
                for name, p, q in (("expected", a, b), ("observed", b, a)):
                    bits = [i for i in range(width) if p >> i & 1 and not q >> i & 1]
                    expected = bits if len(bits) <= 8 else bits[:4] + bits[-4:]
                    self.assertEqual(diff[name + "_only_bits"], expected)
                    self.assertEqual(diff.get(name + "_omitted_bits", 0), len(bits) - len(expected))

    def test_untrusted_values_and_tags_remain_non_numeric(self):
        for value in ("-1", "X", "0x0z", "3'sd4", "2'b100", "1.0", str(1 << 256), "1" * 600):
            with self.subTest(value=value):
                out = self.sample(f"ns=10 SNAP clk=a mask={value}\n", {"mask": 0})
                self.assertEqual(out["status"], "inconclusive")
                self.assertNotIn("numeric_diff", str(out))
                with self.assertRaises(ValueError):
                    self.sample("ns=10 SNAP clk=a mask=0\n", {"mask": value})
        out = self.sample("ns=10 SNAP clk=a owner=core_a\n", {"owner": "core_b"})
        self.assertEqual(out["status"], "contradicted")
        self.assertNotIn("numeric_diff", str(out))

    def test_incomplete_or_wrong_record_never_gets_a_bit_explanation(self):
        for text in (
            "ns=10 SNAP clk=p sample=pre data=7",
            "ns=10 SNAP clk=p sample=pre data=7 data=3\n",
            "ns=10 HOLD clk=p sample=pre data=7\n",
            "ns=11 SNAP clk=p sample=pre data=7\n",
            "ns=10 SNAP clk=q sample=pre data=7\n",
            "ns=10 SNAP clk=p sample=post data=7\n",
        ):
            with self.subTest(text=text):
                result = self.sample(text, {"data": 1}, clock="p", sample="pre")
                self.assertNotIn("numeric_diff", str(result))

    def test_adjacent_transfer_keeps_both_lines_and_skips_reset(self):
        text = (
            "ns=1 GIVE clock=p owner=4 data=8\n"
            "ns=2 KEEP clock=p\n"
            "ns=3 TAKE clock=p tag=4 word=9 valid=1 ready=1\n"
        )
        steps = [
            {"line": 1, "event": "GIVE", "time": 1, "role": "source", "fields": {"data": 8}},
            {
                "line": 3,
                "event": "TAKE",
                "time": 3,
                "role": "consume",
                "fields": {"word": 9},
                "link": {"owner": "tag"},
                "value": {"data": "word"},
            },
        ]
        result = self.ask(text, {"self_check": steps})
        conflict = result["issues"][0]
        self.assertEqual(conflict["line"], 3)
        self.assertEqual(conflict["numeric_diff"]["expected_from_line"], 1)
        self.assertEqual(conflict["numeric_diff"]["observed_only_bits"], [0])
        after_reset = self.ask(text.replace("KEEP", "RESET"), {"self_check": steps})
        self.assertNotIn("numeric_diff", str(after_reset))

    def test_mapped_change_identifies_earlier_stage(self):
        path = json.loads((DEMO / "path.json").read_text(encoding="utf8"))
        text = (DEMO / "path.txt").read_text(encoding="utf8")
        mapping = self.root / "m.map"
        mapping.write_text(
            "TAKE consume slot=tag stream=0 data=word; DONE report key=id slot=data",
            encoding="utf8",
        )
        out = self.ask(text, path, chain=mapping)
        row = next(i for i in out["issues"] if "Mapped slot" in i["detail"])
        self.assertEqual(row["line"], 3)
        self.assertEqual(row["numeric_diff"]["expected_from_line"], 2)

    def test_claims_choose_numeric_payloads_only_and_preserve_verdicts(self):
        text = (DEMO / "crossing.txt").read_text(encoding="utf8")
        claims = {
            "replay_data": "0X7B",
            "return_data": "0x0043",
            "current_addr": 0,
            "consume_time": "23",
            "current_accept_line": 3,
            "physical_writer_accept_line": 4,
        }
        for review in (True, False):
            out = self.ask(text, {"claims": claims, "review": review}, chain=DEMO / "chain.map")
            facts = out["proof"]["claims"]
            self.assertEqual(set(facts), set(claims))
            self.assertEqual(
                {k for k, v in facts.items() if "numeric_diff" in v},
                {"return_data", "current_addr"},
            )
            self.assertEqual(facts["return_data"]["numeric_diff"]["expected_only_bits"], [0])
            self.assertEqual(facts["replay_data"]["status"], "supported")
            self.assertEqual(facts["physical_writer_accept_line"]["status"], "unknown")

    def test_dense_mismatches_preserve_timeline_and_summary(self):
        row = " ".join(f"f{n}=0" for n in range(16))
        fields = {f"f{n}": (1 << 256) - 1 for n in range(16)}
        text = "".join(f"ns={i} DATA clk=p {row}\n" for i in range(1, 33))
        steps = [
            {"line": i, "event": "DATA", "time": i, "role": "step", "fields": fields}
            for i in range(1, 33)
        ]
        out = self.ask(text, {"self_check": steps})
        self.assertEqual(out["issue_counts"]["contradicted"], 512)
        self.assertEqual(len(out["timeline"]), 32)
        self.assertTrue(out["truncated"])
        self.assertGreater(out["omitted_issues"], 0)
        self.assertEqual(out["issues"][0]["numeric_diff"]["expected_omitted_bits"], 248)

    def test_dense_claims_do_not_displace_primary_verdicts(self):
        top = (1 << 256) - 1
        text = (
            (DEMO / "crossing.txt")
            .read_text(encoding="utf8")
            .replace("0x7b", hex(top - 3))
            .replace("0x42", hex(top - 2))
            .replace("index=8", "index=" + str(top))
        )
        names = [
            "current_addr",
            "previous_addr",
            "remaining_addr",
            "released_addr",
            "replay_data",
            "return_data",
            "previous_return_data",
            "consume_data",
            "transform_data",
            "poll_done_data",
            "poll_error_data",
            "poll_busy_data",
            "current_id",
            "previous_id",
            "released_id",
            "remaining_id",
        ]
        for review in (True, False):
            args = {"claims": dict.fromkeys(names, top), "review": review}
            out = self.ask(text, args, chain=DEMO / "chain.map")
            facts = out["proof"]["claims"]
            self.assertEqual(set(facts), set(names))
            self.assertEqual(int(facts["replay_data"]["observed"], 0), top - 3)
            self.assertEqual(facts["replay_data"]["status"], "contradicted")
            self.assertIn("replay_data", out["completeness"]["contradicted"])

    def test_bare_key_value_rows_and_named_rows_have_same_clock_semantics(self):
        text = (DEMO / "path.txt").read_text(encoding="utf8")
        text = text.replace("domain=", "edge=").replace("sample=", "phase=")
        args = json.loads((DEMO / "path.json").read_text(encoding="utf8"))
        labeled = self.ask(text, args)
        self.assertEqual(labeled["status"], "consistent_on_samples")
        for step in args["self_check"]:
            text = text.replace(" " + step["event"] + " ", " scope=top.unit ")
            step["event"] = "@fields"
            step["fields"]["scope"] = "top.unit"
        unlabeled = self.ask(text, args)
        self.assertEqual(unlabeled["timeline"], labeled["timeline"])
        self.assertEqual(unlabeled["status"], "consistent_on_samples")
        self.assertEqual(unlabeled["timeline"][1]["clock"], "a")
        post = self.ask(text.replace("phase=pre tag=", "phase=post tag="), args)
        self.assertIn("Post-NBA", str(post["issues"]))
        self.assertNotEqual(post["status"], "consistent_on_samples")

    def test_fields_selector_is_opt_in_and_does_not_accept_labels_or_duplicates(self):
        text = "ns=10 scope=top.ctrl edge=pclk phase=pre id=8"
        for event in ("pre", "top.ctrl"):
            result = self.sample(text + "\n", {"id": 8}, event=event)
            self.assertIn("Use @fields", str(result["issues"]))
            self.assertNotIn("clock", result["timeline"][0])
        for suffix in (
            " id=9",
            " id=8",
            " label",
            " @fields",
            " event=DATA",
            " event=@fields",
            " junk=",
            " reset",
            " x=y=z",
            " =7",
            " @10",
            " phase=post",
        ):
            with self.subTest(suffix=suffix):
                out = self.sample(text + suffix + "\n", {"id": 0}, event="@fields")
                self.assertEqual(out["status"], "inconclusive")
                self.assertNotIn("numeric_diff", str(out))
        out = self.sample(text, {"id": 0}, event="@fields")
        self.assertNotIn("numeric_diff", str(out))
        data = json.dumps({"ns": 10, "event": "@fields", "id": 8, "clock": "pclk"})
        out = self.sample(data, {"id": 0}, "jsonl", event="@fields")
        self.assertNotIn("numeric_diff", str(out))
        with self.assertRaises(ValueError):
            self.sample(text + "\n", {"id": 8}, event="@guess")

    def test_alias_conflicts_and_edge_polarity_are_not_clock_evidence(self):
        for names in (
            "edge=posedge phase=pre",
            "edge=clk2 domain=clk1 phase=pre",
            "edge=clk1 sample=post phase=pre",
            "edge=clk1 sample=pre phase=post",
            "edge=clk1 phase=unknown",
        ):
            with self.subTest(names=names):
                out = self.sample(
                    f"ns=10 SNAP {names} id=8\n", {"id": 0}, clock="clk1", sample="pre"
                )
                self.assertNotIn("numeric_diff", str(out))
                implicit = self.sample(f"ns=10 SNAP {names} id=8\n", {"id": 0})
                self.assertNotIn("numeric_diff", str(implicit))
        out = self.sample(
            "ns=10 SNAP domain=clk1 edge=negedge phase=post id=1\n",
            {"id": 0},
            clock="clk1",
            sample="post",
        )
        self.assertEqual(out["timeline"][0]["sample"], "post")
        self.assertEqual(out["timeline"][0]["clock"], "clk1")
        self.assertEqual(out["issues"][0]["numeric_diff"]["observed_only_bits"], [0])

    def test_phase_alias_supports_same_edge_pre_to_post_only(self):
        args = json.loads((DEMO / "path.json").read_text(encoding="utf8"))
        text = (DEMO / "path.txt").read_text(encoding="utf8")
        text = text.replace("domain=", "edge=").replace("sample=", "phase=")
        args["self_check"][-1]["time"] = 20
        text = text.replace("ns=30", "ns=20")
        self.assertEqual(self.ask(text, args)["status"], "inconclusive")
        text = text.replace("DONE edge=a phase=pre", "DONE edge=a phase=post")
        self.assertEqual(self.ask(text, args)["status"], "consistent_on_samples")
        reversed_edge = text.replace("phase=pre tag=", "phase=post tag=").replace(
            "phase=post id=", "phase=pre id="
        )
        result = self.ask(reversed_edge, args)
        self.assertEqual(result["status"], "contradicted")
        self.assertIn("post-NBA value", str(result["issues"]))
