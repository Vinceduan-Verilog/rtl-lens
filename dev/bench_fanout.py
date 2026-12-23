"""Exercise a very broad input net over stdio, including one exceptional driver."""
import argparse
import json
from pathlib import Path
import statistics
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

HOME = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HOME))
from mcp_bench import Stdio


def generate(root, count, *, change=False):
    tail = "u%d" % (count - 1)
    if not change:
        (root / "cell.v").write_text(
            "module buf_cell(input d, output q);\nassign q = d;\nendmodule\n", encoding="ascii"
        )
    with (root / "tile.v").open("w", encoding="ascii", newline="\n") as f:
        if change:
            f.write("module tile(input seed, output [%d:0] q); wire shared;\n" % (count - 2))
        else:
            f.write("module tile(input shared, output [%d:0] q, output result);\n" % (count - 2))
        for i in range(count - 1):
            f.write("buf_cell u%d(\n.d(shared),\n.q(q[%d])\n);\n" % (i, i))
        ports = ("seed", "shared") if change else ("shared", "result")
        f.write("buf_cell %s(\n.d(%s),\n.q(%s)\n);\nendmodule\n" % (tail, *ports))


def measure(client, args, *, change=False):
    elapsed = []
    start = "shared" if change else "result"
    end = "seed" if change else "shared"
    tail = "u%d" % (args.instances - 1)
    expected = [("bind", tail, start), ("driver", "q", "d"), ("bind", tail, end)]
    for _ in range(args.samples):
        begin = perf_counter()
        out = client.call("signal", module="tile", signal=start, depth=4, timeout=args.timeout)
        elapsed.append((perf_counter() - begin) * 1000)
        path = [(s["kind"], s["name"], s.get("detail")) for s in out["steps"]]
        if path != expected or out.get("truncated") or out["freshness"]["status"] != "verified":
            raise RuntimeError("Unexpected signal evidence: " + str(out)[:1200])
    return dict(first_ms=round(elapsed[0], 3), median_ms=round(statistics.median(elapsed), 3),
                samples=args.samples, expected=expected)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--instances", type=int, default=4096)
    parser.add_argument("--samples", type=int, default=5)
    parser.add_argument("--timeout", type=int, default=900, help="Seconds per job or query")
    args = parser.parse_args()
    if not 64 <= args.instances <= 2000000 or not 1 <= args.samples <= 100 or args.timeout < 1:
        parser.error("Use 64..2000000 instances, 1..100 samples and a positive timeout")
    with TemporaryDirectory() as path:
        root = Path(path) / "src"
        root.mkdir()
        generate(root, args.instances)
        db = Path(path) / "bench.db"
        cmd = [sys.executable, "-IB", "-X", "utf8", str(HOME / "lens.py"),
               "serve", "--root", str(root), "--db", str(db)]
        with (Path(path) / "errors.log").open("wb") as log:
            client = Stdio(cmd, log)
            try:
                stats = {"server": client.initialize(), "instances": args.instances,
                         "top_lines": 4 * args.instances + 2}
                stats["units"] = client.build("index_refresh", args.timeout)
                for module in ("buf_cell", "tile"):
                    stats[module] = client.build("index_focus", args.timeout,
                                                 module=module, tier="full")
                stats["index_bytes"] = db.stat().st_size
                stats["fanout"] = measure(client, args)
                generate(root, args.instances, change=True)
                changed = client.build("index_refresh", args.timeout)
                if (changed["indexed"], changed["reused"]) != (1, 1):
                    raise RuntimeError("Expected exactly one edited file")
                stats["refresh"] = changed
                stats["late_driver"] = measure(client, args, change=True)
                stats["peak_rss_MiB"] = client.memory()
                print(json.dumps(stats, indent=2))
            finally:
                client.close()


if __name__ == "__main__":
    main()
