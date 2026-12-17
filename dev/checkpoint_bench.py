"""Verify cross-process transaction recovery and lookup over real MCP stdio."""

import argparse
import json
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

# Isolated mode omits the script directory. transaction_bench adds the checkout root.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from transaction_bench import ROOT, SEGMENT, WIDTH, Stdio, check, generate, raw_event, timed, verify


def snapshot(result, directory, line, status, restored, hit):
    progress = result["scan"]
    data = progress["snapshot"]
    check("snapshot status", data["status"], status)
    check("restored", data["restored"], restored)
    check("cache hit", progress["cache_hit"], hit)
    check("line", progress["lines"], line)
    check("byte", progress["bytes"], line * WIDTH)
    check("segments", progress["segments"], (line + SEGMENT - 1) // SEGMENT)
    check("file size", [p.stat().st_size for p in directory.glob("*.rls")], [data["bytes"]])
    return data["bytes"]


def pending(result, k):
    check("resumable", result["scan"]["resumable"], True)
    check("buffered edge", result["scan"]["buffered_time"], str(k))
    check("pending", result["counts"]["replay_unconfirmed"], 1)
    check("early", result["counts"]["replay_early"], 0)
    check("premature witness", "witness" in result, False)
    check("continuation", result["next_call"]["name"], "transaction_trace")


def run(root, lines, k):
    path, directory = root / "events.log", root / "snapshots"
    digest = generate(path, lines, k, True)
    command = [
        sys.executable,
        "-I",
        "-B",
        str(ROOT / "lens.py"),
        "serve",
        "--root",
        str(root),
        "--db",
        str(root / "index.db"),
        "--capture",
        str(path),
        "--snapshot-dir",
        str(directory),
    ]
    # Stop while a replay still needs its second response across the boundary.
    with closing(Stdio(command, subprocess.DEVNULL)) as client:
        version = client.initialize()["server"]["version"]
        call = {"name": "transaction_trace", "arguments": {}}
        prefix_ms = []
        for line in range(SEGMENT, k + 1, SEGMENT):
            before, ms = timed(client, **call)
            prefix_ms.append(ms)
            prefix_bytes = snapshot(before, directory, line, "saved", False, False)
            call = before["next_call"]
        pending(before, k)

    with closing(Stdio(command, subprocess.DEVNULL)) as client:
        client.initialize()
        restored, restore_ms = timed(client, "transaction_trace", {})
        check(
            "prefix bytes", snapshot(restored, directory, k, "restored", True, True), prefix_bytes
        )
        pending(restored, k)
        for key in ("counts", "channels", "samples", "examples", "through"):
            check("restored " + key, restored[key], before[key])
        if restored["next_call"]["arguments"]["cursor"] == call["arguments"]["cursor"]:
            raise RuntimeError("Unexpected cursor reuse across servers")
        full, resume_ms = timed(client, **restored["next_call"])
        full_bytes = snapshot(full, directory, lines, "saved", True, False)
        verify(full, lines, k, True)

    # Supply the measured time alone on a new connection, before any global scan call.
    with closing(Stdio(command, subprocess.DEVNULL)) as client:
        client.initialize()
        args = {"time": str(k)}
        found, lookup_ms = timed(client, "transaction_at", args)
        check(
            "complete bytes", snapshot(found, directory, lines, "restored", True, True), full_bytes
        )
        check("lookup", found["status"], "found")
        check("coverage", found["partial"], False)
        check("checkpoint", found["window"]["checkpoint"], True)
        check("first window hit", found["window"]["cache_hit"], False)
        top = found["candidates"][0]
        check(
            "candidate",
            (top["kind"], top["slot"], top["beat"], top["line"]),
            ("replay_early", 3, 2, k - 3),
        )
        check("replay data", top["replay"]["data"], "0xc")
        check("response data", top["return"]["data"], "0x16")
        check("witness", found["witness"], full["witness"])
        check("raw lookup", found["next_call"], found["witness"]["next_call"])
        raw = raw_event(client, found["witness"], k)
        repeat, repeat_ms = timed(client, "transaction_at", args)
        cached = {**found, "window": {**found["window"], "cache_hit": True}}
        check("repeat lookup", repeat, cached)
        final, global_ms = timed(client, "transaction_trace", {})
        check("global progress", final["scan"], found["scan"])
        verify(final, lines, k, True)
        check("global counts", final["counts"], full["counts"])

    return {
        "version": version,
        "python": sys.version.split()[0],
        "platform": sys.platform,
        "lines": lines,
        "bytes": lines * WIDTH,
        "sha256": digest,
        "boundary_line": k,
        "prefix_segments_ms": prefix_ms,
        "prefix_total_ms": round(sum(prefix_ms), 3),
        "prefix_snapshot_bytes": prefix_bytes,
        "restored_prefix_ms": restore_ms,
        "resume_ms": resume_ms,
        "completed_snapshot_bytes": full_bytes,
        "time": args["time"],
        "restored_transaction_at_ms": lookup_ms,
        "repeat_transaction_at_ms": repeat_ms,
        "window": found["window"],
        "candidate": top,
        "raw_event": raw,
        "global_ms": global_ms,
        "counts": final["counts"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lines", type=int, default=250000, help="Minimum rows in the capture")
    parser.add_argument("--work-dir", type=Path, help="Parent of the private temporary directory")
    args = parser.parse_args()
    if args.lines < 2 * SEGMENT + 11:
        parser.error(f"Use at least {2 * SEGMENT + 11} rows")
    k = ((args.lines + 3) // SEGMENT) * SEGMENT
    with TemporaryDirectory(dir=args.work_dir, prefix="rtl-checkpoints-") as tmp:
        result = run(Path(tmp).resolve(), max(args.lines, k + 11), k)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
