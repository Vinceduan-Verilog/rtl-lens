"""Offline stdio benchmark of one large, synthetic module.

Run python -I -B dev/driver_bench.py [--drivers 1000000] [--baseline CHECKOUT].
Only use trusted checkouts. Cold means first query after MCP initialization
in a new process. Warm means the next identical query. OS caches stay intact.
"""

import argparse
import json
import sqlite3
import sys
from contextlib import closing, contextmanager
from hashlib import sha256
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from mcp_bench import Stdio

FILE = "egress.v"
MODULE = "egress"
NET = "lane_pkt_cnt"
PROMPT = "发出的包数偶尔多一次。请查每次成功交付时，包计数器在哪里递增。"
HEADER = """module egress(input clk, rst, load, valid, ready,
    input [31:0] payload, input [31:0] preset, output [31:0] total);
reg [31:0] lane_pkt_cnt;
"""
BODY = """always @(posedge clk) begin
    if (rst) lane_pkt_cnt <= 0;
    else if (load) lane_pkt_cnt <= preset;
    else if (valid && ready) lane_pkt_cnt <= lane_pkt_cnt + 1'b1;
end
assign total = lane_pkt_cnt;
"""


def generate(path, n):
    # Exactly n driver statements. Split independent combinational assignments
    # around the three writes and one readout in both lexical and file order.
    left = (n - 4) // 2
    with path.open("w", encoding="ascii", newline="\n") as stream:
        stream.write(HEADER)
        for side, count in (("a", left), ("z", n - 4 - left)):
            if side == "z":
                stream.write(BODY)
            for i in range(count):
                stream.write(f"wire [31:0] lane_{side}{i:07d} = payload ^ 32'd{i};\n")
        stream.write("endmodule\n")
    update = next(i for i, line in enumerate(BODY.splitlines(), 1) if " + " in line)
    digest = sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return {
        "drivers": n,
        "bytes": path.stat().st_size,
        "sha256": digest.hexdigest(),
        "file": FILE,
        "module": MODULE,
        "signal": NET,
        "line": HEADER.count("\n") + left + update,
    }


@contextmanager
def server(checkout, db):
    cmd = [
        sys.executable,
        "-I",
        "-B",
        str(checkout / "lens.py"),
        "serve",
        "--root",
        str(db.parent),
        "--db",
        str(db),
        "--source",
        FILE,
        "--detail",
        FILE,
    ]
    with (db.parent / "stderr.log").open("wb") as log:
        client = Stdio(cmd, log)
        try:
            yield client, client.initialize()["server"]["version"]
        finally:
            client.close()


def query(client, target):
    start = perf_counter()
    data = client.call("debug_start", symptom=PROMPT)
    elapsed = (perf_counter() - start) * 1000
    hits = [
        (i, row["line"])
        for i, row in enumerate(data["signals"], 1)
        if (row["file"], row["module"], row["signal"]) == (FILE, MODULE, NET)
    ]
    result = {
        "signal_rank": hits[0][0] if hits else None,
        "exact_rank": next((i for i, line in hits if line == target), None),
        "signals_returned": len(data["signals"]),
        "driver_rows_sampled": data["coverage"].get("driver_rows_sampled"),
    }
    return elapsed, result


def measure(checkout, db, target, repeats):
    cold, warm, peaks = [], [], []
    first = None
    for _ in range(repeats):
        with server(checkout, db) as (client, version):
            for times in (cold, warm):
                elapsed, result = query(client, target)
                times.append(elapsed)
                if first is None:
                    first = result
                elif first != result:
                    raise RuntimeError("Inconsistent retrieval across repeated queries")
            peak = client.memory()
            if peak is not None:
                peaks.append(peak)
    return {
        "version": version,
        **first,
        "cold_median_ms": round(median(cold), 3),
        "warm_median_ms": round(median(warm), 3),
        "peak_rss_MiB": max(peaks, default=None),
    }


def verify(db, fixture):
    # Validate after timing, including the indexing of all generated declarations.
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        count, earlier, smaller = conn.execute(
            "SELECT count(*),sum(first<?),sum(name<?) FROM fact WHERE scope=? AND kind='driver'",
            (fixture["line"], NET, MODULE),
        ).fetchone()
        writes = conn.execute(
            "SELECT first,detail FROM fact WHERE scope=? AND kind='driver' AND name=? ORDER BY first",
            (MODULE, NET),
        ).fetchall()
    n = fixture["drivers"]
    if (count, earlier, smaller) != (n, (n - 4) // 2 + 2, (n - 4) // 2):
        raise RuntimeError(f"Unexpected driver placement: {(count, earlier, smaller)}")
    line = fixture["line"]
    if writes != [(line - 2, "0"), (line - 1, "preset"), (line, NET + " + 1'b1")]:
        raise RuntimeError(f"Unexpected writes: {writes}")
    return {
        "indexed_drivers": count,
        "earlier_lines": earlier,
        "earlier_names": smaller,
        "writes": writes,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--drivers", type=int, default=10000)
    parser.add_argument("--repeats", type=int, default=5, help="Cold/warm pairs per version")
    parser.add_argument("--baseline", type=Path, help="Trusted checkout to build and query first")
    args = parser.parse_args()
    if not 128 <= args.drivers <= 1000000 or not 1 <= args.repeats <= 100:
        parser.error("Use 128..1000000 drivers and 1..100 repeats")
    versions = {"current": ROOT}
    if args.baseline:
        if not (args.baseline / "lens.py").is_file():
            parser.error("Expected a checkout with lens.py")
        versions = {"baseline": args.baseline.resolve(), **versions}
    with TemporaryDirectory(prefix="rtl-drivers-") as tmp:
        db = Path(tmp).resolve() / "managed.db"
        fixture = generate(db.parent / FILE, args.drivers)
        with server(next(iter(versions.values())), db) as (client, version):
            build = client.build("index_refresh", 3600)
            overview = client.call("overview")
            sources = [(s["tier"], s["files"]) for s in overview["sources"]]
            if overview["issues"] or sources != [("full", 1)]:
                raise RuntimeError("Expected one fully indexed file and no issues")
        before = db.stat()
        queries = {
            label: measure(path, db, fixture["line"], args.repeats)
            for label, path in versions.items()
        }
        after = db.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise RuntimeError("Queries modified the shared database")
        report = {
            "fixture": fixture,
            "symptom": PROMPT,
            "repeats": args.repeats,
            "platform": sys.platform,
            "python": sys.version.split()[0],
            "build": {"version": version, "db_bytes": before.st_size, **build},
            "queries": queries,
            "verified": verify(db, fixture),
        }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
