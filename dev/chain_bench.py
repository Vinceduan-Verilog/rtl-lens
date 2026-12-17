"""Measure cold, restored and cached transaction chains over MCP stdio."""

import argparse
import json
import subprocess
import sys
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent))
from transaction_bench import BODY, ROOT, SEGMENT, WIDTH, Stdio, check, timed

RULES = """TAKE consume slot=bank stream=1 data=value if=fire
DECODE transform data=word key=index
REPORT report key=idx addr=ptr
"""
# The old owner retires on the same edge as a new acceptance, in reverse file order.
HEAD = (
    "ACCEPT slot=3 stream=2 id=4",
    "RETURN id=4 data=12",
    "REPLAY slot=3 stream=2 data=12",
    "ACCEPT slot=3 stream=1 id=5 addr=256",
    "RETIRE slot=3 stream=2",
    "REPLAY slot=3 stream=1 data=12",
    "RETURN id=5 data=22",
    "RETIRE slot=3 stream=1",
)
TAIL = ("TAKE bank=3 value=12 fire=1", "DECODE word=12 index=7", "REPORT idx=7 ptr=256")
TOOL = "transaction_chain"


def generate(path, lines, k, mode):
    digest = sha256()
    gap = SEGMENT if mode == "full" else 0
    head = list(HEAD)
    tail = list(TAIL)
    if mode == "missing":
        tail[0] = "IDLE"
    if mode == "legal":
        head[-3:] = ["RETURN id=5 data=12", "REPLAY slot=3 stream=1 data=12", head[-1]]

    def emit(tick, event):
        row = (f"ns={tick} {event}" if tick else event).encode("ascii")
        data = row.ljust(WIDTH - 1) + b"\n"
        stream.write(data)
        digest.update(data)

    def normal(start, length):
        count = length - length % len(BODY)
        for i in range(length):
            emit(start + i, BODY[i % len(BODY)] if i < count else "IDLE")

    with path.open("wb", buffering=1 << 20) as stream:
        normal(1, k - len(head))
        for i, event in enumerate(head, k - len(head) + 1):
            emit(i - 1 if i == k - 3 else i, event)
        for _ in range(gap):
            emit(None, "PAD")
        for i, event in enumerate(tail):
            emit(k + i, event)
        used = k + gap + len(tail)
        normal(used + 1, lines - used)
    check("file size", path.stat().st_size, lines * WIDTH)
    return digest.hexdigest()


def server(root, path):
    return Stdio(
        [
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
            "--chain-map",
            str(root / "stages.map"),
            "--snapshot-dir",
            str(root / "snapshots"),
        ],
        subprocess.DEVNULL,
    )


def validate(out, k, mode="full"):
    expected = 0 if mode == "legal" else 1
    for kind in ("replay_early", "replay_mismatch"):
        check(kind, out["counts"][kind], expected)
    for kind in ("overlap", "retire_with_survivor"):
        check(kind, out["counts"][kind], 0)
    check("observed", out["consume_observed"], mode == "full")
    check("status", out["status"], "no_match" if mode == "legal" else "found")
    steps = {e["action"]: e for e in out["timeline"]}
    if mode == "legal":
        check("legal release", out["timeline"], [])
        return
    check("owner", out["transaction"]["id"], 5)
    check("early value", steps["replay"]["data"], "0xc")
    check("returned value", steps["return"]["data"], "0x16")
    check("replay line", steps["replay"]["line"], k - 2)
    check("retire line", steps["retire"]["line"], k)
    if mode == "missing":
        check("unlinked", set(steps).intersection({"consume", "transform", "report"}), set())
        check("missing transfer", bool(out["gaps"]) and out["partial"], True)
        return
    check("complete evidence", out["partial"], False)
    check("gaps", out["gaps"], [])
    for i, role in enumerate(("consume", "transform", "report")):
        check(role + " line", steps[role]["line"], k + SEGMENT + 1 + i)
        check(role + " time", steps[role]["time"], str(k + i))
    check("consumed", steps["consume"]["data"], "0xc")
    check("key", (steps["transform"]["key"], steps["report"]["key"]), (7, 7))
    check("address", steps["report"]["addr"], "0x100")


def run(root, lines):
    (root / "stages.map").write_text(RULES, encoding="ascii")
    controls = {}
    for mode in ("legal", "missing"):
        path = root / (mode + ".log")
        generate(path, 11, 8, mode)
        with closing(server(root, path)) as client:
            client.initialize()
            out, elapsed = timed(client, TOOL, {})
            validate(out, 8, mode)
            controls[mode] = {"status": out["status"], "ms": elapsed, "gaps": out["gaps"]}

    path = root / "full.log"
    k = ((lines - len(TAIL)) // SEGMENT - 1) * SEGMENT
    digest = generate(path, lines, k, "full")
    with closing(server(root, path)) as client:
        version = client.initialize()["server"]["version"]
        call = {"name": TOOL, "arguments": {}}
        durations = []
        segments = (lines + SEGMENT - 1) // SEGMENT
        for i in range(1, segments + 1):
            cold, elapsed = timed(client, **call)
            durations.append(elapsed)
            progress = cold["scan"]
            check("segments", progress["segments"], i)
            check("lines", progress["lines"], min(i * SEGMENT, lines))
            check("snapshot", progress["snapshot"]["status"], "saved")
            if i < segments:
                check("no premature timeline", cold["timeline"], [])
                call = cold["next_call"]
                check("continuation", call["name"], TOOL)
        validate(cold, k)
        size = progress["snapshot"]["bytes"]

    with closing(server(root, path)) as client:
        client.initialize()
        restored, restore_ms = timed(client, TOOL, {})
        scan = restored["scan"]
        check("restored", scan["snapshot"]["status"], "restored")
        check("snapshot bytes", scan["snapshot"]["bytes"], size)
        check("scan cache", scan["cache_hit"], True)
        check("first chain", restored["chain_cache_hit"], False)
        check("cold and restored", restored["timeline"], cold["timeline"])
        validate(restored, k)
        cached, repeat_ms = timed(client, TOOL, {})
        check("repeat", cached, {**restored, "chain_cache_hit": True})
        focused, focus_ms = timed(client, TOOL, {"time": str(k), "slot": 3})
        validate(focused, k)
        check("focused timeline", focused["timeline"], cold["timeline"])
        repeat, focus_repeat_ms = timed(client, TOOL, {"time": str(k), "slot": 3})
        check("focused repeat", repeat, {**focused, "chain_cache_hit": True})
    return {
        "version": version,
        "python": sys.version.split()[0],
        "platform": sys.platform,
        "lines": lines,
        "bytes": lines * WIDTH,
        "sha256": digest,
        "retire_line": k,
        "consume_line": k + SEGMENT + 1,
        "segments": segments,
        "snapshot_bytes": size,
        "cold_segments_ms": durations,
        "cold_ms": round(sum(durations), 3),
        "restored_ms": restore_ms,
        "repeat_ms": repeat_ms,
        "focused_ms": focus_ms,
        "focused_repeat_ms": focus_repeat_ms,
        "counts": cold["counts"],
        "controls": controls,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lines", type=int, default=250000)
    parser.add_argument("--work-dir", type=Path)
    args = parser.parse_args()
    minimum = 2 * SEGMENT + len(TAIL)
    if args.lines < minimum:
        parser.error(f"Use at least {minimum} lines")
    with TemporaryDirectory(dir=args.work_dir, prefix="rtl-chain-") as tmp:
        result = run(Path(tmp).resolve(), args.lines)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
