"""Offline, symptom-only retrieval benchmark with original, generated SystemVerilog.

Run python3 -I -B dev/branches.py --lens /path/to/trusted/checkout
Only the first eight rows of the first debug_start response are scored per case.
The problems describe possible failures, not known bugs in the generated RTL.
"""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory


def expand(header, body, count):
    """Unroll independent channels, keeping each procedural writer in one block."""
    return header + "".join(body.replace("@N", str(i)) for i in range(count)) + "endmodule\n"


PEAK = expand(
    """module audio_peak_meter (
    input wire clk, rst_n, tick,
    input wire [15:0] sample_valid, clear_meter, load_peak,
    input wire [255:0] magnitude,
    input wire [15:0] preset_level,
    input wire [7:0] hold_ticks,
    output wire [255:0] peak_levels
);
""",
    """
wire [15:0] level_ch@N = magnitude[16*@N +: 16];
logic [15:0] peak_ch@N_q;
logic [7:0] hold_ch@N_q;
wire higher_ch@N = sample_valid[@N] && (level_ch@N > peak_ch@N_q);
assign peak_levels[16*@N +: 16] = peak_ch@N_q;

always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n)
        peak_ch@N_q <= 16'd0;
    else if (clear_meter[@N])
        peak_ch@N_q <= 16'd0;
    else if (load_peak[@N])
        peak_ch@N_q <= preset_level;
    else if (higher_ch@N)
        peak_ch@N_q <= level_ch@N;
    else if (tick && hold_ch@N_q == 0 && peak_ch@N_q != 0)
        peak_ch@N_q <= peak_ch@N_q - 16'd1;
end

always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n)
        hold_ch@N_q <= 8'd0;
    else if (clear_meter[@N])
        hold_ch@N_q <= 8'd0;
    else if (load_peak[@N] || higher_ch@N)
        hold_ch@N_q <= hold_ticks;
    else if (tick && hold_ch@N_q != 0)
        hold_ch@N_q <= hold_ch@N_q - 8'd1;
end
""",
    16,
)

CLIP = expand(
    """module audio_clip_monitor (
    input wire clk, rst_n,
    input wire [15:0] sample_valid, ack_clip,
    input wire [255:0] magnitude,
    input wire [15:0] clip_limit,
    output wire [15:0] clip_alarm
);
""",
    """
logic clip_ch@N_q;
assign clip_alarm[@N] = clip_ch@N_q;

always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n)
        clip_ch@N_q <= 1'b0;
    else if (sample_valid[@N] && magnitude[16*@N +: 16] >= clip_limit)
        clip_ch@N_q <= 1'b1;
    else if (ack_clip[@N])
        clip_ch@N_q <= 1'b0;
end
""",
    16,
)

STATS = expand(
    """module rx_frame_stats (
    input wire clk, rst_n,
    input wire [3:0] frame_end, crc_bad, clear_stats, restore_stats,
    input wire [63:0] frame_length,
    input wire [31:0] saved_bytes, saved_errors, saved_frames,
    output wire [127:0] good_bytes, crc_errors, total_frames
);
""",
    """
logic [31:0] rx_bytes_p@N_q;
logic [31:0] crc_errors_p@N_q;
logic [31:0] frame_count_p@N_q;
wire [15:0] length_p@N = frame_length[16*@N +: 16];
assign good_bytes[32*@N +: 32] = rx_bytes_p@N_q;
assign crc_errors[32*@N +: 32] = crc_errors_p@N_q;
assign total_frames[32*@N +: 32] = frame_count_p@N_q;

always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n)
        rx_bytes_p@N_q <= 32'd0;
    else if (clear_stats[@N])
        rx_bytes_p@N_q <= 32'd0;
    else if (restore_stats[@N])
        rx_bytes_p@N_q <= saved_bytes;
    else if (frame_end[@N] && !crc_bad[@N])
        rx_bytes_p@N_q <= rx_bytes_p@N_q + {16'd0, length_p@N};
end

always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n)
        crc_errors_p@N_q <= 32'd0;
    else if (clear_stats[@N])
        crc_errors_p@N_q <= 32'd0;
    else if (restore_stats[@N])
        crc_errors_p@N_q <= saved_errors;
    else if (frame_end[@N] && crc_bad[@N] && !(&crc_errors_p@N_q))
        crc_errors_p@N_q <= crc_errors_p@N_q + 32'd1;
end

always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n)
        frame_count_p@N_q <= 32'd0;
    else if (clear_stats[@N])
        frame_count_p@N_q <= 32'd0;
    else if (restore_stats[@N])
        frame_count_p@N_q <= saved_frames;
    else if (frame_end[@N])
        frame_count_p@N_q <= frame_count_p@N_q + 32'd1;
end
""",
    4,
)

SEQ = expand(
    """module rx_sequence_checker (
    input wire clk, rst_n,
    input wire [3:0] frame_end, crc_bad, load_sequence,
    input wire [63:0] sequence_number,
    input wire [15:0] initial_sequence,
    output wire [3:0] gap_event
);
""",
    """
wire [15:0] seq_p@N = sequence_number[16*@N +: 16];
wire valid_p@N = frame_end[@N] && !crc_bad[@N];
logic [15:0] expected_seq_p@N_q;
logic gap_p@N_q;
assign gap_event[@N] = gap_p@N_q;

always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n)
        expected_seq_p@N_q <= 16'd0;
    else if (load_sequence[@N])
        expected_seq_p@N_q <= initial_sequence;
    else if (valid_p@N)
        expected_seq_p@N_q <= seq_p@N + 16'd1;
end

always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n)
        gap_p@N_q <= 1'b0;
    else if (load_sequence[@N])
        gap_p@N_q <= 1'b0;
    else
        gap_p@N_q <= valid_p@N && (seq_p@N != expected_seq_p@N_q);
end
""",
    4,
)

RTL = {
    "audio_peak_meter": PEAK,
    "audio_clip_monitor": CLIP,
    "rx_frame_stats": STATS,
    "rx_sequence_checker": SEQ,
}

# Each row specifies the unmodified prompt, the exact module (file rtl/<module>.sv),
# the local destination and the one-based write line. The guard and RHS are
# checked against the RTL but never shown to the retrieval system.
CASES = {
    "A": (
        "音频通道 5 来了一个更大的有效采样，峰值表却还显示旧值。哪条语句应该把新幅度记下来？",
        "audio_peak_meter",
        "peak_ch5_q",
        174,
        "higher_ch5",
        "level_ch5",
    ),
    "B": (
        "Channel 5 on the audio peak meter keeps its reading after software clears it. "
        "Which write should zero it without a hardware reset?",
        "audio_peak_meter",
        "peak_ch5_q",
        170,
        "clear_meter[5]",
        "16'd0",
    ),
    "C": (
        "给音频通道 5 预置峰值的那一拍正好有更大的采样进来，结果采样覆盖了预置值。哪行应该写入预置值？",
        "audio_peak_meter",
        "peak_ch5_q",
        172,
        "load_peak[5]",
        "preset_level",
    ),
    "D": (
        "The peak display for audio channel 12 never starts to decay. "
        "During silence, where does each tick decrement the remaining hold time?",
        "audio_peak_meter",
        "hold_ch12_q",
        397,
        "tick && hold_ch12_q != 0",
        "hold_ch12_q - 8'd1",
    ),
    "E": (
        "音频通道 12 的峰值在异步复位刚拉低时还是未知态，时钟还没动。哪条赋值应该立即清掉峰值？",
        "audio_peak_meter",
        "peak_ch12_q",
        378,
        "!rst_n",
        "16'd0",
    ),
    "F": (
        "On audio channel 9 an over-limit sample coincides with an acknowledgement. "
        "The clipping alarm disappears. Where should that sample set the sticky flag?",
        "audio_clip_monitor",
        "clip_ch9_q",
        124,
        "sample_valid[9] && magnitude[16*9 +: 16] >= clip_limit",
        "1'b1",
    ),
    "G": (
        "端口 2 每收完一个 CRC 正确的帧，收包数加一，但有效字节数只加了一。哪里应该累加整帧长度？",
        "rx_frame_stats",
        "rx_bytes_p2_q",
        107,
        "frame_end[2] && !crc_bad[2]",
        "rx_bytes_p2_q + {16'd0, length_p2}",
    ),
    "H": (
        "After restoring the receive statistics on port 2, the good byte counter starts at "
        "zero even though its saved value was nonzero. Which write reloads that counter?",
        "rx_frame_stats",
        "rx_bytes_p2_q",
        105,
        "restore_stats[2]",
        "saved_bytes",
    ),
    "I": (
        "Port 3 received a frame with a bad CRC, but the CRC error counter stayed at 7. "
        "Which update should count that failure at the end of the frame?",
        "rx_frame_stats",
        "crc_errors_p3_q",
        159,
        "frame_end[3] && crc_bad[3] && !(&crc_errors_p3_q)",
        "crc_errors_p3_q + 32'd1",
    ),
    "J": (
        "端口 3 的接收统计清零命令和坏帧结束撞在同一拍，CRC 错误数变成了 1。哪行应该优先把错误数清掉？",
        "rx_frame_stats",
        "crc_errors_p3_q",
        155,
        "clear_stats[3]",
        "32'd0",
    ),
    "K": (
        "Port 1 accepts packet 105 after a gap, then incorrectly flags packet 106 as "
        "another gap. Where is the next expected sequence number advanced from the received one?",
        "rx_sequence_checker",
        "expected_seq_p1_q",
        45,
        "valid_p1",
        "seq_p1 + 16'd1",
    ),
    "L": (
        "端口 0 收到的帧序号跳了两号，CRC 也对，但没有报丢包。哪里把序号比较结果写进告警寄存器？",
        "rx_sequence_checker",
        "gap_p0_q",
        30,
        "else",
        "valid_p0 && (seq_p0 != expected_seq_p0_q)",
    ),
}


def source(module):
    return "rtl/" + module + ".sv"


def check_cases():
    if PEAK.count(" <= ") < 100:
        raise ValueError("Expected at least 100 procedural writes in the peak meter")
    for key, (prompt, module, signal, line, guard, rhs) in CASES.items():
        if signal.lower() in prompt.lower() or module.lower() in prompt.lower():
            raise ValueError("Leaked target in " + key)
        lines = RTL[module].splitlines()
        if not lines[0].startswith("module " + module + " (") or lines.count("endmodule") != 1:
            raise ValueError("Unexpected module in " + source(module))
        if not 2 <= line <= len(lines):
            raise ValueError("Invalid target line for " + key)
        guards = {"else"} if guard == "else" else {"if (" + guard + ")", "else if (" + guard + ")"}
        if (
            lines[line - 2].strip() not in guards
            or lines[line - 1].strip() != f"{signal} <= {rhs};"
        ):
            raise ValueError(f"Wrong write for {key} at {source(module)}:{line}")


def score(key, data):
    _, module, signal, line, _, _ = CASES[key]
    ranks = {"module": None, "signal": None, "line": None, "returned": []}
    for rank, row in enumerate(data["signals"][:8], start=1):
        item = [row.get(field) for field in ("module", "signal", "file", "line")]
        ranks["returned"].append(item)
        if item[0] == module and item[2] == source(module):
            ranks["module"] = ranks["module"] or rank
            if item[1] == signal:
                ranks["signal"] = ranks["signal"] or rank
                if item[3] == line:
                    ranks["line"] = ranks["line"] or rank
    return ranks


def run(lens, work):
    sys.path.insert(0, str(lens))
    from mcp_bench import Stdio

    root = work / "design"
    (root / "rtl").mkdir(parents=True)
    for name, content in RTL.items():
        (root / source(name)).write_bytes(content.encode("ascii"))
    manifest = "".join(source(name) + "\n" for name in RTL)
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
                raise RuntimeError("Expected four files in full detail without indexing issues")
            ranks = {}
            for key, case in CASES.items():
                ranks[key] = score(key, client.call("debug_start", symptom=case[0]))
            return server, ranks
        finally:
            client.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lens", type=Path, default=Path(__file__).resolve().parents[1])
    lens = parser.parse_args().lens.resolve()
    if not all((lens / filename).is_file() for filename in ("lens.py", "mcp_bench.py")):
        parser.error("Point --lens to a trusted RTL Lens checkout")
    check_cases()
    with TemporaryDirectory(prefix="rtl-branches-") as work:
        server, ranks = run(lens, Path(work))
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
    report = {
        "harness": sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
        "fixture": {
            source(name): sha256(rtl.encode("ascii")).hexdigest() for name, rtl in RTL.items()
        },
        "server": server,
        "count": len(ranks),
        "totals": totals,
        "hits": hits,
        "ranks": ranks,
    }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError) as exc:
        sys.exit(str(exc))
