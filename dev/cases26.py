"""Fixed diagnostic regression, in-process and offline. Run once per trusted checkout."""

import argparse
import json
from pathlib import Path
import statistics
import sys
import tempfile
import time

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--lens", type=Path, default=Path(__file__).resolve().parents[1])
engine = parser.parse_args().lens.resolve()
sys.path[:0] = [str(engine), str(engine / "tests")]
from test_debug_selection import Selection
from protocol import INFO
from evidence import Source
from transaction_trace import trace
from debug_scopes import probe

rtl = """module tracker(input logic clk, rst, step, irq, err, input logic [31:0] addr);
logic [15:0] packet_count; logic irq_pending; logic [31:0] error_addr;
always_ff @(posedge clk) begin
  if (rst) packet_count <= 0;
  else if (step) packet_count <= packet_count + 1;
end
always_ff @(posedge clk) if (err) error_addr <= addr;
always_ff @(posedge clk) if (irq) irq_pending <= 1;
endmodule
"""

cases = [
    ("报文计数器递增两次", 5),
    ("报文计数器递增两次，清零功能正常", 5),
    ("清零功能正常，报文计数器递增两次", 5),
    ("报文计数器递增两次，清零功能也正常", 5),
    ("计数器停滞", 5),
    ("计数器停滞，错误地址都正常", 5),
    ("错误地址都正常，计数器停滞", 5),
    ("中断正常，报文计数器未递增", 5),
    ("报文计数器无法清零，错误地址正确", 4),
    ("错误地址记录错误，计数器都正常", 7),
    ("中断一直不置位，计数器正常", 8),
    ("报文计数器已清零，但之后一直不递增", 5),
]
out = dict(server=INFO)
for level in ["units", "full"]:
    t = Selection()
    try:
        t.project({"tracker.sv": rtl}, level)
        data = []
        for s, expected in cases:
            r = t.ask(s)
            lines = [x["line"] for x in r["signals"]]
            data.append(
                dict(
                    text=s,
                    expected=expected,
                    top3=lines[:3],
                    hit=bool(lines and lines[0] == expected),
                    any3=expected in lines[:3],
                )
            )
        timings = []
        for _ in range(5):
            start = time.perf_counter()
            for s, expected in cases:
                t.ask(s)
            timings.append(round((time.perf_counter() - start) * 1000 / len(cases), 3))
        out[level] = dict(
            top1=sum(c["hit"] for c in data),
            top3=sum(c["any3"] for c in data),
            cases=data,
            median_ms=statistics.median(timings),
            raw_ms=timings,
        )
    finally:
        t.doCleanups()
t = Selection()
try:
    t.project(
        {
            f"p{i:04d}.sv": f"module b{i}(input logic valid,output logic ready); assign ready=valid; endmodule\n"
            for i in range(1000)
        },
        "full",
    )
    out["file_probes"] = {
        s: sum(bool(probe(t.reader.db, [s], [], f"p{i:04d}.sv")) for i in range(1000))
        for s in ["valid", "ready"]
    }
finally:
    t.doCleanups()
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    log = root / "test.log"
    text = "ns=1 ACCEPT id=4 slot=2 stream=0\nns=2 RETURN id=4 data=0xdeadbeef\nns=3 REPLAY stream=0 slot=2 data="
    out["logs"] = []
    for suffix in ["0xdeadbeef\n", "0xdeadbeef", "0xdead", "0xdead\n"]:
        log.write_bytes((text + suffix).encode())
        r = trace(Source(log))
        out["logs"].append(
            dict(
                suffix=suffix,
                mismatch=r["counts"]["replay_mismatch"],
                complete=r["scan"]["complete"],
                partial=r["partial"],
                warnings=r["warnings"],
            )
        )
    log.write_bytes(b"".join(f"ns={i} RESET\n".encode() for i in range(120001)))
    times = []
    for i in range(4):
        source = Source(log)
        start = time.perf_counter()
        r = trace(source, segments=2)
        if not r["scan"]["complete"] or r["partial"] or r["scan"]["lines"] != 120001:
            raise RuntimeError("Unexpected RESET-only coverage")
        times.append(round(time.perf_counter() - start, 4))
    out["stream"] = dict(times=times, median_s=statistics.median(times[1:]))
print(json.dumps(out, indent=2, ensure_ascii=False))
