"""A computed result cannot be assigned to the last operand of a formula."""

import unittest

import answer_consistency
import revision_delta


class ExpressionClaims(unittest.TestCase):
    rows = [dict(line=6, time="24", text=(
        "ns=24 DATA scope=blk clock=clk sample=pre amount=0x2 base=0x4 enable=1"
    ))]

    def test_no_operand_mismatch_in_prose_or_table(self):
        for op, value in (("+", "0x6"), ("*", "0x8"), ("/", "2"),
                          ("-", "2"), ("<<", "0x10"), ("×", "8")):
            for cell in ("base " + op + " amount = " + value,
                         "total = base " + op + " amount = " + value):
                for draft in ("L6 实测 " + cell,
                              "|日志行|值|\n|---|---|\n|L6|实测 " + cell + "|"):
                    with self.subTest(draft=draft):
                        self.assertFalse(answer_consistency.check(draft, self.rows)["issues"])
                        self.assertFalse(revision_delta.review(draft, self.rows))

    def test_preserve_explicit_value_and_an_independent_error(self):
        for line in ("L6 实测 amount = 0x6", "L6 实测 base + amount = 6，amount=0x6"):
            with self.subTest(line=line):
                bad, = revision_delta.review(line, self.rows)["issues"]
                self.assertEqual((bad["field"], bad["actual"]), ("amount", "0x2"))
        text = "L6 实测 base + amount = 0x6，enable=0x0"
        for engine in (answer_consistency.check, revision_delta.review):
            issue, = engine(text, self.rows)["issues"]
            self.assertEqual(issue["field"], "enable")
