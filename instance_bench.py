"""Measure indexing and verify a single .v with many named child instances."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time

if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import bench
from navigate import Reader


def signal(i):
    return "seed" if i < 0 else "net_%09d" % i


def instance(i):
    return "u_%09d" % i


def start_line(i):
    # Four header lines. Each even/odd pair consumes 2+5 lines including wires.
    return 6 + (i // 2) * 7 + (i % 2) * 2


def generate(path, count):
    with path.open("w", encoding="ascii", newline="\n", buffering=1024 * 1024) as f:
        f.write(
            "module leaf(input wire d, output wire q);\n"
            "  assign q = d;\n"
            "endmodule\n"
            "module top(input wire seed, output wire result);\n"
        )
        for i in range(count):
            net = signal(i)
            prev = signal(i - 1)
            f.write("  wire %s;\n" % net)
            if i % 2:
                f.write("  leaf %s (\n    .d(%s),\n    .q(%s)\n  );\n" % (instance(i), prev, net))
            else:
                f.write("  leaf %s (.d(%s), .q(%s));\n" % (instance(i), prev, net))
        f.write("  assign result = %s;\nendmodule\n" % signal(count - 1))
    return start_line(count)


def check(label, actual, expected):
    if actual != expected:
        raise RuntimeError("%s: expected %r, found %r" % (label, expected, actual))


def verify(path, dbpath, count, mode, lines):
    picked = sorted({0, count // 2, count - 1})
    checks = {"instance_lines": {instance(i): start_line(i) for i in picked}}
    expected = {"module": 2}
    if mode != "units":
        expected.update(port=4, instance=count)
    if mode == "full":
        expected.update(bind=2 * count, driver=2)
    uri = dbpath.resolve(strict=True).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        query = db.execute
        check("source", query("SELECT path, lines FROM src").fetchall(), [(path.name, lines)])
        check("issues", query("SELECT * FROM issue LIMIT 3").fetchall(), [])
        check(
            "module spans",
            query(
                "SELECT name, first, last FROM fact WHERE kind='module' ORDER BY name"
            ).fetchall(),
            [("leaf", 1, 3), ("top", 4, lines)],
        )
        facts = dict(query("SELECT kind, count(*) FROM fact GROUP BY kind"))
        check("fact counts", facts, expected)
        checks["facts"] = facts
        if mode != "units":
            check(
                "ports",
                sorted(query("SELECT scope, name, target FROM fact WHERE kind='port'")),
                [
                    ("leaf", "d", "input"),
                    ("leaf", "q", "output"),
                    ("top", "result", "output"),
                    ("top", "seed", "input"),
                ],
            )
            # Names sort numerically. Stream rows so verification stays bounded
            # and catches every omitted instance, even if a duplicate hides it.
            rows = query(
                "SELECT name, target, first, last FROM fact WHERE scope='top' "
                "AND kind='instance' ORDER BY name"
            )
            for i, row in enumerate(rows):
                start = start_line(i)
                check("instance %d" % i, row, (instance(i), "leaf", start, start + 3 * (i % 2)))
            check(
                "top instances",
                query("SELECT count(*) FROM fact WHERE scope='top' AND kind='instance'").fetchone()[
                    0
                ],
                count,
            )
            checks["instances_verified"] = count
        if mode == "full":
            for i in picked:
                start = start_line(i)
                bindings = query(
                    "SELECT b.target, b.detail, b.first, w.net FROM fact i "
                    "JOIN fact b ON b.owner=i.id AND b.kind='bind' "
                    "LEFT JOIN wiring w ON w.site=b.id AND w.scope='top' "
                    "WHERE i.scope='top' AND i.kind='instance' AND i.name=? "
                    "ORDER BY b.target",
                    (instance(i),),
                ).fetchall()
                check(
                    "bindings of " + instance(i),
                    bindings,
                    [
                        ("d", signal(i - 1), start + i % 2, signal(i - 1)),
                        ("q", signal(i), start + 2 * (i % 2), signal(i)),
                    ],
                )
            check(
                "drivers",
                sorted(query("SELECT scope, name, detail, first FROM fact WHERE kind='driver'")),
                [("leaf", "q", "d", 2), ("top", "result", signal(count - 1), lines - 1)],
            )
    reader = Reader(dbpath)
    try:
        t0 = time.perf_counter()
        for i in picked:
            snippet = reader.snippet(path.name, start_line(i), context=0)["text"]
            if "leaf " + instance(i) + " (" not in snippet:
                raise RuntimeError("Wrong source snippet for " + instance(i))
        checks["snippets_ms"] = round(1000 * (time.perf_counter() - t0), 3)
        if mode != "units":
            t0 = time.perf_counter()
            groups = reader.hierarchy("top", depth=1, grouped=True)["edges"]
            check(
                "grouped count",
                [(r["target"], r["source_sites"]) for r in groups],
                [("leaf", count)],
            )
            checks["group_ms"] = round(1000 * (time.perf_counter() - t0), 3)
        if mode == "full":
            t0 = time.perf_counter()
            steps = reader.signal("top", signal(count - 1), depth=3)["steps"]
            checks["tail_trace_ms"] = round(1000 * (time.perf_counter() - t0), 3)
            ports = {
                r["target"]: r["detail"]
                for r in steps
                if r.get("kind") == "bind" and r["name"] == instance(count - 1)
            }
            check("tail trace", ports, {"d": signal(count - 2), "q": signal(count - 1)})
            if not any(r.get("at") == "leaf.q" and r["kind"] == "driver" for r in steps):
                raise RuntimeError("Tail signal did not reach leaf.q")
            checks["tail_trace"] = ports
    finally:
        reader.db.close()
    return checks


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--instances", type=int, default=100000)
    ap.add_argument("--mode", choices=("units", "map", "full"), default="map")
    ap.add_argument("--scratch", type=Path, default=Path.cwd())
    args = ap.parse_args()
    if not 1 <= args.instances <= 10**9:
        ap.error("instances must be in 1..1000000000")
    if not args.scratch.is_dir():
        ap.error("scratch must be an existing directory")
    script = Path(__file__).resolve().with_name("lens.py")
    result = dict(platform=sys.platform, files=1, instances=args.instances, mode=args.mode)
    with tempfile.TemporaryDirectory(
        prefix="rtl_instances_", dir=str(args.scratch.resolve())
    ) as tmp:
        root = Path(tmp) / "src"
        root.mkdir()
        path, dbpath = root / "chain.v", Path(tmp) / "chain.db"
        t0 = time.monotonic()
        result["lines"] = generate(path, args.instances)
        result["generate_s"] = round(time.monotonic() - t0, 3)
        result["source_MiB"] = round(path.stat().st_size / 2**20, 3)
        cmd = [
            sys.executable,
            "-B",
            str(script),
            "index",
            "--root",
            str(root),
            "--db",
            str(dbpath),
            "--mode",
            args.mode,
        ]
        result["initial"] = bench.run(cmd, stdout=subprocess.DEVNULL)
        result["index_MiB"] = round(dbpath.stat().st_size / 2**20, 3)
        t0 = time.monotonic()
        result["verified"] = verify(path, dbpath, args.instances, args.mode, result["lines"])
        result["verify_s"] = round(time.monotonic() - t0, 3)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
