"""Keep the original claim and the scope of an MCP review on argument recovery."""

from copy import deepcopy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import argument_repair
import protocol


class ModulePlacement(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.log = Path(temp.name) / "events.log"
        self.log.write_text("ns=7 ISSUE scope=unit clock=clk sample=pre take=1 data=1\n")
        self.reader = SimpleNamespace()
        protocol.attach(self.reader, self.log)
        self.spec = {"line": 1, "operator": "|->", "property_text": "take |-> data"}
        self.args = {"answer_review": {"assertion": dict(self.spec, module="controller"),
                                       "draft": "L1 take=1 data=1", "brief": True}}

    def call(self):
        req = {"method": "tools/call", "params": {
            "name": "transaction_chain", "arguments": self.args,
        }}
        return protocol.handle(req, self.reader)

    def test_repair_matches_explicit_input_exactly_except_notice(self):
        for duplicate in (False, True):
            if duplicate:
                self.args["answer_review"]["module"] = "controller"
            original = deepcopy(self.args)
            spec = dict(self.args["answer_review"], module="controller", assertion=self.spec)
            expected = protocol.invoke(self.reader, "transaction_chain", {"answer_review": spec})
            with patch.object(protocol, "invoke", wraps=protocol.invoke) as run:
                data = self.call()
                run.assert_called_once_with(self.reader, "transaction_chain", {"answer_review": spec})
            self.assertFalse(data.get("isError"))
            self.assertEqual(self.args, original)
            result = json.loads(data["content"][0]["text"])
            notice = result.pop("argument_repair")
            self.assertEqual(notice["next_calls"], [])
            self.assertIn("answer_review.module", notice["reason"])
            self.assertEqual(result, expected)

    def test_invalid_names_ambiguous_or_extra_fields_never_read(self):
        review = self.args["answer_review"]
        original = deepcopy(review["assertion"])
        with patch.object(self.reader.capture, "query") as read:
            for module in (True, None, [], "", "../bad", "a" * 65):
                review["assertion"] = dict(original, module=module)
                self.assertTrue(self.call()["isError"])
            review["assertion"] = dict(original, unexpected=1)
            self.assertTrue(self.call()["isError"])
            review["assertion"] = original
            review["module"] = "Controller"
            self.assertIn("Conflicting modules", self.call()["content"][0]["text"])
            del review["module"]
            self.args["review"] = True
            self.assertTrue(self.call()["isError"])
            read.assert_not_called()

    def test_multiple_claim_batches_preserve_trailing_items(self):
        review = self.args["answer_review"]
        values = [{"line": 1, "field": "data", "value": n} for n in range(9)]
        review["values"] = values
        result = json.loads(self.call()["content"][0]["text"])
        repair = result["argument_repair"]
        self.assertIn("answer_review.module", repair["reason"])
        self.assertTrue(result["partial"])
        self.assertEqual(repair["remaining"], 1)
        self.assertEqual(result["next_call"]["arguments"], {"answer_review": {"values": values[8:]}})
        values[-1]["value"] = -1
        with patch.object(self.reader.capture, "query") as read:
            self.assertTrue(self.call()["isError"])
            read.assert_not_called()

    def test_mapped_and_direct_validation_stay_strict(self):
        with self.assertRaisesRegex(ValueError, "answer_review.module"):
            protocol.validate("transaction_chain", self.args, observed=True)
        for key in ("event_rules", "chain_rules"):
            with patch.object(self.reader.capture, key, {}, create=True):
                self.assertTrue(self.call()["isError"])

    def test_never_drop_evidence_to_fit_notice_or_change_stale_result(self):
        out = {"status": "review_required", "facts": ["有效 valid=1"]}
        invoke = Mock(return_value=out)
        params = self.reader, "transaction_chain", self.args, invoke, protocol.validate
        expected = argument_repair.call(*params, protocol.MAX_BYTES)
        size = len(protocol.encode(expected).encode("utf8"))
        self.assertEqual(argument_repair.call(*params, size), expected)
        with self.assertRaisesRegex(ValueError, "budget"):
            argument_repair.call(*params, size - 1)
        self.assertEqual(out, {"status": "review_required", "facts": ["有效 valid=1"]})
        for stale in ({"status": "stale"}, {"freshness": {"status": "stale"}}):
            invoke.return_value = stale
            self.assertIs(argument_repair.call(*params, size), stale)
            self.assertNotIn("argument_repair", stale)
