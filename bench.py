"""Generate isolated, repetitive SV files and time the real local indexer."""

import argparse
import json
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def run(cmd, stdout=None):
    started = time.monotonic()
    child = subprocess.Popen(cmd, stdout=stdout)
    peak = 0
    if sys.platform == "win32":
        import ctypes as ct

        class Memory(ct.Structure):
            _fields_ = [
                ("cb", ct.c_ulong),
                ("pf", ct.c_ulong),
                ("peak", ct.c_size_t),
                ("other", ct.c_size_t * 8),
            ]

        record = Memory()
        record.cb = ct.sizeof(record)
    while child.poll() is None:
        if sys.platform == "win32":
            if ct.windll.psapi.GetProcessMemoryInfo(
                ct.c_void_p(int(child._handle)), ct.byref(record), record.cb
            ):
                peak = max(peak, record.peak)
        elif sys.platform == "linux":
            try:
                for line in Path("/proc/%d/status" % child.pid).read_text().splitlines():
                    if line.startswith("VmHWM:"):
                        peak = max(peak, int(line.split()[1]) * 1024)
            except OSError:
                pass
        time.sleep(0.1)
    if child.returncode:
        raise RuntimeError("Indexing failed")
    return {
        "elapsed_s": round(time.monotonic() - started, 2),
        "sampled_peak_MiB": round(peak / 2**20, 1),
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--files", type=int, default=10, help="5000 lines per generated file")
    ap.add_argument("--scratch", type=Path, default=Path.cwd())
    args = ap.parse_args()
    if not 1 <= args.files <= 20000:
        ap.error("files must be between 1 and 20000")
    script = Path(__file__).resolve().with_name("lens.py")
    body = "".join(
        "  logic [7:0] data_%d;\n"
        "  always_ff @(posedge clk) begin\n"
        "    if (enable) data_%d <= din;\n"
        "  end\n"
        "  // Channel %d\n" % (n, n, n)
        for n in range(999)
    )
    with tempfile.TemporaryDirectory(
        prefix="rtl_lens_bench_", dir=str(args.scratch.resolve())
    ) as tmp:
        root = Path(tmp)
        db = root / "synthetic.db"
        for n in range(args.files):
            text = (
                "module bench_%d(input logic clk, enable, input logic [7:0] din,\n"
                "  output logic [7:0] dout);\n"
                % n
                + body
                + "  assign dout = data_998;\nendmodule\n// EOF\n"
            )
            (root / ("bench_%d.sv" % n)).write_bytes(text.encode("ascii"))
        cmd = [sys.executable, str(script), "index", "--root", str(root), "--db", str(db)]
        result = dict(files=args.files, lines=args.files * 5000, platform=sys.platform)
        result["initial"] = run(cmd)
        result["unchanged"] = run(cmd)
        result["index_MiB"] = round(db.stat().st_size / 2**20, 2)
        with sqlite3.connect(str(db)) as c:
            count = c.execute(
                "SELECT count(*) FROM fact WHERE scope=? AND name='data_998' AND kind='driver'",
                ("bench_%d" % (args.files - 1),),
            ).fetchone()[0]
            result["facts"] = c.execute("SELECT count(*) FROM fact").fetchone()[0]
            if (
                count != 1
                or c.execute("SELECT sum(lines) FROM src").fetchone()[0] != result["lines"]
            ):
                raise RuntimeError("Line or final driver check failed")
        c.close()
        print(json.dumps(result))


if __name__ == "__main__":
    main()
