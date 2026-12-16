"""Index a single large Verilog file and verify source locations and signal paths.

Run a fresh index per mode. The benchmark prints one JSON record on stdout and
deletes its isolated source and index on exit. Memory sampling covers the
indexer subprocess only, using the same sampler as bench.py.
"""

import argparse
from contextlib import closing
import json
from pathlib import Path
import platform
import sys
import tempfile
import time

if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from bench import run
from navigate import Reader


HEADER = (
    "module tail_unit(input wire [7:0] source, output wire [7:0] result);",
    "  assign result = source;",
    "endmodule",
    "module giant_top(input wire clk, input wire enable, input wire [7:0] din, output wire [7:0] dout);",
)
TRAILER = (
    "  wire [7:0] tail_out;",
    "  tail_unit u_tail (",
    "    .source(q_%d),",
    "    .result(tail_out)",
    "  );",
    "  assign dout = tail_out;",
    "endmodule",
)
STAGE_LINES = 6
MIN_LINES = len(HEADER) + STAGE_LINES + len(TRAILER)


def generate(path, lines):
    """Each unique stage consumes the preceding stage's registered value."""
    count, extra = divmod(lines - len(HEADER) - len(TRAILER), STAGE_LINES)
    prior = "din"
    with path.open("w", encoding="ascii", newline="\n", buffering=1024**2) as f:
        f.write("\n".join(HEADER) + "\n")
        # Use up to five in-path aliases to match the requested size exactly.
        for i in range(extra):
            f.write("  wire [7:0] seed_%d = %s;\n" % (i, prior))
            prior = "seed_%d" % i
        for start in range(0, count, 2048):
            chunk = []
            for i in range(start, min(start + 2048, count)):
                chunk.append(
                    "  wire [7:0] mix_%d;\n"
                    "  assign mix_%d = %s ^ 8'h%02x;\n"
                    "  reg [7:0] q_%d;\n"
                    "  always @(posedge clk) begin\n"
                    "    if (enable) q_%d <= mix_%d;\n"
                    "  end\n" % (i, i, prior, (i + 1) & 255, i, i, i)
                )
                prior = "q_%d" % i
            f.write("".join(chunk))
        f.write("\n".join(TRAILER) % (count - 1) + "\n")
    return count, extra


def check(ok, message):
    if not ok:
        raise RuntimeError("Benchmark verification failed: " + message)


def verify(reader, lines, count, extra, mode):
    db = reader.db

    def tuples(sql, args=()):
        return [tuple(row) for row in db.execute(sql, args)]

    check(tuples("SELECT path,lines FROM src") == [("giant.v", lines)], "source line count")
    modules = tuples("SELECT name,first,last FROM fact WHERE kind='module' ORDER BY first")
    check(
        modules == [("tail_unit", 1, 3), ("giant_top", len(HEADER), lines)],
        "module locations: %r" % modules,
    )
    instances = tuples(
        "SELECT name,target,first FROM fact WHERE scope='giant_top' AND kind='instance'"
    )
    expected = [] if mode == "units" else [("u_tail", "tail_unit", lines - 5)]
    check(instances == expected, "tail instance: %r" % instances)
    ports = tuples("SELECT name FROM fact WHERE scope='giant_top' AND kind='port' ORDER BY name")
    check(
        ports == ([] if mode == "units" else [("clk",), ("din",), ("dout",), ("enable",)]),
        "top ports: %r" % ports,
    )
    last_q = "q_%d" % (count - 1)
    if mode == "full":
        binds = tuples(
            "SELECT target,detail,first FROM fact WHERE scope='giant_top' "
            "AND kind='bind' AND name='u_tail' ORDER BY first"
        )
        check(
            binds == [("source", last_q, lines - 4), ("result", "tail_out", lines - 3)],
            "port bindings: %r" % binds,
        )
        for i in sorted({0, count // 2, count - 1}):
            location = len(HEADER) + extra + i * STAGE_LINES + 5
            point = tuples(
                "SELECT detail,first FROM fact WHERE scope='giant_top' "
                "AND kind='driver' AND name=?",
                ("q_%d" % i,),
            )
            check(point == [("mix_%d" % i, location)], "clocked driver q_%d: %r" % (i, point))
        point = tuples(
            "SELECT detail,first FROM fact WHERE scope='giant_top' "
            "AND kind='driver' AND name='dout'"
        )
        check(point == [("tail_out", lines - 1)], "last assignment: %r" % point)
    else:
        check(
            not tuples("SELECT 1 FROM fact WHERE kind IN ('bind','driver') LIMIT 1"),
            "unexpected bindings or drivers in " + mode,
        )
    started = time.perf_counter()
    sample = reader.query("snippet", {"file": "giant.v", "line": lines - 1, "context": 2})
    snippet_ms = (time.perf_counter() - started) * 1000
    text = sample["text"]
    check(
        ("%d  %s" % (lines - 1, TRAILER[-2])) in text and ("%d  endmodule" % lines) in text,
        "numbered EOF snippet: %r" % text,
    )
    started = time.perf_counter()
    path = reader.query("signal", {"module": "giant_top", "signal": "dout", "depth": 6})
    signal_ms = (time.perf_counter() - started) * 1000
    steps = path["steps"]
    if mode == "full":
        check(
            any(r["kind"] == "bind" and r["name"] == "u_tail" for r in steps)
            and any(r["kind"] == "driver" and r["name"] == last_q for r in steps),
            "dout trace did not reach " + last_q + " through u_tail",
        )
    else:
        check(not steps and path.get("notes"), "expected limited-mode signal warning")
    return {
        "verified": True,
        "module_end": lines,
        "last_driver": last_q if mode == "full" else None,
        "snippet_ms": round(snippet_ms, 3),
        "signal_ms": round(signal_ms, 3),
        "signal_steps": len(steps),
        "signal_notes": path.get("notes", []),
        "issues": db.execute("SELECT count(*) FROM issue").fetchone()[0],
        "facts": db.execute("SELECT count(*) FROM fact").fetchone()[0],
    }


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "--lines", type=int, default=3_000_000, help="Exact total lines including leaf and top"
    )
    cli.add_argument(
        "--scratch", type=Path, default=Path.cwd(), help="Existing temporary workspace"
    )
    cli.add_argument("--mode", choices=("full", "map", "units"), default="full")
    args = cli.parse_args()
    if args.lines < MIN_LINES:
        cli.error("--lines must be at least %d" % MIN_LINES)
    if not args.scratch.is_dir():
        cli.error("--scratch must be an existing directory")
    script = Path(__file__).resolve().with_name("lens.py")
    result = dict(
        platform=sys.platform,
        python=platform.python_version(),
        mode=args.mode,
        files=1,
        lines=args.lines,
    )
    with tempfile.TemporaryDirectory(
        prefix="rtl_lens_giant_", dir=str(args.scratch.resolve())
    ) as tmp:
        root = Path(tmp)
        source, db = root / "giant.v", root / "giant.db"
        started = time.monotonic()
        count, extra = generate(source, args.lines)
        result.update(
            generate_s=round(time.monotonic() - started, 3),
            stages=count,
            source_MiB=round(source.stat().st_size / 2**20, 2),
        )
        cmd = [
            sys.executable,
            "-B",
            str(script),
            "index",
            "--root",
            str(root),
            "--db",
            str(db),
            "--mode",
            args.mode,
        ]
        result["initial"] = run(cmd, stdout=sys.stderr)
        result["index_MiB"] = round(db.stat().st_size / 2**20, 2)
        reader = Reader(db)
        with closing(reader.db):
            result.update(verify(reader, args.lines, count, extra, args.mode))
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
