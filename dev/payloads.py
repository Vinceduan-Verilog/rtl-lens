"""Offline symptom retrieval and snippet checks on original synthetic SystemVerilog.

Run python3 -I -B dev/payloads.py --lens /path/to/trusted/checkout
Use --freeze to print the fixtures' hashes and scoring key without running Lens.
Each decoder deliberately slices too early. Address and queue questions describe
hypothetical failures. The snippet probes use known locations independently of
retrieval. None of these checks demonstrates runtime causality.
"""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory


RTL = {
    "print_raster": """module print_raster (
    input wire clk, rst_n, arm, advance, stripe_end,
    input wire [23:0] sheet_base, stripe_pitch,
    input wire [95:0] ink_data, proof_data,
    input wire [1:0] dot_index,
    output logic [23:0] fetch_addr, stripe_base,
    output wire [23:0] dot_rgb, proof_rgb
);
wire [6:0] bit_offset = {5'd0, dot_index} * 7'd24;
assign dot_rgb = ink_data[23:0] >> bit_offset;

always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n)
        stripe_base <= 24'd0;
    else if (arm)
        stripe_base <= sheet_base;
    else if (advance && stripe_end)
        stripe_base <= stripe_base + stripe_pitch;
end

always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n)
        fetch_addr <= 24'd0;
    else if (arm)
        fetch_addr <= sheet_base;
    else if (advance && stripe_end)
        fetch_addr <= stripe_base + stripe_pitch;
    else if (advance)
        fetch_addr <= fetch_addr + 24'd12;
end

wire [95:0] proof_window = proof_data >> bit_offset;
assign proof_rgb = proof_window[23:0];
endmodule
""",
    "echo_recorder": """module echo_recorder (
    input wire clk, rst_n, arm, commit, block_last,
    input wire [31:0] capture_start, status_start,
    input wire [127:0] echo_word, reference_word,
    input wire [2:0] sample_sel,
    output logic [31:0] record_addr, marker_addr,
    output logic [15:0] depth_sample,
    output wire [15:0] reference_sample
);
wire [6:0] shift_bits = {sample_sel, 4'b0};
always_ff @(posedge clk) begin
    if (commit)
        depth_sample <= echo_word[15:0] >> shift_bits;
end

always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n)
        record_addr <= 32'd0;
    else if (arm)
        record_addr <= capture_start;
    else if (commit && block_last)
        record_addr <= record_addr + 32'd48;
    else if (commit)
        record_addr <= record_addr + 32'd16;
end

always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n)
        marker_addr <= 32'd0;
    else if (arm)
        marker_addr <= status_start;
    else if (commit && block_last)
        marker_addr <= marker_addr + 32'd4;
end

assign reference_sample = reference_word >> shift_bits;
endmodule
""",
    "label_reader": """module label_reader (
    input wire clk, rst_n, received, consumed,
    input wire [63:0] scan_word, preview_word,
    input wire [2:0] position,
    output wire [7:0] symbol_data, preview_byte,
    output wire queue_full, queue_empty,
    output logic [3:0] enqueue_ptr, dequeue_ptr
);
wire [5:0] offset = {position, 3'b0};
wire [7:0] low_octet = scan_word[7:0];
assign symbol_data = low_octet >> offset;

logic [4:0] fill_count;
assign queue_full = fill_count == 5'd16;
assign queue_empty = fill_count == 5'd0;
wire push = received && !queue_full;
wire pop = consumed && !queue_empty;

always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n)
        fill_count <= 5'd0;
    else if (push && !pop)
        fill_count <= fill_count + 5'd1;
    else if (pop && !push)
        fill_count <= fill_count - 5'd1;
end

always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n)
        enqueue_ptr <= 4'd0;
    else if (push)
        enqueue_ptr <= enqueue_ptr + 4'd1;
end

always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n)
        dequeue_ptr <= 4'd0;
    else if (pop)
        dequeue_ptr <= dequeue_ptr + 4'd1;
end

assign preview_byte = preview_word[7:0];
endmodule
""",
    "weather_station": """module weather_station (
    input wire clk, rst_n, upper, arrived, delivered,
    input wire [63:0] sensor_pair, alarm_pair,
    output logic [31:0] reading, alarm_mask,
    output logic [2:0] fifo_head, fifo_tail,
    output wire fifo_empty, fifo_full
);
wire [5:0] distance = {upper, 5'b0};
always_comb begin
    reading = sensor_pair[31:0] >> distance;
end

wire [2:0] successor = fifo_tail + 3'd1;
assign fifo_empty = fifo_head == fifo_tail;
assign fifo_full = fifo_head == successor;

always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n)
        fifo_head <= 3'd0;
    else if (delivered && !fifo_empty)
        fifo_head <= fifo_head + 3'd1;
end

always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n)
        fifo_tail <= 3'd0;
    else if (arrived && !fifo_full)
        fifo_tail <= successor;
end

always_comb begin
    alarm_mask = alarm_pair[31:0] << 1;
end
endmodule
""",
}


# Prompts are the only arguments sent to debug_start. Every key requires a
# specific file, module, destination and primary assignment, even on branches.
CASES = {
    "A": (
        "打印机每组四个彩色像素，只有第一个正常，后面三个的颜色数据全变成零。哪里选出要喷的像素？",
        "print_raster",
        "dot_rgb",
        "assign dot_rgb = ink_data[23:0] >> bit_offset;",
    ),
    "B": (
        "The sonar loses both bytes of every sample after the first in a packed word. "
        "Where does the recorder latch the selected measurement?",
        "echo_recorder",
        "depth_sample",
        "depth_sample <= echo_word[15:0] >> shift_bits;",
    ),
    "C": (
        "条码扫描结果总是丢字节，每组八个字符只剩第一个，预览却正确。哪行产生送去解码的字符？",
        "label_reader",
        "symbol_data",
        "assign symbol_data = low_octet >> offset;",
    ),
    "D": (
        "Weather data turns to zero when the second sensor is selected. "
        "Which expression picks the measurement from the two packed values?",
        "weather_station",
        "reading",
        "reading = sensor_pair[31:0] >> distance;",
    ),
    "E": (
        "打印机跨条带时首笔读地址仍按块内步长推进，条带起点寄存器已核对正确。"
        "哪次更新应让读取位置直接跳到下一条带？",
        "print_raster",
        "fetch_addr",
        "fetch_addr <= stripe_base + stripe_pitch;",
    ),
    "F": (
        "The sonar recorder advances the write address incorrectly across blocks. "
        "Where should it skip the padding between sample blocks? Status markers are fine.",
        "echo_recorder",
        "record_addr",
        "record_addr <= record_addr + 32'd48;",
    ),
    "G": (
        "条码队列满了就卡住。只出队一个字符后，读指针已动，占用量仍是满的。哪行应该减掉一项？",
        "label_reader",
        "fill_count",
        "fill_count <= fill_count - 5'd1;",
    ),
    "H": (
        "The weather FIFO gets stuck replaying one station report even after delivery. "
        "Where should the read pointer move to the next entry?",
        "weather_station",
        "fifo_head",
        "fifo_head <= fifo_head + 3'd1;",
    ),
}

# Positive snippet probes identify the slice site, which can precede the shift.
# Controls cover shifting first, implicit narrowing, slicing alone and left shift.
PROBES = {
    "A": ("ink_data", "dot_rgb", CASES["A"][3], "assign proof_rgb = proof_window[23:0];"),
    "B": (
        "echo_word",
        "depth_sample",
        CASES["B"][3],
        "assign reference_sample = reference_word >> shift_bits;",
    ),
    "C": (
        "scan_word",
        "low_octet",
        "wire [7:0] low_octet = scan_word[7:0];",
        "assign preview_byte = preview_word[7:0];",
    ),
    "D": ("sensor_pair", "reading", CASES["D"][3], "alarm_mask = alarm_pair[31:0] << 1;"),
}


def locate(module, statement):
    lines = [line.strip() for line in RTL[module].splitlines()]
    if lines.count(statement) != 1:
        raise ValueError(f"Expected one occurrence of {statement} in {module}")
    return 1 + lines.index(statement)


def source(module):
    return f"rtl/{module}.sv"


def freeze():
    cases = {}
    for key, (prompt, module, signal, statement) in CASES.items():
        if signal.lower() in prompt.lower() or module.lower() in prompt.lower():
            raise ValueError("Target in prompt " + key)
        if statement.split("=")[0].rstrip(" <").split()[-1] != signal:
            raise ValueError("Bad destination in " + key)
        cases[key] = {
            "symptom": prompt,
            "module": module,
            "file": source(module),
            "signal": signal,
            "line": locate(module, statement),
        }
        if key in PROBES:
            src, dst, site, control = PROBES[key]
            cases[key]["hint"] = {
                "kind": "slice_before_right_shift",
                "line": locate(module, site),
                "source": src,
                "target": dst,
            }
            cases[key]["control"] = locate(module, control)
    return {
        "harness": sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
        "fixture": {source(m): sha256(rtl.encode("ascii")).hexdigest() for m, rtl in RTL.items()},
        "cases": cases,
    }


def score(case, data):
    ranks = {"module": None, "signal": None, "line": None, "returned": []}
    fields = ("file", "module", "signal", "line")
    for rank, row in enumerate(data["signals"][:8], 1):
        ranks["returned"].append([row.get(field) for field in fields])
        if row.get("file") != case["file"]:
            continue
        for field in fields[1:]:
            if row.get(field) != case[field]:
                break
            ranks[field] = ranks[field] or rank
    return ranks


def probe(client, case):
    def hint(line):
        return client.call("snippet", file=case["file"], line=line, context=5).get("width_hint")

    positive = hint(case["line"])
    control = hint(case["control"])
    return {
        "positive": positive,
        "control": control,
        "found": all((positive or {}).get(k) == v for k, v in case["hint"].items()),
        "false_positive": control is not None,
    }


def run(lens, work, cases):
    sys.path.insert(0, str(lens))
    from mcp_bench import Stdio

    root = work / "design"
    (root / "rtl").mkdir(parents=True)
    for module, rtl in RTL.items():
        (root / source(module)).write_bytes(rtl.encode("ascii"))
    manifest = "".join(source(module) + "\n" for module in RTL)
    (root / "design.f").write_bytes(manifest.encode("ascii"))
    cmd = [
        sys.executable,
        "-I",
        "-B",
        str(lens / "lens.py"),
        "serve",
        "--root",
        str(root),
        "--db",
        str(work / "index.db"),
        "-f",
        "design.f",
        "--detail",
        "rtl",
    ]
    with (work / "stderr.log").open("wb") as log:
        client = Stdio(cmd, log)
        try:
            server = client.initialize()["server"]
            client.build("index_refresh", 120)
            overview = client.call("overview")
            rows = overview["sources"]
            if (
                overview["issues"]
                or sum(row["files"] for row in rows) != len(RTL)
                or any(row["tier"] != "full" for row in rows)
            ):
                raise RuntimeError("Expected full detail for all fixtures")
            ranks = {
                key: score(case, client.call("debug_start", symptom=case["symptom"]))
                for key, case in cases.items()
            }
            probes = {key: probe(client, cases[key]) for key in PROBES}
            return server, ranks, probes
        finally:
            client.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lens", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--freeze", action="store_true")
    args = parser.parse_args()
    report = freeze()
    if args.freeze:
        print(json.dumps(report, indent=2))
        return
    lens = args.lens.resolve()
    if not all((lens / filename).is_file() for filename in ("lens.py", "mcp_bench.py")):
        parser.error("Point --lens to a trusted RTL Lens checkout")
    with TemporaryDirectory(prefix="rtl-payloads-") as work:
        server, ranks, probes = run(lens, Path(work), report["cases"])
    metrics = ("module", "signal", "line")
    hits = {
        metric + str(k): [key for key, row in ranks.items() if (row[metric] or 9) <= k]
        for metric in metrics
        for k in (1, 3, 8)
    }
    totals = {
        metric: {"top" + str(k): len(hits[metric + str(k)]) for k in (1, 3, 8)}
        for metric in metrics
    }
    report.update(
        server=server,
        count=len(ranks),
        hits=hits,
        totals=totals,
        ranks=ranks,
        probes=probes,
        snippet={
            "pairs": len(probes),
            "found": sum(row["found"] for row in probes.values()),
            "false_positives": sum(row["false_positive"] for row in probes.values()),
        },
    )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError) as exc:
        sys.exit(str(exc))
