"""Compare the literal-infix search with its old SQL predicate on a temporary index.

Run python -I -B dev/bench_search26.py --rows 500000 --rounds 5.
Only the name filter and local scope probe are timed. These are warm SQLite
queries, not end-to-end MCP, indexing or model timings.
"""

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import catalog
from debug_scopes import probe
from navigate import Reader


def generate(path, rows):
    """Twenty equal files. A common net in each one and five infrequent hits."""
    with closing(sqlite3.connect(str(path))) as db:
        db.executescript(catalog.TABLES + "PRAGMA user_version=9021;")
        db.executemany(
            "INSERT INTO meta VALUES (?,?)",
            [("root", str(path.parent)), ("schema", catalog.SCHEMA), ("state", "ready")],
        )
        db.executemany(
            "INSERT INTO src(id,path,tier,lang) VALUES(?,?,'full','sv')",
            ((i, f"f{i}.sv") for i in range(1, 21)),
        )

        def entries():
            per_file = rows // 20
            for i in range(rows):
                fid = 1 + i // per_file
                if i % (rows // 5) == 0:
                    name = f"stage_{i}_retire"
                elif i % 5 == 1:
                    name = "ready"
                else:
                    name = f"stage_{i}_q"
                yield fid, f"tile{fid}", name, i + 1, i + 1

        db.executemany(
            "INSERT INTO fact(fid,kind,scope,name,first,last) VALUES(?,'driver',?,?,?,?)",
            entries(),
        )
        db.commit()


def measure(reader, rounds):
    def previous():
        # The previous query requested one extra row for pagination.
        return reader.facts("name_matches(f.name,?) AND f.kind IN (?)", ["*retire*", "driver"], 16)

    def current():
        return reader.find(name="*retire*", kind="driver")["items"]

    def local():
        return probe(reader.db, ["ready"], [], "f20.sv")

    expected = previous()
    if len(expected) != 5 or expected != current():
        raise ValueError("Mismatched infix results")
    earlier = reader.db.execute(
        "SELECT fid FROM fact INDEXED BY ix_name "
        "WHERE name='ready' AND kind IN ('driver','port') LIMIT 12"
    )
    if any(row[0] == 20 for row in earlier) or local() != {(20, "tile20"): 69}:
        raise ValueError("Unexpected hot-file fixture")

    def timed(func):
        start = perf_counter()
        result = func()
        elapsed = perf_counter() - start
        if result != (expected if func is not local else {(20, "tile20"): 69}):
            raise ValueError("Query results changed during benchmark")
        return elapsed * 1000

    samples = {f: [] for f in [previous, current, local]}
    for i in range(rounds):
        for f in ((current, previous) if i % 2 else (previous, current)):
            samples[f].append(timed(f))
        samples[local].append(timed(local))
    return {
        "identical_hits": len(expected),
        "previous_predicate_ms": round(median(samples[previous]), 3),
        "infix_find_ms": round(median(samples[current]), 3),
        "speedup": round(median(samples[previous]) / median(samples[current]), 2),
        "last_file_ready_sites": {"previous_first_page": 0, "current_scope_found": True},
        "file_probe_ms": round(median(samples[local]), 3),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=500000)
    parser.add_argument("--rounds", type=int, default=5)
    args = parser.parse_args()
    if not 2000 <= args.rows <= 1000000 or args.rows % 20:
        parser.error("--rows must be a multiple of 20 in 2000..1000000")
    if not 1 <= args.rounds <= 30:
        parser.error("--rounds must be 1..30")
    with TemporaryDirectory(prefix="rtl-lens-search-") as tmp:
        path = Path(tmp) / "sample.db"
        generate(path, args.rows)
        reader = Reader(path)
        with closing(reader.db):
            report = measure(reader, args.rounds)
        report.update(
            rows=args.rows,
            rounds=args.rounds,
            index_bytes=path.stat().st_size,
            python=sys.version.split()[0],
            sqlite=sqlite3.sqlite_version,
        )
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
