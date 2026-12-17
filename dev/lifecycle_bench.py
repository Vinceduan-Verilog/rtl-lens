"""Run python -IB dev/lifecycle_bench.py. Measure sequential MCP queries, excluding setup."""

import argparse
import json
import sys
from contextlib import closing
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parent))
from chain_bench import server
from guidance_bench import BODY, DEMO, MIB, TAIL, check

TOOL = "transaction_chain"
CASES = ("public", "mismatch", "mislinked", "sparse", "1MiB", "1MiB+1")
VALID = ("public", "sparse", "1MiB", "1MiB+1")
SOFTWARE = {"slot": 2, "time": "40"}
CLAIMS = {
    "current_accept_line": 10,
    "source_post_time": "24",
    "capture_post_time": "24",
    "update_post_time": "34",
    "poll_done_data": 0,
    "poll_error_data": 4,
    "physical_writer_accept_line": 4,
}


def generate(root, case):
    """Keep physical CDC anchors aligned except in the deliberate mislink control."""
    rows = (DEMO / "crossing.txt").read_bytes().replace(b"\r\n", b"\n").splitlines(True)
    check("demo line count", len(rows), 33)
    prefix = b""
    before = gap = 0
    if case.startswith("1MiB"):
        # A dense prefix of full transactions and a final padding row.
        before = 16320 + 1
        check("whole background groups", (before - 1) % len(BODY), 0)
        prefix = b"".join(
            f"ns=0.{i:05} {BODY[i % len(BODY)]}".encode("ascii").ljust(63) + b"\n"
            for i in range(before - 1)
        )
    elif case == "sparse":
        gap = 120000
    elif case == "mismatch":
        check("capture code", b"code=0x5" in rows[21], True)
        rows[21] = rows[21].replace(b"code=0x5", b"code=0x6")
    anchor = before + gap + 17
    ref = anchor + int(case == "mislinked")
    rows[17] = rows[17].replace(b"anchor=17", f"anchor={ref}".encode("ascii"))
    path = root / "events.log"
    suffix = b"".join(rows[:15]) + b"PAD\n" * gap + b"".join(rows[15:])
    if prefix:
        size = MIB + int(case.endswith("+1"))
        padding = size - len(prefix) - len(suffix)
        check("valid padding length", 4 <= padding <= 8192, True)
        prefix += b"PAD".ljust(padding - 1) + b"\n"
        check("boundary bytes", len(prefix) + len(suffix), size)
    path.write_bytes(prefix + suffix)
    (root / "stages.map").write_bytes((DEMO / "chain.map").read_bytes())
    return path, before, anchor


def validate(result, case, before, anchor):
    check("selected", result["status"], "found")
    check("consumed", result["consume_observed"], True)
    life = result["ownership_lifecycle"]
    check("pick matched", life["first_pick_risk"]["new_accept_line"], before + 4)
    check("owner", life["reuse"]["accept_line"], before + 10)
    check("surviving owner", life["release"]["survivor_is_previous"], True)
    check("concurrent retirement", life["replay"]["previous_retires_same_edge"], True)
    check("response", life["replay"]["relative_to_return"], "early")
    crossing = result["clock_crossing"]
    report = result["edge_semantics"]["report"]
    check("report time", report["report_sample"], "24")
    if case not in VALID:
        check("no clock verdict", crossing["status"], "partial")
        check("no outcome", "outcome" in crossing, False)
        check("unconfirmed", report["phase"], "unconfirmed")
        check("clock gap", bool(crossing["gaps"]), True)
        if case == "mismatch":
            check("code mismatch", "code" in crossing["gaps"][0].lower(), True)
        else:
            check("bad anchor", crossing["anchored"], False)
        return
    check("complete", crossing["status"], "complete")
    check("upstream link", crossing["anchored"], True)
    check("transform line", crossing["anchor"], anchor)
    check("clock outcome", crossing["outcome"], "error")
    check("post time", report["source_post"], "23")
    events = crossing["events"]
    check("old code", events["source_pre"]["code"], "0x0")
    check("captured code", events["capture_post"]["code"], "0x5")
    check("prior busy", events["pre_update_busy"]["data"], "0x4")
    check("poll line", events["poll_error"]["line"], anchor + 16)
    check("poll time", events["poll_error"]["time"], "40")
    check("poll data", events["poll_error"]["data"], "0x4")


def run(root, case):
    path, before, anchor = generate(root, case)
    size = path.stat().st_size
    timings, lengths = {}, {}

    def call(label, args=None, name=TOOL):
        start = perf_counter()
        response = client.rpc("tools/call", {"name": name, "arguments": args or {}})
        text = response["content"][0]["text"]
        check(label + " MCP error", response.get("isError", False), False)
        value = json.loads(text)
        timings[label] = (perf_counter() - start) * 1000
        lengths[label] = len(text.encode("utf8"))
        check("MCP text budget", lengths[label] <= 14500, True)
        return value

    with closing(server(root, path)) as client:
        version = client.initialize()["server"]["version"]
        tail = call("tail", TAIL, "trace_events")
        packet = tail["transaction_evidence"]
        check("final row", tail["rows"][-1]["line"], anchor + 16)
        if size > MIB:
            check("automatic deferral", packet["status"], "deferred")
            check("explicit continuation", packet["next_call"], {"name": TOOL, "arguments": {}})
        elif case == "sparse":
            check("partial scan", packet["status"], "indexing")
            check("continuation", packet["next_call"]["name"], TOOL)
        else:
            validate(packet, case, before, anchor)
        args = packet["next_call"]["arguments"]
        first = call("chain", args)
        validate(first, case, before, anchor)
        check("segment count", first["scan"]["segments"], 2 if case == "sparse" else 1)
        check("snapshot saved", first["scan"]["snapshot"]["status"], "saved")
        check("chain cache", first["chain_cache_hit"], size <= MIB and case != "sparse")
        warm = call("tail_repeat", TAIL, "trace_events")
        check("tail rows", warm["rows"], tail["rows"])
        validate(warm["transaction_evidence"], case, before, anchor)

    with closing(server(root, path)) as client:
        client.initialize()
        restored = call("restored")
        check("snapshot restored", restored["scan"]["snapshot"]["status"], "restored")
        check("no chain cache after restart", restored["chain_cache_hit"], False)
        for field in ("timeline", "ownership_lifecycle", "clock_crossing", "edge_semantics"):
            check("restored " + field, restored[field], first[field])
        repeat = call("repeat")
        check("repeat result", repeat, {**restored, "chain_cache_hit": True})
        claims = dict(
            CLAIMS, current_accept_line=before + 10, physical_writer_accept_line=before + 4
        )
        focused = call("software", dict(SOFTWARE, claims=claims))
        validate(focused, case, before, anchor)
        check("software range", focused["range"], "in_range" if case in VALID else "after_last")
        if case in VALID:
            check("ownership range", focused["ownership_range"], "after_last")
        check("all claims", set(focused["proof"]["claims"]), set(claims))
        for name, claim in focused["proof"]["claims"].items():
            expected = "supported"
            if name == "physical_writer_accept_line" or (
                case not in VALID and name != "current_accept_line"
            ):
                expected = "unknown"
            elif name == "source_post_time":
                expected = "contradicted"
            check(name, claim["status"], expected)
        again = call("software_repeat", SOFTWARE)
        check("focused cache", again["chain_cache_hit"], True)
        check("no persistent claims", again["proof"]["claims"], {})
        check("same clock evidence", again["clock_crossing"], focused["clock_crossing"])
        standalone = call("standalone", {"clock_line": anchor + 1})
        check("no attribution", standalone["clock_crossing"]["anchored"], False)
        check("standalone", standalone["status"], "partial" if case == "mismatch" else "complete")
        check("no timeline", standalone["timeline"], [])
    return version, size, timings, max(lengths.values())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--case", choices=CASES)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("Use one or more rounds")
    for case in (args.case,) if args.case else CASES:
        trials = []
        largest = 0
        for _ in range(args.rounds):
            with TemporaryDirectory(prefix="rtl-lifecycle-") as tmp:
                version, size, elapsed, length = run(Path(tmp).resolve(), case)
            trials.append(elapsed)
            largest = max(largest, length)
        print(
            json.dumps(
                {
                    "case": case,
                    "version": version,
                    "python": sys.version.split()[0],
                    "platform": sys.platform,
                    "rounds": args.rounds,
                    "capture_bytes": size,
                    "max_text_bytes": largest,
                    "median_ms": {k: round(median(t[k] for t in trials), 3) for k in trials[0]},
                }
            ),
            flush=True,
        )


if __name__ == "__main__":
    main()
