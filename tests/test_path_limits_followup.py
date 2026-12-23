"""Bounded source walks must disclose omitted dependencies and disabled branches."""

import contextlib
import io
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

import catalog
from navigate import Reader
from protocol import invoke


class PathLimits(unittest.TestCase):
    def build(self, src, flags=""):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        (root / "top.sv").write_text(src, encoding="utf-8")
        (root / "list.f").write_text(flags + "\ntop.sv\n", encoding="utf-8")
        args = SimpleNamespace(
            root=root,
            db=root / "test.db",
            filelist=["list.f"],
            mode="full",
            paths="root",
            source=[],
            detail=[],
            structure=[],
            exclude=[],
            incdir=[],
            scripts=[],
            checkpoint=0,
            rebuild=False,
            verify=False,
            no_uvm_auto=True,
            max_mib=None,
        )
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            catalog.index(args)
        self.r = Reader(args.db)
        self.addCleanup(self.r.db.close)

    def ask(self, signal, **kwargs):
        return invoke(self.r, "signal", dict(module="top", signal=signal, **kwargs))

    @staticmethod
    def wide(count=64, guard=False, extra=""):
        names = ["ctrl_%04d" % i for i in range(count)] + ["changed_last"]
        rhs = " |\n".join(names)
        op = "always_comb if (%s) y = 1'b1;" % rhs if guard else "assign y = %s;" % rhs
        return "module top(input %s, output y);\n%s\n%s\nendmodule" % (", ".join(names), op, extra)

    def test_clipped_rhs_and_guard_do_not_certify_absence(self):
        for guard in (False, True):
            with self.subTest(guard=guard):
                self.build(self.wide(guard=guard))
                plain = self.ask("changed_last", readers=True)
                self.assertEqual(plain["steps"], [])
                self.assertTrue(plain.get("truncated"))
                # The indexed site is the assignment, after the multi-line guard.
                location = "top.sv:66 " if guard else "top.sv:2 "
                self.assertTrue(any("clipped" in s and location in s for s in plain["notes"]))
                directions = [("changed_last", "y", True), ("y", "changed_last", False)]
                for seed, goal, readers in directions:
                    path = self.ask(seed, readers=readers, to_signal=goal)
                    self.assertIn(path["status"], ("unknown", "interrupted"))
                    self.assertIn("clipped_expression", path["stops"])
                    self.assertTrue(path["truncated"])
                    self.assertEqual(path["steps"], [])

    def test_short_tail_and_independent_arc_still_work(self):
        self.build(self.wide(count=8))
        ok = self.ask("changed_last", readers=True, to_signal="y")
        self.assertEqual(ok["status"], "found")
        self.assertFalse(ok["truncated"])
        self.assertEqual(self.ask("unused", readers=True, to_signal="y")["status"], "no_path")
        self.assertEqual(self.ask("unused", readers=True)["status"], "no_readers")
        self.build(self.wide(extra="wire z; assign z = changed_last;"))
        hit = self.ask("changed_last", readers=True, to_signal="z", limit=1)
        self.assertEqual(hit["status"], "found")
        self.assertEqual(hit["examined"], 1)
        self.assertTrue(hit["truncated"])
        steps = self.ask("changed_last", readers=True)["steps"]
        self.assertEqual([s["name"] for s in steps], ["z"])

    def test_conditional_paths_respect_known_defines_without_hiding_unknown(self):
        src = """module top(input a, b, output y);
`ifdef USE_A
assign y = a;
`else
assign y = b;
`endif
endmodule"""
        self.build(src, "+define+USE_A=0")
        states = [x["config_state"] for x in self.r.find(kind="driver")["items"]]
        self.assertEqual(states, ["enabled", "disabled"])
        self.assertEqual([s["detail"] for s in self.ask("y")["steps"]], ["a"])
        for readers in (True, False):
            good = self.ask(
                "a" if readers else "y", readers=readers, to_signal="y" if readers else "a"
            )
            self.assertEqual(good["status"], "found")
            bad = self.ask(
                "b" if readers else "y", readers=readers, to_signal="y" if readers else "b"
            )
            self.assertNotEqual(bad["status"], "found")
            self.assertEqual(bad["steps"], [])
            self.assertIn("disabled_branch", bad["stops"])
        self.build(src)
        for goal in ("a", "b"):
            path = self.ask("y", to_signal=goal)
            self.assertEqual(path["status"], "found")
            self.assertEqual(path["steps"][0]["config_state"], "unknown")
        self.assertEqual(len(self.ask("y")["steps"]), 2)

    def test_conditional_instances(self):
        self.build("""module leaf(input d, output q); assign q=d; endmodule
module top(input a, b, output y);
`ifdef USE_A
leaf ua(.d(a), .q(y));
`else
leaf ub(.d(b), .q(y));
`endif
endmodule""", "-DUSE_A")
        self.assertEqual(self.ask("y", to_signal="a", depth=4)["status"], "found")
        self.assertIn("disabled_branch", self.ask("y", to_signal="b", depth=4)["stops"])
        self.assertEqual(self.ask("b", readers=True)["steps"], [])
        self.assertEqual(self.ask("y", depth=1)["steps"][0]["name"], "ua")

    def test_duplicate_instance_alias_only_when_an_arm_is_disabled(self):
        src = """module leaf(input d, output q); assign q=d; endmodule
module top(input a, b, output y);
`ifdef USE_A
leaf u(.d(a), .q(y));
`else
leaf u(.d(b), .q(y));
`endif
endmodule"""
        self.build(src, "-DUSE_A")
        self.assertEqual(self.ask("y", to_signal="a", depth=4)["status"], "found")
        self.assertEqual(self.ask("a", readers=True, to_signal="y", depth=4)["status"], "found")
        self.assertNotEqual(self.ask("y", to_signal="b", depth=4)["status"], "found")
        self.build(src)
        unresolved = self.ask("y", to_signal="a", depth=4)
        self.assertIn("ambiguous_binding", unresolved["stops"])
        self.assertNotEqual(unresolved["status"], "found")

    def test_exact_clip_threshold_and_local_scope(self):
        for size in (280, 281):
            suffix = " | second_identifier | changed_last"
            first = "a" * (size - len(suffix))
            self.build(
                "module top(input %s, second_identifier, changed_last, output y);\n"
                "assign y = %s%s; endmodule\n"
                "module independent(input x, output y); assign y = x; endmodule"
                % (first, first, suffix)
            )
            result = self.ask("changed_last", readers=True, to_signal="y")
            self.assertEqual(result["status"], "found" if size == 280 else "interrupted")
            self.assertEqual(result["truncated"], size > 280)
            unrelated = self.r.signal("independent", "changed_last", readers=True, to_signal="y")
            self.assertEqual(unrelated["status"], "no_path")
            self.assertFalse(unrelated["truncated"])

    def test_fan_in_limits_are_visible_only_when_they_cut_a_walk(self):
        for count in (8, 9):
            names = ["s%d" % i for i in range(count)]
            self.build(
                "module top(input a, output y);\n"
                + "".join("wire %s; assign %s = a;\n" % (n, n) for n in names)
                + "assign y = "
                + " | ".join(names)
                + "; endmodule"
            )
            plain = self.ask("y", depth=2, limit=40)
            self.assertEqual([r["name"] for r in plain["steps"]], ["y"] + names[:8])
            self.assertEqual(bool(plain.get("truncated")), count > 8)
            self.assertFalse(self.ask("y", depth=1).get("truncated"))
            if count > 8:
                self.assertTrue(any("8" in n for n in plain["notes"]))
                self.assertEqual(self.ask("y", to_signal="s8", limit=40)["status"], "found")

    def test_parent_expression_limit(self):
        self.build("""module leaf(input [6:0] d); endmodule
module top(input a);
wire n0,n1,n2,n3,n4,n5,n6;
assign n6 = a;
leaf u(.d({n0,n1,n2,n3,n4,n5,n6}));
endmodule""")
        out = invoke(self.r, "signal", dict(module="leaf", signal="d", depth=2))
        self.assertTrue(out.get("truncated"))
        self.assertTrue(any("6" in s for s in out["notes"]))
