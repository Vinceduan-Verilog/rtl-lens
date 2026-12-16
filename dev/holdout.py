"""Eight original holdout questions, now a fixed offline regression.

Usage: python3 -I -B dev/holdout.py /path/to/picorv32.v [--lens /path/to/checkout]
Supply the pinned LF file used by retrieval.py. Both fixtures are public.
One symptom-only debug_start request per hypothetical case, without a model.
The scores measure first-response retrieval and do not establish a root cause.
"""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent))
from retrieval import ROOT, URL, Stdio, fixtures


PROMPTS = {
    "A": "开启内部定时中断后，倒计时到期但软件看不到待处理请求。请查计时器在哪递减，以及到期时怎样挂起中断。",
    "B": "The retired instruction count sometimes increases twice for one instruction. Which performance counter update should I inspect?",
    "C": "CPU 执行单字节存储指令却覆盖了相邻字节。请找根据地址最低两位产生写掩码的逻辑。",
    "D": "The optional dual-read register file returns the correct first operand but a wrong second operand for the same address. Where is the second read value selected?",
    "E": "使用多周期迭代乘法器时，取乘积的高半部分却得到低半部分。是哪处决定最终写回哪一半？",
    "F": "A 32-bit instruction starts in the upper halfword after a compressed instruction. Decode sees stale bits from the previous fetch. Where are the two halves buffered or joined?",
    "G": "连续两拍都有输入，接收数量正确，第二个数据却复制了第一个字节。哪里控制流水级保存新载荷？",
    "H": "Each of two pipeline stages works alone. Data becomes wrong only when they are connected. Where is the payload passed between the two instances?",
}

# Match the exact file and module first, then the local signal, then the
# corresponding statement's first line. Only the first eight signals count.
TARGETS = {
    "A": ("picorv32.v", "picorv32", {"timer": [1443], "next_irq_pending": [1919]}),
    "B": ("picorv32.v", "picorv32", {"count_instr": [1564]}),
    "C": ("picorv32.v", "picorv32", {"mem_la_wstrb": [419]}),
    "D": ("picorv32.v", "picorv32_regs", {"rdata2": [2189]}),
    "E": ("picorv32.v", "picorv32_pcpi_mul", {"instr_any_mulh": [2214], "pcpi_rd": [2313]}),
    "F": ("picorv32.v", "picorv32", {"mem_rdata_latched": [386], "mem_16bit_buffer": [605, 611]}),
    "G": ("rtl/byte_stage.sv", "byte_stage", {"data_q": [30]}),
    "H": ("rtl/stream_top.sv", "stream_top", {"mid_data": [18, 23]}),
}

JOBS = (
    ("P", ["--source", "picorv32.v", "--detail", "picorv32.v"], "ABCDEF", 1),
    ("E", ["-f", "design.f", "--detail", "tb", "--detail", "rtl"], "GH", 3),
)


def check_rubric(tmp):
    ids = "".join(job[2] for job in JOBS)
    if len(ids) != len(PROMPTS) or set(ids) != set(PROMPTS) or set(ids) != set(TARGETS):
        raise ValueError("Every question must have one rubric and one run")
    for cohort, _, questions, _ in JOBS:
        for qid in questions:
            file, _, endpoints = TARGETS[qid]
            lines = (tmp / cohort / file).read_text(encoding="utf-8").splitlines()
            for name, locations in endpoints.items():
                if name.lower() in PROMPTS[qid].lower():
                    raise ValueError(f"Prompt reveals a target signal in {qid}")
                for line in locations:
                    if not 1 <= line <= len(lines) or not re.search(
                        r"\b" + re.escape(name) + r"\b", lines[line - 1]
                    ):
                        raise ValueError(f"Expected {name} at {file}:{line} for {qid}")


def score(qid, data):
    path, module, matches = TARGETS[qid]
    out = dict(module=None, signal=None, line=None, returned=[])
    for rank, r in enumerate(data["signals"][:8], 1):
        out["returned"].append([r.get("module"), r.get("signal"), r.get("file"), r.get("line")])
        if r.get("module") != module or r.get("file") != path:
            continue
        out["module"] = out["module"] or rank
        if r.get("signal") in matches:
            out["signal"] = out["signal"] or rank
            if r.get("line") in matches[r["signal"]]:
                out["line"] = out["line"] or rank
    return out


def run(server, tmp, cohort, flags, questions, count):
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
            version = client.initialize()["server"]
            client.build("index_refresh", 120)
            overview = client.call("overview")
            sources = overview["sources"]
            if (
                overview["issues"]
                or sum(row["files"] for row in sources) != count
                or any(row["tier"] != "full" for row in sources)
            ):
                raise RuntimeError("Expected full detail and zero indexing issues")
            return version, {
                qid: score(qid, client.call("debug_start", symptom=PROMPTS[qid]))
                for qid in questions
            }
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
    ranks = {}
    version = None
    with TemporaryDirectory(prefix="rtl-lens-holdout-") as work:
        tmp = Path(work)
        fixtures(args.file, tmp)
        check_rubric(tmp)
        for job in JOBS:
            current, scores = run(server, tmp, *job)
            if version is not None and version != current:
                raise RuntimeError("Server version changed between projects")
            version = current
            ranks.update(scores)
    metrics = ("module", "signal", "line")
    hits = {
        metric + str(k): [qid for qid, row in ranks.items() if (row[metric] or 99) <= k]
        for metric in metrics
        for k in (1, 3, 8)
    }
    totals = {
        metric: {f"top{k}": len(hits[metric + str(k)]) for k in (1, 3, 8)} for metric in metrics
    }
    report = {
        "harness": sha256(Path(__file__).read_bytes()).hexdigest(),
        "server": version,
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
