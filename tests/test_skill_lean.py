"""Keep the short Skill self-contained and check its linked examples on a real index."""

import json
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import unittest

from evidence import Source
from navigate import Reader
import protocol
from sample_check import check


ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills" / "rtl-lens"


def reference(name):
    return (SKILL / "references" / (name + ".md")).read_text(encoding="utf8")


def example(name):
    return json.loads(reference(name).split("```json\n", 1)[1].split("\n```", 1)[0])


class ShortSkillTests(unittest.TestCase):
    def test_short_entry_and_local_references(self):
        source = (SKILL / "SKILL.md").read_text(encoding="utf8")
        _, meta, body = source.split("---", 2)
        self.assertIn("name: rtl-lens", meta)
        self.assertLessEqual(len(body.strip()), 800)
        for entry in ("snippet", "signal", "cycle_trace", "uvm", "debug_start"):
            self.assertIn(entry, body)
        for optional in ("answer_review", "verification_plan", "assert property", "Stop"):
            self.assertNotIn(optional, body)
        links = re.findall(r"\]\(([^)]+)\)", body)
        expected = [
            "references/" + name + ".md"
            for name in ("design", "uvm", "transactions", "verification", "transfer")
        ]
        self.assertCountEqual(links, expected)
        for link in links:
            self.assertEqual((SKILL / link).resolve().parent, SKILL / "references")
            self.assertTrue((SKILL / link).read_text(encoding="utf8").strip())

    def ask(self, db, name, arguments):
        reader = Reader(db)
        try:
            params = dict(name=name, arguments=arguments)
            response = protocol.handle(dict(method="tools/call", params=params), reader)
            self.assertFalse(response.get("isError"), response)
            return response["structuredContent"]
        finally:
            reader.db.close()

    def test_example_distinguishes_missing_depth_from_absent_report(self):
        # Check the documented example, but only execute these known commands and paths.
        sample = reference("design").split("```sh\n", 1)[1].split("\n```", 1)[0].splitlines()
        index = (
            "index --root example -f design.f --mode units --structure "
            "rtl/stream_top.sv --db $DB"
        )
        query = "query --db $DB hierarchy module=stream_top grouped=true"
        self.assertEqual(
            [shlex.split(line) for line in sample],
            [shlex.split("python3 -I -B lens.py " + line) for line in (index, query)],
        )
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "skill demo.db"

            def cli(command):
                args = [str(db) if x == "$DB" else x for x in shlex.split(command)]
                return subprocess.check_output(
                    [sys.executable, "-I", "-B", "lens.py", *args], cwd=ROOT, timeout=30
                )

            cli(index)
            (edge,) = json.loads(cli(query))["edges"]
            self.assertEqual((edge["target"], edge["source_sites"]), ("byte_stage", 2))
            windows = self.ask(db, "snippet", example("design"))
            self.assertEqual(windows["anchors"], [15, 21])
            self.assertIn("u_first", windows["text"])
            self.assertIn("u_second", windows["text"])
            self.assertIn('`uvm_fatal("CFG"', windows["sources"][0]["text"])
            self.assertEqual(self.ask(db, "uvm", example("uvm"))["items"], [])
            cli(index + " --detail tb/stream_pkg.sv")
            (fact,) = self.ask(db, "uvm", example("uvm"))["items"]
            self.assertEqual((fact["file"], fact["line"]), ("tb/stream_pkg.sv", 18))

    def test_sample_predicate_separates_local_buffering_from_bus_acceptance(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "samples.log"
            log.write_text(
                "ns=10 SAMPLE valid=1 ready=0 pop=1 bus_accept=0\n"
                "ns=20 SAMPLE valid=1 ready=1 pop=0 bus_accept=1\n"
                "ns=30 SAMPLE valid=0 ready=1 pop=0 bus_accept=1\n"
                "ns=40 SAMPLE valid=x ready=1 pop=0 bus_accept=1\n",
                encoding="utf8",
            )
            args = example("verification")
            result = check(Source(log), **args)
            self.assertEqual([r["line"] for r in result["counterexamples"]], [3])
            self.assertEqual([r["line"] for r in result["unknown_examples"]], [4])
            args["predicate"] = args["predicate"].replace("bus_accept", "pop")
            wrong = check(Source(log), **args)
            self.assertEqual([r["line"] for r in wrong["counterexamples"]], [1])
