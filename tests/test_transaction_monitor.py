"""Offline generator contracts and optional simulation with tools on PATH."""

import importlib.util
import random
import re
import shutil
import subprocess
import tempfile
import unittest
from collections import Counter
from pathlib import Path

from transaction_monitor import DEFAULT_BINDINGS, emit_monitor, validate_monitor

BINDINGS = dict(
    DEFAULT_BINDINGS,
    slots=5,
    accept_slot="token[3:1]",
    retire=[{"fire": f"drop[{i}]", "slot": f"saved[{i}]"} for i in range(4)],
    busy="busy",
    flush="flush",
    pause="hold",
)
PORTS = """
module tb;
  logic clk=0, rst_n=0, flush=0, hold=0, pick_fire=0, accept_fire=0;
  logic [2:0] pick_slot, saved[4];
  logic [3:0] token, drop=0;
  logic [4:0] busy=0;
"""
DEFAULT_PORTS = """
module tb;
  logic clk=0, rst_n=0, pick_fire=0, accept_fire=0, retire_fire=0;
  logic [3:0] pick_slot, accept_slot, retire_slot;
"""


class MonitorTests(unittest.TestCase):
    def test_default_template_and_explicit_request(self):
        first = emit_monitor({})
        self.assertEqual(first, emit_monitor())
        first["bindings"]["retire"][0]["slot"] = "bad"
        self.assertIn("$unsigned(retire_slot)", emit_monitor()["source"])
        self.assertTrue(first["template"])
        self.assertNotIn("busy_held", first["source"])
        bound = emit_monitor(BINDINGS)
        self.assertFalse(bound["template"])
        self.assertEqual(bound["bindings"], BINDINGS)
        sv = bound["source"]
        self.assertIn("rl_pick_free: assert property", sv)
        self.assertIn("rl_accept_free: assert property", sv)
        self.assertIn("rl_busy_held: assert property", sv)
        self.assertIn("rl_cov_handoff: cover property", sv)
        concurrent = re.findall(r"rl_(\w+): assert property \(@\(posedge clk\) (.*)\);", sv)
        immediate = re.findall(r'assert \((.*)\) else \$error\("RTL_LENS (\w+)', sv)
        self.assertEqual(len(concurrent), 8)
        self.assertEqual(concurrent, [(name, test) for test, name in immediate])

    def test_validation(self):
        bad = [
            None,
            True,
            [],
            1,
            "{}",
            {"clock": "clk"},
            dict(BINDINGS, slots=True),
            dict(BINDINGS, slots=0),
            dict(BINDINGS, slots=4097),
            dict(BINDINGS, max_owners=2**31),
            dict(BINDINGS, option="other"),
            dict(BINDINGS, retire={}),
            dict(BINDINGS, retire=[]),
            dict(BINDINGS, retire=[{}]),
            dict(BINDINGS, retire=[{"fire": "f", "slot": "s", "more": 1}]),
            dict(BINDINGS, retire=[{"fire": "f", "slot": "s"}] * 2),
            dict(BINDINGS, retire=[{"fire": "f[1:1]", "slot": "s"}, {"fire": "f[1]", "slot": "q"}]),
            dict(BINDINGS, retire=[{"fire": f"f{i}", "slot": "s"} for i in range(5)]),
        ]
        for value in bad:
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_monitor(value)
        for ref in (
            "clk; end",
            "clk\n",
            "A.B",
            "fire[sel]",
            "fire[0] || 1",
            "reg[0]",
            "`define",
            "$finish",
            "\\escaped",
            "wire",
            "package",
            "rl_drop",
            "RL_N",
            "rtl_lens_ownership",
            "a" * 33,
            "é",
            "a[01]",
            "a[0][1]",
            True,
            {},
        ):
            with self.subTest(ref=ref), self.assertRaises(ValueError):
                emit_monitor(dict(BINDINGS, clock=ref))

    def test_bounded_four_lane_source(self):
        longest = "v" * 32 + "[999999:999999]"
        data = dict.fromkeys(BINDINGS, longest)
        data.update(
            slots=4096,
            max_owners=2**31 - 1,
            retire=[{"fire": f"f{i}{longest[2:]}", "slot": longest} for i in range(4)],
        )
        self.assertLessEqual(len(emit_monitor(data)["source"].encode("ascii")), 8192)

    @unittest.skipUnless(importlib.util.find_spec("pyslang"), "optional pyslang")
    def test_concurrent_elaboration(self):
        import pyslang as sl

        if not hasattr(sl, "ast"):
            self.skipTest("pyslang 11 API required")
        for b, ports, count in (({}, DEFAULT_PORTS, 7), (BINDINGS, PORTS, 8)):
            compilation = sl.ast.Compilation()
            compilation.addSyntaxTree(
                sl.syntax.SyntaxTree.fromText(ports + emit_monitor(b)["source"] + "endmodule\n")
            )
            kinds = Counter()

            def visit(node, kinds=kinds):
                if isinstance(node, sl.ast.ConcurrentAssertionStatement):
                    kinds[str(node.assertionKind)] += 1

            compilation.getRoot().visit(visit)
            self.assertEqual(
                kinds, {"AssertionKind.Assert": count, "AssertionKind.CoverProperty": 4}
            )
            self.assertFalse([d for d in compilation.getAllDiagnostics() if d.isError()])


@unittest.skipUnless(shutil.which("iverilog") and shutil.which("vvp"), "optional Icarus")
class MonitorSimulationTests(unittest.TestCase):
    def simulate(self, body, bindings=BINDINGS, ports=PORTS, fatal=False):
        bench = (
            ports
            + emit_monitor(bindings)["source"]
            + """
  task tick;
    #1 clk=1; #1 clk=0;
  endtask
  initial begin
"""
            + body
            + """
    $display("END");
    $finish;
  end
endmodule
"""
        )
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "tb.sv").write_bytes(bench.encode("ascii"))
            compile_run = subprocess.run(
                [
                    shutil.which("iverilog"),
                    "-g2012",
                    "-DRTL_LENS_TRACE",
                    "-s",
                    "tb",
                    "-o",
                    "tb.vvp",
                    "tb.sv",
                ],
                check=False,
                input="",
                capture_output=True,
                text=True,
                cwd=temp,
                timeout=30,
            )
            self.assertEqual(compile_run.returncode, 0, compile_run.stderr)
            result = subprocess.run(
                [shutil.which("vvp"), "tb.vvp"],
                check=False,
                input="",
                capture_output=True,
                text=True,
                cwd=temp,
                timeout=30,
            )
        if fatal:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("RTL_LENS binding width", result.stdout)
            return None
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("END", result.stdout)
        return result.stdout.splitlines()

    def test_template(self):
        lines = self.simulate(
            """
          tick; rst_n=1; pick_fire=1; accept_fire=1; pick_slot=9; accept_slot=9;
          tick; retire_fire=1; retire_slot=9; tick; retire_fire=0; tick;
        """,
            {},
            DEFAULT_PORTS,
        )
        self.assertEqual(
            [s.split()[4] for s in lines if s.startswith("RTL_LENS pick")], ["0", "0", "1"]
        )

    def test_invalid_history_and_recovery(self):
        lines = self.simulate(
            """
          rst_n=1; tick;
          rst_n=0; tick; rst_n=1;
          drop=1; saved[0]=1; tick; drop=0; tick;
          flush=1; tick; flush=0; pick_fire=1; pick_slot=5; tick;
          flush=1; tick; flush=0; pick_slot='x; tick;
          flush=1; tick; flush=0; pick_fire='x; tick;
          flush=1; tick; flush=0; pick_fire=0; hold='x; tick;
          rst_n=0; tick; rst_n=1; hold=0;
          accept_fire=1; token=2; tick;
          busy=2; tick;
          flush=1; tick; flush=0; tick;
          drop=1; tick;
        """,
            dict(BINDINGS, max_owners=1),
        )
        self.assertEqual(
            [s.split("RTL_LENS ")[1].split()[0] for s in lines if s.startswith("ERROR:")],
            [
                "initialized",
                "underflow",
                "initialized",
                "event_valid",
                "event_valid",
                "event_valid",
                "control",
                "overflow",
                "accept_free",
            ],
        )

    def test_staggered_drops_and_pause(self):
        lines = self.simulate("""
          tick; rst_n=1; token=8; accept_fire=1; tick;
          busy=16; tick; tick;
          accept_fire=0; pick_fire=1; pick_slot=4;
          drop=2; saved[1]=4; tick;
          hold=1; drop=15; tick;
          hold=0; drop=8; saved[3]=4; busy=0; tick;
          busy=16; drop=4; saved[2]=4; tick;
          hold=1; rst_n=0; tick;
          hold=0; rst_n=1; drop=0; busy=0; tick;
        """)
        self.assertEqual(
            [s.split()[4:6] for s in lines if s.startswith("RTL_LENS pick")],
            [["1", "1"], ["1", "1"], ["0", "1"], ["0", "0"]],
        )
        self.assertEqual(
            Counter(s.split("RTL_LENS ")[1].split()[0] for s in lines if s.startswith("ERROR:")),
            {"pick_free": 2, "accept_free": 2, "busy_held": 1},
        )

    def test_width_guard(self):
        for bad in (
            dict(BINDINGS, pick="busy"),
            dict(BINDINGS, pick_slot="token[1:0]"),
            dict(BINDINGS, busy="busy[3:0]"),
        ):
            self.simulate("tick;", bad, fatal=True)

    def test_four_lanes_against_serial_model(self):
        rng = random.Random(372)
        expected = []
        errors = Counter()
        body = ["tick; rst_n=1;"]
        live = []
        for cycle in range(350):
            pause = cycle % 23 == 17
            flush = cycle % 89 == 88
            busy = sum(1 << slot for slot in set(live))
            if cycle % 7 == 4:
                busy = 0
            p, a = rng.randrange(5), rng.randrange(5)
            if cycle < 6:
                p = a = 2
            retire = rng.sample(live, min(len(live), rng.choice([0, 0, 0, 1, 1, 2, 4])))
            if cycle < 5:
                retire = [] if cycle < 4 else [2] * 4
            if cycle == 5:
                retire = [2]
            body.append(
                f"hold={int(pause)}; flush={int(flush)}; busy={busy}; "
                f"pick_fire=1; pick_slot={p}; accept_fire=1; token={2 * a}; "
                f"drop={(1 << len(retire)) - 1};"
            )
            body.extend(f"saved[{i}]={value};" for i, value in enumerate(retire))
            body.append("tick;")
            if flush:
                live.clear()
                continue
            if pause:
                continue
            before = set(live)
            if before and busy == 0:
                errors["busy_held"] += 1
            for s in retire:
                live.remove(s)
            for name, s in (("pick", p), ("accept", a)):
                expected.append((name, s, int(s in live), int(s in before)))
                if s in live:
                    errors[name + "_free"] += 1
            live.append(a)
        lines = self.simulate("\n".join(body))
        actual = [
            (item[1], *map(int, item[3:6]))
            for item in map(str.split, lines)
            if item[0] == "RTL_LENS"
        ]
        self.assertEqual(actual, expected)
        self.assertEqual(
            Counter(s.split("RTL_LENS ")[1].split()[0] for s in lines if s.startswith("ERROR:")),
            errors,
        )
