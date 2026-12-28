"""Check the bundled capture.sv dump via an isolated RTL Lens stdio session."""

import argparse
import csv
import json
import select
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
LENS = [sys.executable, "-IB", str(HERE.parents[1] / "lens.py")]
TARGET = dict(module="capture", signal="q", scope="tb.dut")
NETS = {"clk", "rst_n", "en", "data", "q"}


def check(label, actual, expected):
    if actual != expected:
        raise RuntimeError(f"{label} expected {expected!r}, saw {actual!r}")


def hwm(pid):
    """Linux per-process resident high-water mark, if still accessible."""
    try:
        for line in Path(f"/proc/{pid}/status").read_bytes().splitlines():
            if line.startswith(b"VmHWM:"):
                return int(line.split()[1])
    except OSError:
        pass
    return 0


def reply(proc):
    # At most one outstanding request. Short-lived helpers can escape sampling.
    reader_kib = 0
    if sys.platform.startswith("linux"):
        children = Path(f"/proc/{proc.pid}/task/{proc.pid}/children")
        deadline = time.monotonic() + 60
        while not select.select([proc.stdout], [], [], 0.005)[0]:
            if time.monotonic() >= deadline:
                raise RuntimeError("MCP reply timed out")
            try:
                for child in children.read_bytes().split():
                    reader_kib = max(reader_kib, hwm(int(child)))
            except OSError:
                pass
    line = proc.stdout.readline()
    if not line:
        raise RuntimeError("MCP server exited before replying")
    return json.loads(line), reader_kib


class Session:
    def __init__(self, proc):
        self.proc = proc
        self.serial = 0

    def rpc(self, method, label, **params):
        start = time.perf_counter()
        self.serial += 1
        msg = dict(jsonrpc="2.0", id=self.serial, method=method, params=params)
        self.proc.stdin.write((json.dumps(msg) + "\n").encode())
        self.proc.stdin.flush()
        res, peak = reply(self.proc)
        ms = (time.perf_counter() - start) * 1000
        print(f"{label:21} {ms:9.2f} ms   reader sampled HWM {peak or 'n/a'} KiB")
        check("response id", res["id"], self.serial)
        if "error" in res:
            raise RuntimeError(f"{label} {res['error']}")
        data = res["result"]
        if data.get("isError"):
            raise RuntimeError(f"{label} {data['content'][0]['text']}")
        return data

    def call(self, name, case="", **args):
        result = self.rpc("tools/call", (name + " " + case).strip(), name=name, arguments=args)
        return result["structuredContent"]


def compare_verdi(path, timeline):
    """Compare the six rows emitted by the documented capture.sv export."""
    if path.stat().st_size > 16384:
        raise ValueError("Expected the six-row capture.sv CSV")
    with path.open("r", encoding="utf-8-sig", newline="") as file:
        rows = csv.reader(file, strict=True)
        check("Verdi columns", next(rows, []), ["Time(1ps)", "CLK", "RESET", "ENABLE", "DIN", "Q"])
        check("Verdi comparison edge count", len(timeline), 3)
        for ps, edge in zip((15, 25, 35), timeline):
            for phase, t in (("before", ps - 5), ("at", ps)):
                signal = edge[phase]
                data = format(int(signal["data"], 16), "08b")
                q = format(int(signal["q"], 16), "02x")
                check(f"Verdi {t}ps", [v.lower() for v in next(rows, [])],
                      [str(t), signal["clk"], signal["rst_n"], signal["en"], data, q])
        check("unexpected Verdi tail", next(rows, None), None)


def verify(client, verdi_csv=None):
    response = client.rpc(
        "initialize",
        "initialize",
        protocolVersion="2025-11-25",
        clientInfo=dict(name="fsdb-smoke", version="1"),
        capabilities={},
    )
    print("MCP", response["serverInfo"]["name"], response["serverInfo"]["version"])
    client.proc.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
    client.proc.stdin.flush()
    tools = client.rpc("tools/list", "tools/list")["tools"]
    names = {t["name"] for t in tools}
    check("missing tools", {"wave_plan", "wave_info", "wave_scopes", "wave_read"} - names, set())
    plan = client.call("wave_plan", **TARGET, start="10ps", end="35ps")
    check("driver", plan["status"], "found")
    check("static only", plan["observed"], False)
    check("RTL candidates", set(plan["signals"]), NETS)
    info = client.call("wave_info")
    unit = info["time_unit"]
    ticks = {"1fs": 1000, "10fs": 100, "100fs": 10, "1ps": 1}.get(unit)
    if ticks is None:
        raise RuntimeError(f"Expected a capture with 1ps or finer precision, saw {unit}")

    def tick(ps):
        return str(ticks * ps)

    scopes = client.call("wave_scopes", signal="q", prefix="tb")
    check("dumped target", TARGET["scope"] in scopes["scopes"], True)
    check("follow-up", plan["next_call"]["name"], "wave_read")
    next_args = dict(plan["next_call"]["arguments"])
    check("planned clock", next_args.setdefault("clock", "clk"), "clk")
    edges = client.call("wave_read", "edges", **next_args)
    check("edge status", edges["status"], "observed")
    check("start tick", edges["start_tick"], tick(10))
    check("coverage through", edges["through_tick"], tick(35))
    check("widths", edges["widths"], dict(clk=1, rst_n=1, en=1, data=8, q=8))
    check("initial", edges["initial"], dict(clk="0", rst_n="1", en="1", data="0x25", q="0x00"))
    samples = (
        (15, "1", "0x25", "0x00", "0x25"),
        (25, "0", "0x7e", "0x25", "0x25"),
        (35, "1", "0xb4", "0x25", "0xb4"),
    )
    check("rising edge count", len(edges["timeline"]), len(samples))
    for index, (ps, en, data, old, new) in enumerate(samples):
        row = edges["timeline"][index]
        check(f"{ps}ps tick", row["tick"], tick(ps))
        pins = dict(rst_n="1", en=en, data=data)
        check(f"{ps}ps before", row["before"], dict(pins, clk="0", q=old))
        check(f"{ps}ps at", row["at"], dict(pins, clk="1", q=new))
        check(f"{ps}ps glitches", row.get("same_tick", {}), {})

    raw = client.call("wave_read", "bounds", **TARGET, start=tick(15), end=tick(35), select=["q"])
    check("raw status", raw["status"], "observed")
    check("left boundary", raw["initial"], {"q": "0x25"})
    check("right boundary", raw["timeline"], [dict(tick=tick(35), changes={"q": ["0xb4"]})])

    cut = client.call(
        "wave_read", "limit", **TARGET, start="10ps", end="35ps", select=["clk"], changes=2
    )
    check("limited window", cut["status"], "partial")
    check("cut reason", "change_limit" in cut["stops"], True)
    check("incomplete coverage", int(cut["through_tick"]) < int(tick(35)), True)
    if verdi_csv is not None:
        compare_verdi(verdi_csv, edges["timeline"])
        print("PASS Verdi CSV: 6 timestamps, 30 pin values, 1ps units")
    print(f"FSDB unit {unit}   reader address-space cap {info['reader_mib']} MiB")
    print(f"Server HWM {hwm(client.proc.pid) or 'n/a'} KiB. Child samples are lower bounds.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fsdb", required=True, help="Closed capture.fsdb from the example")
    parser.add_argument("--fsdb-reader", required=True, help="Absolute path to the trusted helper")
    parser.add_argument("--fsdb-mib", type=int, default=4096)
    parser.add_argument("--profile", choices=("lean", "full"), default="full")
    parser.add_argument("--verdi-csv", type=Path, help="Independent capture.sv fsdbreport export")
    args = parser.parse_args()
    with TemporaryDirectory() as tmp:
        db = ["--db", str(Path(tmp) / "index.db")]
        subprocess.run(
            [*LENS, "index", *db, "--root", str(HERE), "--source", "capture.sv", "--mode", "full"],
            check=True,
            timeout=60,
        )
        cmd = [
            *LENS,
            "serve",
            "--profile",
            args.profile,
            *db,
            "--fsdb",
            args.fsdb,
            "--fsdb-reader",
            args.fsdb_reader,
            "--fsdb-mib",
            str(args.fsdb_mib),
        ]
        with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
            try:
                verify(Session(proc), args.verdi_csv)
                proc.stdin.close()
                check("server exit", proc.wait(timeout=5), 0)
            finally:
                if proc.poll() is None:
                    proc.kill()
    print("PASS example waveform and MCP contract. Large-design capacity remains untested.")


if __name__ == "__main__":
    main()
