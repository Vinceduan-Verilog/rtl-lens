"""Exercise the optional pair CLI in isolation, without shipping private archives."""

import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import protocol

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills" / "rtl-lens"
SCRIPT = SKILL / "scripts" / "rtl_pair.py"
EXAMPLES = SKILL / "examples"
CONTRACT = EXAMPLES / "ring" / "contract.json"
MECHANISM = EXAMPLES / "mechanism.json"
PYTHON = (sys.executable, "-I", "-B", "-X", "utf8")


def read(path):
    return json.loads(path.read_bytes())


class PairCLI(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(prefix="pair test ")
        self.addCleanup(folder.cleanup)
        self.work = Path(folder.name)

    def invoke(self, *args, rc=0, script=False):
        cmd = [SCRIPT] if script else [ROOT / "lens.py", "pair"]
        result = subprocess.run(
            [*PYTHON, *cmd, *args], cwd=self.work, capture_output=True, timeout=90
        )
        self.assertEqual(result.returncode, rc, (result.stdout, result.stderr))
        self.assertNotIn(b"Traceback", result.stderr)
        return result.stdout

    def call(self, *args, **kwargs):
        return json.loads(self.invoke(*args, **kwargs))

    def test_both_entry_points_and_short_skill(self):
        version = subprocess.check_output([*PYTHON, ROOT / "lens.py", "--version"], cwd=self.work)
        self.assertEqual(version.decode().strip(), protocol.INFO["version"])
        for standalone in (False, True):
            version = self.invoke("--version", script=standalone).decode().strip()
            self.assertEqual(version, protocol.INFO["version"])
            result = self.call("gate", "--contract", CONTRACT, script=standalone)
            self.assertEqual(result, {"status": "eligible", "assumption": "contract_only"})
        self.assertIn(b"--mcp", self.invoke("demo", "--help"))
        self.assertNotIn(b"--mcp", self.invoke("demo", "--help", script=True))
        self.assertIn(b"--lens", self.invoke("demo", "--help", script=True))

    def test_optional_code_does_not_load_with_the_server(self):
        code = (
            "import sys; sys.path.insert(0, sys.argv[1]); import lens, protocol; "
            "print(sorted(set(sys.modules).intersection(sys.argv[2:])))"
        )
        names = [item.stem for item in SCRIPT.parent.glob("*.py")]
        output = subprocess.check_output([*PYTHON, "-c", code, ROOT, *names], cwd=self.work)
        self.assertEqual(output.strip(), b"[]")

    def test_contract_unknown_incompatible_duplicate_or_wrong_type(self):
        path = self.work / "other.json"
        for key, value, status in (
            ("ordered_prefix", None, "insufficient"),
            ("request_while_stalled_legal", False, "incompatible"),
            ("allow_request_change", False, "incompatible"),
            ("clocks", 2, "incompatible"),
            ("buffered", 1, "incompatible"),
            ("capacity", 1, "incompatible"),
            ("fallthrough", True, "incompatible"),
        ):
            contract = read(CONTRACT)
            contract["behavior"][key] = value
            path.write_text(json.dumps(contract), encoding="utf8")
            result = self.call("gate", "--contract", path, rc=2)
            self.assertEqual(result["status"], status, key)
        path.write_bytes(b'{"depth":3,"depth":5}')
        self.assertEqual(self.call("gate", "--contract", path, rc=2)["status"], "invalid")

    def test_pool_selection_budget_and_output_ownership(self):
        out = self.work / "locked"
        pool = self.work / "rows.txt"
        def row(identifier, length, start, seed):
            return f"{identifier} {length} 0 1 0 {start} {seed}\n"

        pool.write_text(row(7, 3, 0, 23) + row(9, 6, 1, 29) + row(8, 6, 0, 29),
                        encoding="utf8")
        args = ("plan", "--contract", CONTRACT, "--mechanism", MECHANISM, "--pool", pool)
        self.assertEqual(
            self.call(*args, "--out", out, "--budget", "1", rc=2)["status"], "budget"
        )
        self.assertFalse(out.exists())
        response = self.call(*args, "--out", out, "--budget", "2")
        self.assertEqual(response["evidence"], "plan_only")
        self.assertEqual(response["remaining"], 0)
        self.assertEqual((response["P"][0], response["R"][0]), (8, 9))
        self.assertEqual(response["origin"], dict(P="pool", R="pool"))
        saved = (out / "pair.txt").read_bytes()
        self.assertEqual(self.call(*args, "--out", out, rc=2)["status"], "exists")
        self.assertEqual((out / "pair.txt").read_bytes(), saved)
        proposal = self.call(*args, "--out", self.work / "fill", "--anchor", "7")
        self.assertEqual(proposal["origin"], dict(P="pool", R="paired"))
        p, r = proposal["P"], proposal["R"]
        self.assertEqual([k for k in range(9) if p[k] != r[k]], [0, 5])
        self.assertEqual((p[5], r[5]), (0, 1))
        pool.write_text(row(1, 4, 0, 41), encoding="utf8")
        result = self.call(
            "check", "--profile", "ring", "--contract", CONTRACT, "--plan", out,
            "--pool", pool, "--runs", self.work, "--out", self.work / "check", rc=2,
        )
        self.assertIn("摘要不匹配", result["reason"])
        self.assertFalse((self.work / "check").exists())

    def test_ambiguous_mcp_selection_is_rejected(self):
        self.invoke("demo", "--mcp", "--lens", ROOT, "--out", self.work / "demo", rc=2)
        self.assertFalse((self.work / "demo").exists())

    @unittest.skipUnless(shutil.which("iverilog") and shutil.which("vvp"), "Icarus required")
    def test_compiled_mutant_health_and_real_stdio(self):
        for expected in ("fault", "healthy"):
            folder = self.work / expected
            flags = [] if expected == "fault" else ["--healthy"]
            result = self.call("demo", "--mcp", "--out", folder, *flags)
            self.assertEqual(result["status"], "verified")
            self.assertEqual(result["mcp"]["server"], protocol.INFO)
            self.assertEqual(result["mcp"]["changes"], result["totals"]["changes"])
            self.assertGreater(result["totals"]["edges"], 0)
            data = read(folder / "evidence.json")
            self.assertEqual(len(data["mcp"]), 4)
            for record in data["runs"]:
                fail = expected == "fault" and record["arm"] == "before-P"
                self.assertEqual(record["status"], "FAIL_HEAD" if fail else "PASS")
                self.assertEqual(record["pause"]["consumed"], 0)
                self.assertEqual(record["pause"]["edge_ps"], 35000)
                self.assertEqual(record["resume"]["pre_ps"], 42000)
                self.assertEqual(record["resume"]["edge_ps"], None if fail else 45000)
                self.assertEqual(record["resume"]["consumed"], None if fail else 2)
            args = ("check", "--profile", "ring", "--plan", folder / "plan",
                    "--runs", folder / "runs", "--contract", CONTRACT)
            checked = self.call(*args, "--out", folder / "review")
            self.assertTrue(checked["expectation_bound"])
            self.assertEqual(checked["expected"], expected)
            bad = self.call(*args, "--out", folder / "bad", "--expected",
                            "healthy" if expected == "fault" else "fault", rc=2)
            self.assertEqual(bad["status"], "conflict")
            self.assertFalse((folder / "bad").exists())
            log = folder / "runs" / "before-P" / "sim.log"
            content = log.read_bytes()
            log.write_bytes(b"\n".join(s for s in content.splitlines() if not s.startswith(b"EDGE,35,")))
            self.call(*args, "--out", folder / "missing", rc=2)
            self.assertFalse((folder / "missing").exists())


class ArchivedEvidence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(SCRIPT.parent))
        try:
            import records
        finally:
            sys.path.pop(0)
        cls.records = records

    def test_unknown_simulator_messages_cannot_hide_failures(self):
        frame = (
            b"VCD info: dumpfile run.vcd opened for output.\nOBS,1,3,0,1,1,1,0,0,0\n"
            b"PRE,c=3,sent=1,got=0,age=0,pending=1,wr=1,stall=1,req=1,count=1,"
            b"rptr=0,valid=01,out0=00000001,out1=00000000,expect0=00000001,expect1=00000002\n"
            b"EDGE,35,3,1,1,0,0,0,1,00000001,00000000\nCASE,1,4,PASS\n"
        )
        footer = b"C:\\work\\tb.sv:72: $finish called at 40000 (1ps)\n"
        self.records.log_frames(frame + footer + b"UVM_FATAL : 0\nUVM_ERROR :    0\n", 40000)
        for tail in (
            b"** Error: assertion failed", b"@ 25ns UVM_ERROR [X] injected", b"UVM_FATAL : 1",
            b"UVM_ERROR : 0\n# ** Error: data", b"unexpected message", footer + footer,
            footer.replace(b"40000", b"45000"), b"VCD info: dumpfile run.vcd opened for output.",
        ):
            with self.subTest(tail=tail), self.assertRaises(ValueError):
                self.records.log_frames(frame + tail, 40000)
    def test_extreme_tick_never_allocates_a_clock_array(self):
        from types import SimpleNamespace

        values = {"meta_" + name: [("0", 1)]
                  for name in ("ident", "n", "pos", "stall", "gap", "aux", "seed", "lag", "span")}
        wave = SimpleNamespace(params={"queue": 0}, values=values, times={"clock": [0]}, end=10**40)
        with self.assertRaises(ValueError):
            self.records.Wave.bind(wave, [0] * 9, False)

    def test_capture_csv_rejects_final_value_or_time_drift(self):
        from dev.fsdb.check_fsdb import compare_verdi

        # Generate data locally, independent of any simulator dump.
        header = "Time(1ps),CLK,RESET,ENABLE,DIN,Q\n"
        rows, edges = [], []
        for n in range(3):
            edge = {}
            for offset, phase in enumerate(("before", "at")):
                clock = str(offset)
                time = 10 + 10 * n + offset * 5
                value = (29 * n + offset) % 256
                data = 31 * n + 1
                rows.append(f"{time},{clock},1,1,{data:08b},{value:02x}\n")
                edge[phase] = dict(clk=clock, rst_n="1", en="1", data=hex(data), q=hex(value))
            edges.append(edge)
        table = header + "".join(rows)
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "probe.csv"
            path.write_text(table, encoding="utf8")
            compare_verdi(path, edges)
            for bad in (table[:-3] + "fe\n", table.replace("35,", "34,"),
                        table + rows[-1], header + "".join(rows[:-1])):
                path.write_text(bad, encoding="utf8")
                with self.assertRaises(RuntimeError):
                    compare_verdi(path, edges)


if __name__ == "__main__":
    unittest.main()
