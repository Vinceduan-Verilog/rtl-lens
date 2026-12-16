"""Units throughput on repeated generated files. Hard links, never a full index."""

import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time

if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from mcp_bench import Stdio

MIB = 1024**2


def run(work, copies, sites):
    src = work / "src"
    src.mkdir()
    db = work / "many.db"
    report = {
        "paths": 4 * copies,
        "distinct_sources": 4,
        "sites_per_path": sites,
        "lines_per_path": 4 * sites + 2,
        "scope": "units with hard-linked copies",
    }
    body = b"".join(
        ("leaf u%d(\n.d(a),\n.q(q[%d])\n);\n" % (i, i)).encode("ascii") for i in range(sites)
    )
    total = 0
    digests = set()
    for number in range(4):
        head = ("module many%d(input a,output [%d:0] q);\n" % (number, sites - 1)).encode("ascii")
        name = src / ("m%d_0000.v" % number)
        with name.open("wb") as f:
            f.write(head)
            f.write(body)
            f.write(b"endmodule\n")
        total += name.stat().st_size
        digests.add(hashlib.sha256(name.read_bytes()).hexdigest())
        for i in range(1, copies):
            os.link(name, src / ("m%d_%04d.v" % (number, i)))
    del body
    report.update(unique_MiB=round(total / MIB, 2), logical_MiB=round(total * copies / MIB, 2))
    cmd = [
        sys.executable,
        "-I",
        "-B",
        str(Path(__file__).resolve().with_name("lens.py")),
        "serve",
        "--root",
        str(src),
        "--db",
        str(db),
    ]
    with tempfile.TemporaryFile(dir=str(work)) as log:
        c = Stdio(cmd, log)
        try:
            report["mcp"] = c.initialize()
            report["initial"] = c.build("index_refresh", 3600)
            stats = c.call("overview")["sources"]
            if stats != [
                {
                    "lang": "sv",
                    "tier": "units",
                    "files": 4 * copies,
                    "lines": (4 * sites + 2) * 4 * copies,
                }
            ]:
                raise RuntimeError("Unexpected scope " + str(stats))
            report["total_lines"] = stats[0]["lines"]
            report["db_MiB"] = round(db.stat().st_size / MIB, 3)
            last = "m3_%04d.v" % (copies - 1)
            snippet = c.call("snippet", file=last, line=4 * sites + 2, context=0)
            if "endmodule" not in snippet["text"]:
                raise RuntimeError("Wrong snippet")
            page = 0
            n = 0
            while page is not None:
                check = c.call("index_status", check=True, offset=page)["freshness"]
                if check["changed_count"]:
                    raise RuntimeError("Unexpected changes")
                n += check["checked"]
                page = check["next_offset"]
            report["checked"] = n
            report["refresh"] = c.build("index_refresh", 300)
            if (
                n != 4 * copies
                or report["initial"]["indexed"] != n
                or report["refresh"]["reused"] != n
            ):
                raise RuntimeError("Index or reuse count mismatch")
            with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as dbh:
                by_hash = dict(dbh.execute("SELECT digest,count(*) FROM src GROUP BY digest"))
                if by_hash != {key: copies for key in digests}:
                    raise RuntimeError("Unexpected source digests")
                if (
                    dbh.execute(
                        "SELECT count(*) FROM fact WHERE kind='module' AND first=1 AND last=?",
                        (4 * sites + 2,),
                    ).fetchone()[0]
                    != 4 * copies
                ):
                    raise RuntimeError("Wrong unit boundaries")
        finally:
            c.close()
    return report


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "--copies", type=int, default=4, help="Paths per file, 250 produces 1000 paths"
    )
    cli.add_argument(
        "--sites", type=int, default=5000, help="Instances per file, 500000 produces 2000002 lines"
    )
    cli.add_argument("--scratch", type=Path, default=Path.cwd())
    args = cli.parse_args()
    if not (1 <= args.sites <= 500000 and 1 <= args.copies <= 500):
        cli.error("Expected 1-500000 sites and 1-500 copies")
    start = time.perf_counter()
    with tempfile.TemporaryDirectory(
        prefix="rtl-many-", dir=str(args.scratch.resolve(strict=True))
    ) as tmp:
        report = run(Path(tmp), args.copies, args.sites)
    print(json.dumps(dict(report, wall_s=round(time.perf_counter() - start, 3))))


if __name__ == "__main__":
    main()
