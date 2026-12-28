"""Black-box, offline MCP benchmark. All generated sources and DB files are temporary."""

import argparse
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import time


TOP = "bench_top"
MIB = 1024 * 1024
NOW = time.perf_counter


def net(i):
    return "seed" if i < 0 else "n%07d" % i


def generate(root, instances, files):
    leaf = b"module leaf(input d, output q);\nassign q = d;\nendmodule\n"
    (root / "leaf.v").write_bytes(leaf)
    top = root / "top.v"
    with top.open("w", encoding="ascii", newline="\n", buffering=MIB) as f:
        f.write("module %s(input seed, output result);\n" % TOP)
        prev = "seed"
        for i in range(instances):
            cur = net(i)
            f.write("wire %s;\n" % cur)
            if i % 2:
                f.write("leaf u%07d (\n  .d(%s),\n  .q(%s)\n);\n" % (i, prev, cur))
            else:
                f.write("leaf u%07d (.d(%s), .q(%s));\n" % (i, prev, cur))
            prev = cur
        f.write("assign result = %s;\nendmodule\n" % prev)
    top_bytes = top.stat().st_size
    if top_bytes > 200 * MIB:
        raise RuntimeError("Generated top exceeds 200 MiB")
    total = top_bytes + len(leaf)
    for i in range(files):
        if i % 500 == 0:
            folder = root / ("small_%04d" % (i // 500))
            folder.mkdir()
        name = "pad_%08d" % i
        total += (folder / (name + ".v")).write_bytes(
            ("module %s(input a, output b);\nassign b = a;\nendmodule\n" % name).encode("ascii")
        )
    return {
        "files": files + 2,
        "instances": instances,
        "top_MiB": round(top_bytes / MIB, 4),
        "top_lines": 3 + (instances // 2) * 7 + (instances % 2) * 2,
        "source_MiB": round(total / MIB, 4),
    }


class Stdio:
    def __init__(self, command, log):
        self.seq = 0
        self.messages = queue.Queue()
        options = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        self.proc = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, **options
        )
        self.worker = threading.Thread(target=self._read, daemon=True)
        self.worker.start()

    def memory(self):
        """Cumulative peak resident memory of the MCP child since launch."""
        try:
            if os.name == "nt":
                import ctypes as ct

                class Counters(ct.Structure):
                    _fields_ = [
                        ("cb", ct.c_ulong),
                        ("PageFaultCount", ct.c_ulong),
                        ("PeakWorkingSetSize", ct.c_size_t),
                        ("remaining", ct.c_size_t * 7),
                    ]

                data = Counters()
                data.cb = ct.sizeof(data)
                handle = ct.c_void_p(int(self.proc._handle))
                if ct.windll.psapi.GetProcessMemoryInfo(handle, ct.byref(data), data.cb):
                    return round(data.PeakWorkingSetSize / MIB, 3)
            elif sys.platform == "linux":
                with open(
                    "/proc/%d/status" % self.proc.pid, encoding="ascii", errors="replace"
                ) as f:
                    for line in f:
                        if line.startswith("VmHWM:"):
                            return round(int(line.split()[1]) / 1024, 3)
        except (AttributeError, ImportError, IndexError, OSError, TypeError, ValueError):
            pass
        return None

    def _read(self):
        try:
            for line in self.proc.stdout:
                self.messages.put(line)
        finally:
            self.messages.put(None)

    def close(self):
        p = self.proc
        try:
            p.stdin.close()
        except OSError:
            pass
        try:
            p.wait(timeout=3)
        except subprocess.TimeoutExpired:
            p.kill()
        finally:
            p.wait()
            self.worker.join()
            p.stdout.close()

    def rpc(self, method, params, timeout=60, notify=False):
        self.seq += 1
        request = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notify:
            request["id"] = self.seq
        self.proc.stdin.write((json.dumps(request) + "\n").encode("ascii"))
        self.proc.stdin.flush()
        if notify:
            return
        name = params.get("name", method)
        deadline = NOW() + timeout
        while True:
            try:
                raw = self.messages.get(timeout=max(0, deadline - NOW()))
            except queue.Empty:
                raise TimeoutError("No response to %s after %.1f s" % (name, timeout))
            if raw is None:
                raise RuntimeError(
                    "Server closed stdout during %s (exit %s)" % (name, self.proc.poll())
                )
            try:
                response = json.loads(raw)
            except ValueError:
                raise RuntimeError("Non-JSON stdout during %s: %r" % (name, raw[:400]))
            if "id" not in response and "method" in response:
                continue
            if response.get("id") != self.seq or "result" not in response:
                raise RuntimeError("%s RPC failed: %s" % (name, str(response)[:1000]))
            return response["result"]

    def call(self, tool, timeout=60, **args):
        result = self.rpc("tools/call", {"name": tool, "arguments": args}, timeout)
        try:
            text = result["content"][0]["text"]
            if not result.get("isError"):
                return json.loads(text)
        except (IndexError, KeyError, ValueError, TypeError):
            pass
        raise RuntimeError("%s tool failed: %s" % (tool, str(result)[:1200]))

    def initialize(self):
        init = self.rpc(
            "initialize",
            {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "rtl-lens-bench", "version": "1"},
            },
        )
        self.rpc("notifications/initialized", {}, notify=True)
        tools = {t["name"] for t in self.rpc("tools/list", {})["tools"]}
        missing = {
            "find",
            "signal",
            "hierarchy",
            "index_refresh",
            "index_status",
            "index_focus",
            "overview",
            "snippet",
            "search_file",
        } - tools
        if missing:
            raise RuntimeError("Missing MCP tools: " + ", ".join(sorted(missing)))
        return {
            "server": init["serverInfo"],
            "protocol": init["protocolVersion"],
            "tools": len(tools),
        }

    def build(self, name, timeout, **args):
        start = NOW()
        last = self.call(name, timeout=timeout, **args)
        if not last.get("accepted"):
            raise RuntimeError("%s %s not accepted: %s" % (name, args, str(last)[:1000]))
        polls = 0
        while True:
            if last.get("state") in ("error", "interrupted", "cancelled"):
                raise RuntimeError("%s %s: %s" % (name, args, str(last)[:1600]))
            left = timeout - (NOW() - start)
            if left <= 0:
                raise TimeoutError(
                    "%s %s timed out, last state: %s" % (name, args, str(last)[:1000])
                )
            # The server takes an integer, so poll non-blocking in the last fraction.
            wait = min(1, int(left))
            last = self.call("index_status", timeout=min(left, 60), wait_seconds=wait)
            polls += 1
            state = last.get("state")
            if state == "ready":
                elapsed = NOW() - start
                job = last.get("last_job_here") or {}
                if (
                    job.get("stage") != "complete"
                    or job.get("action") != name[6:]
                    or job.get("issues") != 0
                ):
                    raise RuntimeError("Unexpected job for %s: %s" % (name, str(last)[:1200]))
                return {
                    "elapsed_s": round(elapsed, 6),
                    "status_polls": polls,
                    "indexed": job["indexed"],
                    "reused": job["reused"],
                    "peak_rss_MiB": self.memory(),
                }
            if state == "empty" and NOW() - start < 2:
                pass
            elif state != "running":
                raise RuntimeError("%s %s did not complete: %s" % (name, args, str(last)[:1600]))
            if not wait or state == "empty":
                time.sleep(min(0.01, max(0, timeout - (NOW() - start))))


def tier(client, name, expect=None):
    rows = client.call("find", kind="module", name=name)["items"]
    if len(rows) != 1 or rows[0]["name"] != name or (expect and rows[0]["tier"] != expect):
        raise RuntimeError("Expected %s tier %s, got %s" % (name, expect, str(rows)[:500]))
    return rows[0]["tier"]


def exercise(c, db, args, report):
    report["mcp"] = c.initialize()
    if args.profile:
        report["mcp"]["profile"] = args.profile
        expected = 14 if args.profile == "lean" else 17
        if report["mcp"]["tools"] != expected:
            raise RuntimeError("Unexpected managed tool count for " + args.profile)
    n = args.instances
    tail = "u%07d" % (n - 1)

    def build(phase, module=None, level=None):
        report["phase"] = phase
        if module:
            step = c.build("index_focus", args.timeout, module=module, tier=level)
        else:
            step = c.build("index_refresh", args.timeout)
        report[phase] = step
        expected = (
            (1, 0)
            if module
            else ((0, args.files + 2) if phase == "refresh" else (args.files + 2, 0))
        )
        actual = (step["indexed"], step["reused"])
        if actual != expected:
            raise RuntimeError(
                "%s expected (indexed, reused) = %r, got %r" % (phase, expected, actual)
            )
        step["index_MiB"] = round(db.stat().st_size / MIB, 4)
        step["top_tier"] = tier(c, TOP, level or ("full" if phase == "refresh" else "units"))
        step["leaf_tier"] = tier(c, "leaf")
        return step

    units = build("units")
    overview = c.call("overview")
    units["files"] = sum(row["files"] for row in overview["sources"])
    if units["files"] != args.files + 2 or overview.get("issues"):
        raise RuntimeError("Incomplete initial scan: %s" % str(overview)[:1000])
    if args.files:
        tier(c, "pad_%08d" % (args.files - 1), "units")
    tail_line = 3 + 7 * ((n - 1) // 2) + 2 * ((n - 1) % 2)
    if tail not in c.call("snippet", file="top.v", line=tail_line, context=0)["text"]:
        raise RuntimeError("Tail instance not found in units snippet at %d" % tail_line)
    t0 = NOW()
    line = 1
    pages = 0
    while line is not None:
        result = c.call("search_file", file="top.v", text=tail, line=line, whole_word=True)
        pages += 1
        if result["items"]:
            if result["items"][0]["line"] != tail_line:
                raise RuntimeError("Search returned an unintended instance")
            break
        if result["next_line"] is not None and result["next_line"] <= line:
            raise RuntimeError("Search pagination stopped advancing")
        line = result["next_line"]
    else:
        raise RuntimeError("Missing tail instance in raw text")
    units.update(tail_search_ms=round(1000 * (NOW() - t0), 3), pages=pages)
    mapped = build("map", TOP, "map")
    t0 = NOW()
    edges = c.call("hierarchy", module=TOP, grouped=True, depth=1)["edges"]
    mapped["grouped_ms"] = round(1000 * (NOW() - t0), 3)
    if [(r["target"], r["source_sites"]) for r in edges] != [("leaf", n)]:
        raise RuntimeError("Expected %d leaf instances, got %s" % (n, str(edges)[:500]))
    mapped["source_sites"] = n
    full = build("full", TOP, "full")
    if full["leaf_tier"] != "full":
        build("leaf_full", "leaf", "full")

    def trace(step):
        t0 = NOW()
        reply = c.call("signal", module=TOP, signal="result", depth=4)
        step["signal_ms"] = round(1000 * (NOW() - t0), 3)
        rows = reply["steps"]
        ports = {
            r["target"]: r["detail"] for r in rows if r["kind"] == "bind" and r["name"] == tail
        }
        drivers = {r["at"]: r["detail"] for r in rows if r["kind"] == "driver"}
        if (
            ports != {"q": net(n - 1), "d": net(n - 2)}
            or drivers.get("leaf.q") != "d"
            or drivers.get(TOP + ".result") != net(n - 1)
        ):
            raise RuntimeError("Tail signal failed through %s: %s" % (tail, str(reply)[:1600]))
        step["tail_instance"] = tail
        step["verified_ports"] = ports

    trace(full)
    refreshed = build("refresh")
    if refreshed["leaf_tier"] != "full":
        raise RuntimeError("Refresh lost leaf connectivity")
    trace(refreshed)
    report["phase"] = "passed"


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--profile", choices=("lean", "full"), help="Test a specific MCP tool list")
    ap.add_argument("--instances", type=int, default=100000)
    ap.add_argument(
        "--files",
        "--small-files",
        dest="files",
        type=int,
        default=1000,
        help="Additional small .v files, excluding top.v and leaf.v",
    )
    ap.add_argument("--scratch", type=Path, default=Path.cwd())
    ap.add_argument("--timeout", type=float, default=1800, help="Seconds per indexing phase")
    args = ap.parse_args()
    if not (1 <= args.instances <= 2500000 and 0 <= args.files <= 1000000):
        ap.error("Use 1..2500000 instances and 0..1000000 small files")
    if not (0 < args.timeout <= 86400) or not args.scratch.is_dir():
        ap.error("Use a positive timeout up to 86400 seconds and an existing scratch directory")
    report = {"platform": sys.platform, "phase": "generate"}
    t0 = NOW()
    with tempfile.TemporaryDirectory(dir=str(args.scratch.resolve()), prefix="rtl_mcp_") as tmp:
        root, db = Path(tmp) / "src", Path(tmp) / "managed.db"
        root.mkdir()
        report["input"] = generate(root, args.instances, args.files)
        report["generate_s"] = round(NOW() - t0, 6)
        report["phase"] = "initialize"
        cmd = [
            sys.executable,
            "-I",
            "-B",
            str(Path(__file__).resolve().with_name("lens.py")),
            "serve",
            "--root",
            str(root),
            "--db",
            str(db),
        ]
        if args.profile:
            cmd.extend(["--profile", args.profile])
        with tempfile.TemporaryFile(dir=tmp) as log:
            c = Stdio(cmd, log)
            try:
                try:
                    exercise(c, db, args, report)
                finally:
                    c.close()
            except Exception as exc:
                log.seek(max(0, log.seek(0, 2) - 1800))
                report["error"] = str(exc)
                report["server_stderr"] = log.read(1800).decode("utf-8", "replace")
                print(json.dumps(report), file=sys.stderr)
                return 1
    report["total_s"] = round(NOW() - t0, 6)
    print(json.dumps(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
