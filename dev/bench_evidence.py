"""Exercise multi-file windows, sampled transfers and SVA checks through stdio."""

import argparse
import json
from pathlib import Path
import statistics
import sys
from tempfile import TemporaryDirectory
import time

HOME = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HOME))

from mcp_bench import Stdio


SITES = [
    ("rtl/byte_stage.sv", 14), ("rtl/stream_top.sv", 14),
    ("rtl/byte_stage.sv", 22), ("rtl/stream_top.sv", 20),
    ("rtl/byte_stage.sv", 28),
]
OBS = (
    "ns=10 BUS scope=q clock=clk sample=pre awvalid=1 awready=0 wvalid=1 wready=1 data=42\n"
    "ns=20 BUS scope=q clock=clk sample=pre awvalid=1 awready=1 wvalid=0 wready=1 data=42\n"
    "ns=20 BUS scope=q clock=clk sample=post awvalid=0 awready=1 wvalid=1 wready=1 data=43\n"
)
PROP = ("assert property (@(posedge clk) disable iff (!rst_n) "
        "out_valid && !out_ready |=> out_valid && $stable(out_data));")


def windows(client, count):
    requests = [dict(file=f, line=n, context=0) for f, n in SITES]
    merged = dict(requests[0], windows=requests[1:])
    timings = {"separate_ms": [], "merged_ms": []}
    for sample in range(count + 1):
        for group in (list(timings) if sample % 2 else list(reversed(timings))):
            start = time.perf_counter()
            if group == "separate_ms":
                rows = [client.call("snippet", **args) for args in requests]
            else:
                root = client.call("snippet", **merged)
                rows = [root] + root["sources"]
            elapsed = 1000 * (time.perf_counter() - start)
            if sample:
                timings[group].append(elapsed)
            found = {}
            for row in rows:
                if row.get("truncated"):
                    raise RuntimeError("An example source window was truncated")
                for text in row["text"].splitlines():
                    if not text.startswith("---"):
                        line, body = text.split("  ", 1)
                        found[(row["file"], int(line))] = body
            expected = {(f, n): (HOME / "example" / f).read_text("utf8").splitlines()[n - 1]
                        for f, n in SITES}
            if found != expected:
                raise RuntimeError("Source line mismatch: " + repr(found))
    return {k: round(statistics.median(v), 3) for k, v in timings.items()}


def transfers(client):
    result = client.call("trace_events", beats=True)
    rows = result["rows"]
    expected = (("L1@10", "wait:aw", "go:w"), ("L2@20", "go:aw", "off:w"), ("L3@20", "post"))
    if (result["truncated"] or len(rows) != 3
            or result.get("same_time_lines") != [dict(pre=[2], post=[3])]
            or any(not set(tags) <= set(row.split()) for row, tags in zip(rows, expected))
            or "go:" in rows[2]):
        raise RuntimeError("Check independent AW/W gates and post sample: " + repr(rows))
    return rows


def feedback(client):
    """Two offline checks for a clipped window and a back-to-back transfer."""
    args = dict(file=SITES[0][0], line=SITES[0][1], context=0,
                windows=[dict(file=SITES[1][0], line=SITES[1][1], context=42)])
    err = client.rpc("tools/call", {"name": "snippet", "arguments": args}, 60)
    if not err.get("isError") or "cap_context" not in err["content"][0]["text"]:
        raise RuntimeError("Expected a recoverable window error")
    data = client.call("snippet", cap_context=True, **args)
    aux = data["sources"][0]
    change, = aux["context_adjustments"]
    if not (aux["truncated"] and change["requested"] == 42 and change["applied"] == 24
            and aux["file"] == SITES[1][0] and change["line"] == SITES[1][1]):
        raise RuntimeError("Missing adjustment for the second source")
    # A stall at E holds data at E+1, even if E+1 accepts the word.
    flags = []
    for expr in ("out_ready", "$past(out_ready)"):
        prop = PROP.replace("out_valid && $stable(out_data)",
                            "out_data == $past(out_data) + (" + expr + " ? 1 : 0)")
        draft = dict(brief=True, module="byte_stage", draft="~~~sv\n" + prop + "\n~~~")
        response = client.call("transaction_chain", answer_review=draft)
        item, = response["candidates"]["items"]
        flags.append(item.get("live_delta_gate", False))
    if flags != [True, False]:
        raise RuntimeError("Check the sampled delta risk in the brief review")
    return dict(context=change, live_then_sampled=flags)


def compile_examples(client, required):
    status = []
    for prop, wanted in ((PROP, "passed"), (PROP.replace("out_data", "wrong_data"), "failed")):
        args = dict(brief=True, module="byte_stage", draft="~~~sv\n" + prop + "\n~~~")
        result = client.call("transaction_chain", answer_review=args)["compilation"]
        actual = result["status"]
        status.append(actual)
        if actual == "unavailable" and not required:
            continue
        if result["simulated"] or actual != wanted or result["mode"] != "indexed":
            raise RuntimeError("Unexpected SVA check: " + repr(result))
    return status


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=5)
    parser.add_argument("--require-compiler", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.samples <= 100:
        parser.error("Use 1..100 timing samples")
    with TemporaryDirectory() as folder:
        root = Path(folder)
        capture = root / "capture.log"
        capture.write_bytes(OBS.encode("ascii"))
        cmd = [sys.executable, "-IB", "-X", "utf8", str(HOME / "lens.py"), "serve",
               "--root", str(HOME / "example"), "-f", "design.f", "--db", str(root / "demo.db"),
               "--capture", str(capture)]
        with (root / "server.log").open("wb") as log:
            client = Stdio(cmd, log)
            try:
                report = dict(server=client.initialize(), samples=args.samples, locations=len(SITES))
                client.build("index_refresh", 60)
                client.build("index_focus", 60, module="byte_stage", tier="full")
                report["medians"] = windows(client, args.samples)
                report["beats"] = transfers(client)
                report["sva"] = compile_examples(client, args.require_compiler)
                report["feedback"] = feedback(client)
                print(json.dumps(report, indent=2))
            finally:
                client.close()


if __name__ == "__main__":
    main()
