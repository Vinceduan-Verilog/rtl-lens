"""Run python -IB dev/guidance_bench.py. MCP round trips exclude setup and initialization."""

import json
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parent))
from transaction_bench import BODY, ROOT, Stdio, check

DEMO = ROOT / "dev" / "ownership"
MIB = 1 << 20
TAIL = {"tail": True, "limit": 6}


def generate(path, size):
    suffix = (DEMO / "chain.txt").read_bytes().replace(b"\r\n", b"\n")
    count = (MIB - len(suffix) - 4) // (64 * len(BODY)) * len(BODY)
    with path.open("wb") as stream:
        for i in range(count):
            row = f"ns=0.{i:05} {BODY[i % len(BODY)]}".encode("ascii")
            stream.write(row.ljust(63) + b"\n")
        stream.write(b"PAD".ljust(size - stream.tell() - len(suffix) - 1) + b"\n")
        stream.write(suffix)
    check("capture bytes", path.stat().st_size, size)
    return count + 1


def query(client, label, name, arguments):
    start = perf_counter()
    result = client.rpc("tools/call", {"name": name, "arguments": arguments})
    text = result["content"][0]["text"]
    check("tool error", bool(result.get("isError")), False)
    out = json.loads(text)
    ms = round((perf_counter() - start) * 1000, 3)
    size = len(text.encode("utf8"))
    check("MCP text budget", size <= 14500, True)
    print(label, ms, size)
    return out


def measure(root, size, mapped):
    path = root / "events.log"
    base = generate(path, size)
    cmd = [
        sys.executable,
        "-IB",
        str(ROOT / "lens.py"),
        "serve",
        "--root",
        str(root),
        "--db",
        str(root / "index.db"),
        "--capture",
        str(path),
    ]
    if mapped:
        cmd.extend(["--chain-map", str(DEMO / "chain.map")])
    print(f"bytes={size} mapped={mapped} prefix_lines={base} | query ms text_bytes")
    with closing(Stdio(cmd, subprocess.DEVNULL)) as client:
        client.initialize()
        cold = query(client, "tail_cold", "trace_events", TAIL)
        packet = cold.get("transaction_evidence")
        if not mapped:
            check("unconfigured", packet, None)
        elif size > MIB:
            check("deferred", packet["status"], "deferred")
            check("resume", packet["next_call"], {"name": "transaction_chain", "arguments": {}})
        repeat = query(client, "tail_repeat", "trace_events", TAIL)
        check("repeat", repeat.get("transaction_evidence"), packet)
        check("tail count", len(cold["rows"]), TAIL["limit"])
        check("report line", cold["rows"][-1]["line"], base + 18)
        claims = {
            "previous_accept_line": base + 4,
            "current_accept_line": base + 2,
            "consume_line": base + 16,
            "physical_writer_accept_line": base + 4,
        }
        for n in (1, 2):
            chain = query(client, f"claims_{n}", "transaction_chain", {"claims": claims})
            verdicts = chain["proof"]["claims"]
            check(
                "verdicts",
                {k: v["status"] for k, v in verdicts.items()},
                {
                    "previous_accept_line": "supported",
                    "current_accept_line": "contradicted",
                    "consume_line": "supported" if mapped else "unknown",
                    "physical_writer_accept_line": "unknown",
                },
            )
            check("owner", verdicts["current_accept_line"]["observed"], base + 10)
        warm = query(client, "tail_warm", "trace_events", TAIL)
        check("tail rows", warm["rows"], cold["rows"])
        if not mapped:
            check("unconfigured", warm.get("transaction_evidence"), None)
            return
        evidence = warm["transaction_evidence"]
        check("matched", evidence["status"], "found")
        check(
            "edge",
            [(s["line"], s["time"]) for s in evidence["steps"] if s["action"] == "consume"],
            [(base + 16, "22")],
        )
        check("paired data", evidence["links"]["matches_return"], False)
        if size == MIB:
            check("automatic evidence", packet, evidence)


if __name__ == "__main__":
    for size, mapped in ((MIB, False), (MIB, True), (MIB + 1, True)):
        with TemporaryDirectory() as tmp:
            measure(Path(tmp), size, mapped)
