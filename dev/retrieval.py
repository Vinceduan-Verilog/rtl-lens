"""Offline first-response retrieval benchmark with eight fixed questions.

Usage: python3 -I -B dev/retrieval.py /path/to/picorv32.v [--lens /path/to/checkout]
Use the exact LF bytes of the pinned public source. No downloads or model calls.
Each symptom is hypothetical. This measures retrieval, not diagnosis accuracy.
"""

import argparse
import json
import sys
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from mcp_bench import Stdio

COMMIT = "ef203c2b0a3fb793280f5114941416c425c5b461"
URL = f"https://raw.githubusercontent.com/YosysHQ/picorv32/{COMMIT}/picorv32.v"
PINS = {
    "design.f": "e8855e729aab645801df4bc9431a57ea008a9f915ddc0d56f3f68d77e144c8af",
    "rtl/byte_stage.sv": "03c3b87467ccf625c8b162f0ed19b7856108625f1388efd320857f2713041063",
    "rtl/stream_top.sv": "f0d93867a471056fc2f5b7274f5904cc56a4f1c9019242564a3dcc4ffdf68575",
    "tb/stream_pkg.sv": "fe12549d56445c250e81f07edc294bda6a5573f3d6b940fbf08fae5685135432",
    "picorv32.v": "0836050971b3c6cdd28ac3b1e5719a67fb645161912bef1e472e63995ceb0622",
}

# Fixed before running either version. CFG is a UVM log ID. Other questions
# use only symptoms and generic bus/verification terminology.
QUESTIONS = {
    "E1": "下游连续多个周期反压，流水线已经装满，上游却还能交付新字节。应查哪里决定是否继续接收？",
    "E2": "复位刚释放，输入端尚未发送任何字节，接收端却看到了有效数据。哪个状态决定这一拍是否有效？",
    "E3": "UVM_FATAL [CFG] 启动时监视器缺少配置，仿真未进入运行阶段。请定位报错处。",
    "E4": "The UVM monitor reports accepted packets, but the scoreboard receives none. Where is their analysis connection made?",
    "P1": "处理器执行有符号除法时，负数相除的商偶尔符号不对，其他算术操作正常。请定位结果符号选择逻辑。",
    "P2": "AXI reads return the previous word even after the response is accepted. Where are read data and completion passed back to the CPU?",
    "P3": "AXI 写请求的地址先被接受，写数据被反压。等数据期间又出现重复的地址握手。请找地址请求和确认逻辑。",
    "P4": "On Wishbone, the bus slave acknowledges the transfer but the processor keeps waiting. Find the logic completing that bus cycle.",
}

# Primary score: correct scope AND specific signal (RTL) or exact statement
# (UVM) among the first three entries of the corresponding list. Scope-only
# and top-1 / top-8 scores are separate. Each accepted signal denotes a
# direct endpoint or state variable, not merely the same bus or protocol.
RTL = {
    "E1": ("byte_stage", ["in_ready", "full_q"]),  # byte_stage.sv:15,20-24
    "E2": ("byte_stage", ["out_valid", "full_q"]),  # byte_stage.sv:16,20-24
    "P1": ("picorv32_pcpi_div", ["outsign", "quotient", "pcpi_rd"]),  # 2476,2493
    "P2": ("picorv32_axi_adapter", ["mem_ready", "mem_rdata", "mem_axi_rready"]),  # 2785-88
    "P3": ("picorv32_axi_adapter", ["mem_axi_awvalid", "ack_awvalid"]),  # 2773,2795
    "P4": ("picorv32_wb", ["mem_ready", "wbm_stb_o", "wbm_cyc_o", "wbm_ack_i"]),  # 3028-35
}
UVM = {
    # file, method start, method end, required statement
    "E3": ("tb/stream_pkg.sv", 15, 19, 18),
    "E4": ("tb/stream_pkg.sv", 58, 61, 60),
}


def score(code, data):
    if code in UVM:
        path, low, high, target = UVM[code]
        rows = data["evidence"][:8]
        scope = [r.get("file") == path and low <= r.get("line", 0) <= high for r in rows]
        exact = [hit and r["line"] == target for r, hit in zip(rows, scope)]
        labels = [f"{r.get('file')}:{r.get('line')}" for r in rows]
    else:
        module, names = RTL[code]
        rows = data["signals"][:8]
        scope = [r.get("module") == module for r in rows]
        exact = [hit and r["signal"] in names for r, hit in zip(rows, scope)]
        labels = [f"{r.get('module')}.{r.get('signal')}" for r in rows]
    return {
        "scope": scope.index(True) + 1 if any(scope) else None,
        "exact": exact.index(True) + 1 if any(exact) else None,
        "ranked": labels,
        "categories": data.get("categories"),
    }


def fixtures(pico, tmp):
    # Only the five checked inputs enter the projects, regardless of which
    # checkout supplies the server or what else lives next to picorv32.v.
    for name, digest in PINS.items():
        is_pico = name == "picorv32.v"
        source = pico if is_pico else ROOT / "example" / name
        if not source.is_file() or source.stat().st_size >= 1024 * 1024:
            raise ValueError(f"Expected a small regular file for {name}")
        data = source.read_bytes()
        if sha256(data).hexdigest() != digest:
            raise ValueError(f"SHA-256 mismatch for {name}. Expected {digest} (LF line endings)")
        dest = tmp / ("P" if is_pico else "E") / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)


def run(server, tmp, cohort, flags, count):
    cmd = [
        sys.executable,
        "-I",
        "-B",
        str(server),
        "serve",
        "--root",
        str(tmp / cohort),
        "--db",
        str(tmp / (cohort + ".db")),
        *flags,
    ]
    with (tmp / "stderr.log").open("wb") as log:
        client = Stdio(cmd, log)
        try:
            info = client.initialize()
            client.build("index_refresh", 120)
            sources = client.call("overview")["sources"]
            if (
                any(x["tier"] != "full" for x in sources)
                or sum(x["files"] for x in sources) != count
            ):
                raise RuntimeError("Expected full detail for all selected sources")
            results = {
                code: score(code, client.call("debug_start", symptom=question))
                for code, question in QUESTIONS.items()
                if code.startswith(cohort)
            }
            return info["server"], results
        finally:
            client.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog=URL)
    parser.add_argument("file", type=Path, help="Pinned picorv32.v")
    parser.add_argument(
        "--lens", type=Path, default=ROOT, help="Trusted checkout containing lens.py"
    )
    args = parser.parse_args()
    server = args.lens.resolve() / "lens.py"
    if not server.is_file():
        parser.error("Expected an RTL Lens checkout")
    if set(QUESTIONS) != (set(RTL) | set(UVM)) or set(RTL) & set(UVM):
        raise ValueError("Every question must have one rubric")
    with TemporaryDirectory(prefix="rtl-lens-retrieval-") as work:
        tmp = Path(work)
        fixtures(args.file, tmp)
        first, scores = run(
            server, tmp, "E", ["-f", "design.f", "--detail", "rtl", "--detail", "tb"], 3
        )
        second, public = run(
            server, tmp, "P", ["--source", "picorv32.v", "--detail", "picorv32.v"], 1
        )
        scores.update(public)
    if first != second or set(scores) != set(QUESTIONS):
        raise RuntimeError("Expected one server version and a score for every question")
    totals = {
        key: {"top" + str(k): sum((r[key] or 99) <= k for r in scores.values()) for k in (1, 3, 8)}
        for key in ("scope", "exact")
    }
    report = {
        "harness": sha256(Path(__file__).read_bytes()).hexdigest(),
        "server": first,
        "count": len(scores),
        "totals": totals,
        "ranks": scores,
    }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError) as exc:
        sys.exit(str(exc))
