"""Offline transfer benchmark for symptom-only RTL retrieval.

Run python3 -I -B dev/transfer.py [--lens PATH]. The trusted checkout at
PATH provides lens.py and the standard-library MCP stdio client. The four
original RTL fixtures share a single full-detail index. Each hypothetical
symptom gets one debug_start request and no follow-up. The exact statement
score requires a matching local signal and assignment line in the correct
file and module. Scores measure initial retrieval only.
"""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory


# A generated monitor for 64 independent, 64-bit receive interfaces. Each
# interface reports a mutually exclusive frame disposition, and a byte count
# for every accepted beat. A separate port reads frozen pairs of statistics.
HEADER = """module rx_monitor (
    input logic clk, rst_n,
    input logic [63:0] rx_valid, rx_ready, rx_last,
    input logic [63:0] crc_bad, runt, discard, pause_frame,
    input logic [255:0] valid_bytes,
    input logic [31:0] timestamp,
    input logic [63:0] clear_stats, clear_irq, irq_enable,
    input logic fetch, consume, upper,
    input logic [5:0] lane_id,
    input logic [1:0] page,
    output logic [63:0] pending,
    output logic [31:0] read_data, congested_cycles,
    output logic irq, available
);
    logic [63:0] stalled, accepted, finished, faults;
    logic [63:0] irq_pending_q, irq_unmasked;
    logic [31:0] blocked_cycle_count;
    logic [63:0] stats_pair, snapshot_q;
    logic response_valid_q;

    assign stalled = rx_valid & ~rx_ready;
    assign accepted = rx_valid & rx_ready;
    assign finished = accepted & rx_last;
    assign faults = finished & (crc_bad | runt | discard);
"""

COUNTERS = {
    "good": "finished[{i}] && !faults[{i}] && !pause_frame[{i}]",
    "crc_error": "finished[{i}] && crc_bad[{i}]",
    "short_frame": "finished[{i}] && runt[{i}]",
    "drop": "finished[{i}] && discard[{i}]",
    "pause": "finished[{i}] && pause_frame[{i}]",
    "stall": "stalled[{i}]",
    "byte": "accepted[{i}]",
}


def lane(i):
    rows = []
    for field, condition in COUNTERS.items():
        name = f"lane{i}_{field}_count"
        step = f"{{28'd0, valid_bytes[{4 * i} +: 4]}}" if field == "byte" else "32'd1"
        rows.extend(
            [
                f"    logic [31:0] {name};",
                "    always_ff @(posedge clk) begin",
                f"        if (!rst_n || clear_stats[{i}])",
                f"            {name} <= 32'd0;",
                f"        else if ({condition.format(i=i)})",
                f"            {name} <= {name} + {step};",
                "    end",
            ]
        )
    rows.append(f"""    logic [31:0] lane{i}_last_timestamp;
    always_ff @(posedge clk) begin
        if (!rst_n || clear_stats[{i}])
            lane{i}_last_timestamp <= 32'd0;
        else if (finished[{i}])
            lane{i}_last_timestamp <= timestamp;
    end

    logic [63:0] lane{i}_pair;
    always_comb begin
        case (page)
            2'd0:
                lane{i}_pair = {{lane{i}_good_count, lane{i}_drop_count}};
            2'd1:
                lane{i}_pair = {{lane{i}_crc_error_count, lane{i}_short_frame_count}};
            2'd2:
                lane{i}_pair = {{lane{i}_byte_count, lane{i}_stall_count}};
            default:
                lane{i}_pair = {{lane{i}_last_timestamp, lane{i}_pause_count}};
        endcase
    end
""")
    return "\n".join(rows)


SUMMARY = """
    always_ff @(posedge clk) begin
        if (!rst_n)
            blocked_cycle_count <= 32'd0;
        else if (|stalled)
            blocked_cycle_count <= blocked_cycle_count + 32'd1;
    end
    assign congested_cycles = blocked_cycle_count;

    always_ff @(posedge clk) begin
        if (!rst_n)
            irq_pending_q <= 64'd0;
        else
            irq_pending_q <= (irq_pending_q & ~clear_irq) | faults;
    end
    assign pending = irq_pending_q;
    assign irq_unmasked = irq_pending_q & irq_enable;
    assign irq = |irq_unmasked;
"""

FOOTER = """
    // A request is accepted when the single response slot is free or retiring.
    always_ff @(posedge clk) begin
        if (!rst_n)
            response_valid_q <= 1'b0;
        else if (!response_valid_q || consume)
            response_valid_q <= fetch;
    end

    always_ff @(posedge clk) begin
        if (!rst_n)
            snapshot_q <= 64'd0;
        else if (fetch && (!response_valid_q || consume))
            snapshot_q <= stats_pair;
    end

    assign available = response_valid_q;
    assign read_data = upper ? snapshot_q[63:32] : snapshot_q[31:0];
endmodule
"""


def monitor():
    rows = [HEADER]
    for i in range(64):
        rows.append(lane(i))
        if i == 31:
            rows.append(SUMMARY)
    rows += ["    always_comb begin", "        case (lane_id)"]
    for i in range(64):
        label = f"6'd{i}" if i < 63 else "default"
        rows += [f"            {label}:", f"                stats_pair = lane{i}_pair;"]
    rows += ["        endcase", "    end", FOOTER]
    return "\n".join(rows)


# A combinational streaming adapter with a running XOR checksum. The last
# beat carries the number of valid bytes minus one, packed from the LSB.
TAIL = """module frame_tail (
    input logic clk, rst_n,
    input logic [63:0] data_i,
    input logic valid_i, last_i, ready_i,
    input logic [2:0] last_size,
    output logic [63:0] data_o, checksum_o,
    output logic [7:0] keep_o,
    output logic valid_o, last_o, ready_o
);
    logic [7:0] tail_mask;
    logic [63:0] xor_acc_q, masked_data;
    logic transfer;

    assign tail_mask = 8'hff >> (3'd7 - last_size);
    assign keep_o = last_i ? tail_mask : 8'hff;
    assign masked_data = data_i & {{8{keep_o[7]}}, {8{keep_o[6]}},
                                   {8{keep_o[5]}}, {8{keep_o[4]}},
                                   {8{keep_o[3]}}, {8{keep_o[2]}},
                                   {8{keep_o[1]}}, {8{keep_o[0]}}};
    assign data_o = masked_data;
    assign valid_o = valid_i;
    assign last_o = last_i;
    assign ready_o = ready_i;
    assign transfer = valid_i && ready_i;

    always_ff @(posedge clk) begin
        if (!rst_n)
            xor_acc_q <= 64'd0;
        else if (transfer && last_i)
            xor_acc_q <= 64'd0;
        else if (transfer)
            xor_acc_q <= xor_acc_q ^ masked_data;
    end

    assign checksum_o = xor_acc_q ^ masked_data;
endmodule
"""


# Free-running PWM. Duty changes take effect at the next period boundary.
PWM = """module lamp_pwm (
    input logic clk, rst_n,
    input logic write_duty, invert,
    input logic [8:0] setting,
    output logic lamp
);
    logic [7:0] phase_q;
    logic [8:0] duty_shadow_q, active_duty_q;
    logic lit;

    always_ff @(posedge clk) begin
        if (!rst_n)
            phase_q <= 8'd0;
        else
            phase_q <= phase_q + 8'd1;
    end

    always_ff @(posedge clk) begin
        if (!rst_n)
            duty_shadow_q <= 9'd0;
        else if (write_duty)
            duty_shadow_q <= setting;
    end

    always_ff @(posedge clk) begin
        if (!rst_n)
            active_duty_q <= 9'd0;
        else if (&phase_q)
            active_duty_q <= write_duty ? setting : duty_shadow_q;
    end

    assign lit = {1'b0, phase_q} < active_duty_q;
    assign lamp = invert ? ~lit : lit;
endmodule
"""


# SPI mode 0, receive only. Parameters are sampled on start. The last falling
# edge is followed by one full system cycle with chip select still asserted.
SPI = """module spi_reader (
    input logic clk, rst_n,
    input logic start, wide, miso,
    output logic sclk, cs_n, done,
    output logic [15:0] result
);
    typedef enum logic [1:0] {IDLE, SAMPLE, FALL, HOLD} state_t;
    state_t state_q, next_state;
    logic [15:0] shift_q;
    logic [4:0] bits_left_q;

    always_comb begin
        next_state = state_q;
        case (state_q)
            IDLE:
                next_state = start ? SAMPLE : IDLE;
            SAMPLE:
                next_state = FALL;
            FALL:
                next_state = (bits_left_q == 5'd0) ? HOLD : SAMPLE;
            default:
                next_state = IDLE;
        endcase
    end

    always_ff @(posedge clk) begin
        if (!rst_n)
            state_q <= IDLE;
        else
            state_q <= next_state;
    end

    always_ff @(posedge clk) begin
        if (!rst_n)
            bits_left_q <= 5'd0;
        else if (state_q == IDLE && start)
            bits_left_q <= wide ? 5'd16 : 5'd8;
        else if (state_q == SAMPLE)
            bits_left_q <= bits_left_q - 5'd1;
    end

    always_ff @(posedge clk) begin
        if (!rst_n || (state_q == IDLE && start))
            shift_q <= 16'd0;
        else if (state_q == SAMPLE)
            shift_q <= {shift_q[14:0], miso};
    end

    assign result = shift_q;
    assign sclk = state_q == FALL;
    assign cs_n = state_q == IDLE;
    assign done = state_q == HOLD;
endmodule
"""


# Each accepted string is a complete assignment, unique in its source file.
# Duplicate names in other scopes, declarations, and nearby guards do not count.
CASES = {
    "T01": (
        "rx_monitor",
        "两个接收通道同一拍都被反压，全局拥塞周期数却加了两次。"
        "按定义只要有一路阻塞，这拍就计一次。哪里累加这个周期数？",
        ["blocked_cycle_count <= blocked_cycle_count + 32'd1;"],
    ),
    "T02": (
        "rx_monitor",
        "A disabled receive lane still raises an interrupt after a bad packet. "
        "The pending bitmap looks right. Where is the per-lane interrupt enable mask applied?",
        ["irq_unmasked = irq_pending_q & irq_enable;"],
    ),
    "T03": (
        "rx_monitor",
        "软件清除接收错误中断的同一拍，该通道又来了一个坏包。"
        "新事件丢失了，在哪更新每路的中断挂起位？",
        ["irq_pending_q <= (irq_pending_q & ~clear_irq) | faults;"],
    ),
    "T04": (
        "rx_monitor",
        "A statistics read is waiting for the consumer. Changing the requested lane "
        "corrupts both words of the old response. Where is the 64-bit snapshot buffered?",
        ["snapshot_q <= stats_pair;"],
    ),
    "T05": (
        "rx_monitor",
        "接收统计的快照内容正确，但软件读高 32 位时仍拿到低 32 位。"
        "查一下读回数据在哪选择高低半字。",
        ["read_data = upper ? snapshot_q[63:32] : snapshot_q[31:0];"],
    ),
    "T06": (
        "rx_monitor",
        "A packet fails CRC on receive lane 23. Short frames and drops are accounted "
        "for correctly but the CRC error counter never increments. Find that increment.",
        ["lane23_crc_error_count <= lane23_crc_error_count + 32'd1;"],
    ),
    "T07": (
        "rx_monitor",
        "接收通道 51 连续收到两个包，统计页仍显示第一个包的结束时间。"
        "哪条语句在帧尾保存该通道最近一次的时间戳？",
        ["lane51_last_timestamp <= timestamp;"],
    ),
    "T08": (
        "rx_monitor",
        "Only on lane 39, page 2 reports stalled cycles where the byte total should be "
        "and vice versa. Where are the two counters packed into that page?",
        ["lane39_pair = {lane39_byte_count, lane39_stall_count};"],
    ),
    "T09": (
        "frame_tail",
        "数据流的最后一拍只剩三个字节，下游却收到四个有效字节。"
        "在哪根据尾拍长度计算字节掩码，或选出最终有效字节位图？",
        ["tail_mask = 8'hff >> (3'd7 - last_size);", "keep_o = last_i ? tail_mask : 8'hff;"],
    ),
    "T10": (
        "frame_tail",
        "A stalled beat in the middle of a frame seems to enter the XOR checksum "
        "twice. Which register accumulates data on each accepted nonfinal beat?",
        ["xor_acc_q <= xor_acc_q ^ masked_data;"],
    ),
    "T11": (
        "lamp_pwm",
        "PWM 调光时，写入的新占空比已经暂存，下一周期亮度却没变。"
        "在哪个周期边界把暂存值更新到生效寄存器？",
        ["active_duty_q <= write_duty ? setting : duty_shadow_q;"],
    ),
    "T12": (
        "lamp_pwm",
        "The PWM pulse width is correct, but an active-low LED is on during the wrong "
        "part of each period. Where is output polarity selected?",
        ["lamp = invert ? ~lit : lit;"],
    ),
    "T13": (
        "spi_reader",
        "SPI 接收最后一位后还多发了一个时钟。"
        "在哪个状态转移分支决定下降沿之后是继续采样还是结束传输？",
        ["next_state = (bits_left_q == 5'd0) ? HOLD : SAMPLE;"],
    ),
    "T14": (
        "spi_reader",
        "An SPI read requested in 16-bit mode stops after just eight samples. "
        "Where is the remaining bit count loaded at the start of the transaction?",
        ["bits_left_q <= wide ? 5'd16 : 5'd8;"],
    ),
}


def digest(data):
    return sha256(data).hexdigest()


def fixtures(root):
    sources = {"rx_monitor": monitor(), "frame_tail": TAIL, "lamp_pwm": PWM, "spi_reader": SPI}
    files = {}
    rtl = root / "rtl"
    rtl.mkdir(parents=True)
    for name, text in sources.items():
        path = f"rtl/{name}.sv"
        data = text.encode("ascii")
        (root / path).write_bytes(data)
        files[path] = {
            "sha256": digest(data),
            "lines": len(text.splitlines()),
            "assignments": len(re.findall(r"^ +(?:assign )?\w+ (?:<=|=) ", text, re.M)),
        }
    (root / "design.f").write_bytes("".join(path + "\n" for path in files).encode("ascii"))
    targets = {}
    if len(CASES) != 14 or len({case[1] for case in CASES.values()}) != len(CASES):
        raise ValueError("Expected fourteen independent questions")
    for qid, (module, prompt, statements) in CASES.items():
        lines = [line.strip() for line in sources[module].splitlines()]
        accepted = {}
        for statement in statements:
            name = statement.split()[0]
            if name.lower() in prompt.lower() or module.lower() in prompt.lower():
                raise ValueError(f"Target leaked in {qid}")
            matches = [
                n for n, line in enumerate(lines, 1) if line in (statement, "assign " + statement)
            ]
            if len(matches) != 1:
                raise ValueError(f"Expected a unique assignment in {qid}: {statement}")
            accepted.setdefault(name, []).extend(matches)
        if not accepted:
            raise ValueError(f"Missing rubric in {qid}")
        targets[qid] = (f"rtl/{module}.sv", module, accepted)
    payload = json.dumps([files, CASES, targets], sort_keys=True, separators=(",", ":"))
    return files, targets, digest(payload.encode("ascii"))


def score(target, data):
    path, module, accepted = target
    row = dict(module=None, signal=None, line=None, returned=[])
    for rank, item in enumerate(data["signals"][:8], 1):
        scope, name, source, line = [item.get(k) for k in ("module", "signal", "file", "line")]
        row["returned"].append([scope, name, source, line])
        if scope == module and source == path:
            row["module"] = row["module"] or rank
            if name in accepted:
                row["signal"] = row["signal"] or rank
                if line in accepted[name]:
                    row["line"] = row["line"] or rank
    return row


def run(lens, tmp, root, targets, count):
    sys.path.insert(0, str(lens))
    from mcp_bench import Stdio

    cmd = [
        sys.executable,
        "-I",
        "-B",
        str(lens / "lens.py"),
        "serve",
        "--root",
        str(root),
        "--db",
        str(tmp / "index.db"),
        "-f",
        "design.f",
        "--detail",
        "rtl",
    ]
    with (tmp / "stderr.log").open("wb") as log:
        client = Stdio(cmd, log)
        try:
            server = client.initialize()["server"]
            client.build("index_refresh", 120)
            overview = client.call("overview")
            sources = overview["sources"]
            if (
                overview["issues"]
                or sum(x["files"] for x in sources) != count
                or any(x["tier"] != "full" for x in sources)
            ):
                raise RuntimeError("Expected full detail for all files and zero issues")
            ranks = {}
            for qid, (_, prompt, _) in CASES.items():
                ranks[qid] = score(targets[qid], client.call("debug_start", symptom=prompt))
            return server, ranks
        finally:
            client.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--lens",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help="Trusted RTL Lens checkout",
    )
    lens = parser.parse_args().lens.resolve()
    if not all((lens / path).is_file() for path in ("lens.py", "mcp_bench.py")):
        parser.error("Expected a checkout containing lens.py and mcp_bench.py")
    with TemporaryDirectory(prefix="rtl-lens-transfer-") as work:
        tmp = Path(work)
        root = tmp / "project"
        files, targets, dataset = fixtures(root)
        if dataset != "e237a0ecb06744b008659647364553c1295d514c2798e2c5f42fdc7ba0a3cf8e":
            raise ValueError("The fixture, prompt, or scoring rubric changed")
        server, ranks = run(lens, tmp, root, targets, len(files))
    metrics = ("module", "signal", "line")
    hits = {
        metric + str(k): [qid for qid, row in ranks.items() if (row[metric] or 99) <= k]
        for metric in metrics
        for k in (1, 3, 8)
    }
    report = {
        "harness": digest(Path(__file__).read_bytes()),
        "dataset": dataset,
        "files": files,
        "server": server,
        "count": len(ranks),
        "totals": {
            metric: {f"top{k}": len(hits[metric + str(k)]) for k in (1, 3, 8)} for metric in metrics
        },
        "hits": hits,
        "ranks": ranks,
    }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError) as exc:
        sys.exit(str(exc))
