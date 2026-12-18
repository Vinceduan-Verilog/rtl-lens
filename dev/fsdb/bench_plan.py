"""Index a generated pipeline and time 51 source-only wave_plan calls over MCP."""

import argparse
import json
import statistics
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

ENGINE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ENGINE))
from giant_bench import generate
from mcp_bench import Stdio


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lines", type=int, default=1000000)
    args = parser.parse_args()
    if args.lines < 30:
        parser.error("At least 30 lines are needed")
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        stages, _ = generate(root / "giant.v", args.lines)
        demo = root / "placeholder.fsdb"
        demo.write_bytes(b"\0placeholder")
        db = root / "giant.db"
        lens = [sys.executable, "-IB", str(ENGINE / "lens.py")]
        start = time.perf_counter()
        subprocess.run(
            [*lens, "index", "--db", str(db), "--root", str(root), "--mode", "full"],
            stdout=subprocess.DEVNULL,
            check=True,
        )
        indexing = time.perf_counter() - start
        # Only the operator attachment is needed. No native helper should run.
        cmd = [
            *lens,
            "serve",
            "--db",
            str(db),
            "--fsdb",
            str(demo),
            "--fsdb-reader",
            sys.executable,
        ]
        target = f"q_{stages - 1}"
        expected = {target, "clk", "enable", f"mix_{stages - 1}", f"q_{stages - 2}"}
        with closing(Stdio(cmd, None)) as client:
            client.rpc("initialize", dict(protocolVersion="2025-11-25"))
            client.rpc("notifications/initialized", {}, notify=True)
            timings = []
            for _ in range(51):
                start = time.perf_counter()
                result = client.call("wave_plan", module="giant_top", signal=target)
                timings.append((time.perf_counter() - start) * 1000)
                if (
                    result["status"] != "found"
                    or result["observed"]
                    or set(result["signals"]) != expected
                ):
                    raise RuntimeError("Unexpected source plan")
            summary = dict(
                stages=stages,
                lines=args.lines,
                source_bytes=(root / "giant.v").stat().st_size,
                db_bytes=db.stat().st_size,
                index_sec=round(indexing, 3),
                first_ms=round(timings[0], 3),
                warm_median_ms=round(statistics.median(timings[1:]), 3),
                warm_max_ms=round(max(timings[1:]), 3),
                server_peak_mib=client.memory(),
                driver_line=result["evidence"][0]["line"],
                signals=result["signals"],
            )
    print(json.dumps(summary))


if __name__ == "__main__":
    main()
