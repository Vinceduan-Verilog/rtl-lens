"""CLI for rtl-pair. Uses only trusted packaged code and explicit input paths."""
import argparse
import json
import sys
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from pairs import VERSION, Issue, binary, digest, gate, load_pool, make_plan, plan_files, read_json, require
from replay import write_new, evaluate, load_plan, run_ring
from report import output_files


def cli(argv=None, lens_root=None):
    parser = argparse.ArgumentParser(prog="edgeweave pair" if lens_root else None,
                                     description="RTL 暂停请求的证据核验与成对回归")
    parser.add_argument("--version", action="version", version=VERSION)
    sub = parser.add_subparsers(dest="cmd", required=True)

    def command(name, params, helptext):
        child = sub.add_parser(name, help=helptext)
        for param in params.split():
            child.add_argument("--" + param, type=Path, required=True)
        return child

    command("gate", "contract", "预检目标契约，不发射激励")
    f = command("plan", "mechanism contract out", "选择一对只改变请求时刻的输入")
    f.add_argument("--pool", type=Path, help="候选向量 TXT、JSON 数组或按种子分组的 JSON")
    f.add_argument("--pool-seed", type=int)
    f.add_argument("--anchor", type=int, help="指定单池内的现有行号")
    f.add_argument("--payload-seed", type=int)
    f.add_argument("--budget", type=int, default=32)
    f = command("check", "contract plan runs out", "核对四格中的原始 sim.log、run.vcd 和 input.txt")
    f.add_argument("--pool", type=Path, help="用冻结候选池复核输入来源")
    f.add_argument("--profile", choices=("ring",), default="ring")
    f.add_argument("--expected", choices=("fault", "healthy"),
                   help="与运行前声明核对，旧归档无声明时默认为 fault")
    for name, params, msg in [("ring", "plan out", "用 Icarus 仿真包内五槽环形队列"),
                              ("demo", "out", "用包内机制和受控队列完整演示")]:
        f = command(name, params, msg)
        f.add_argument("--pool", type=Path, help="用冻结候选池复核输入来源")
        if name == "demo":
            f.add_argument("--pool-seed", type=int)
        mcp = f.add_mutually_exclusive_group()
        if lens_root is not None:
            mcp.add_argument("--mcp", action="store_const", const=lens_root, dest="lens",
                             help="通过本版本的精简 MCP 复查驱动和全部选定信号的变化")
        mcp.add_argument("--lens", type=Path, help="额外使用指定可信沿迹源码目录的本地 stdio 服务")
        f.add_argument("--healthy", action="store_true", help="两边都使用健康设计")
    return parser.parse_args(argv)


def short(rec):
    summary = {k: v for k, v in rec.items() if k in
               ("kind", "status", "profile", "engine", "outcomes", "totals",
                "expected", "expectation_bound", "pool_check", "provenance")}
    if "mcp" in rec:
        summary["mcp"] = {"server": rec["mcp"][0]["info"]["server"],
                          "changes": sum(run["matched"] for run in rec["mcp"])}
    return summary


def dispatch(a):
    if a.cmd == "gate":
        gate(read_json(a.contract))
        return {"status": "eligible", "assumption": "contract_only"}
    if a.cmd == "plan":
        c = read_json(a.contract)
        gate(c)
        require(a.pool is None or a.payload_seed is None, "不可改写池内载荷种子", "invalid")
        pool = load_pool(a.pool, a.pool_seed)
        plan = make_plan(c, read_json(a.mechanism), pool, a.budget,
                         17 if a.payload_seed is None else a.payload_seed, anchor=a.anchor)
        if a.pool is not None:
            plan.update(pool_sha256=digest(binary(a.pool)), pool_seed=a.pool_seed)
        write_new(a.out, plan_files(plan))
        return {k: plan[k] for k in ("P", "R", "origin", "anchor_id", "evidence", "used", "remaining")}
    if a.cmd == "check":
        c = read_json(a.contract)
        gate(c)
        plan = load_plan(a.plan, c, a.pool)
        rec = evaluate(a.runs, c, plan, a.profile, a.expected)
        rec["pool_check"] = "matched" if a.pool else ("not_checked" if plan["anchor_id"] is not None else "generated")
        write_new(a.out, output_files(rec))
        return short(rec)
    a.out.mkdir(parents=True, exist_ok=False)
    if a.cmd == "demo":
        c = read_json(HERE.parent / "examples/ring/contract.json")
        rule = read_json(HERE.parent / "examples/mechanism.json")
        a.plan = a.out / "plan"
        plan = make_plan(c, rule, load_pool(a.pool, a.pool_seed))
        if a.pool is not None:
            plan.update(pool_seed=a.pool_seed, pool_sha256=digest(binary(a.pool)))
        write_new(a.plan, plan_files(plan))
    rec = run_ring(a.plan, a.out / "runs", a.healthy, getattr(a, "pool", None))
    if a.cmd == "demo":
        rec["plan_bundled"] = True
    if a.lens:
        from lens_bridge import audit_ring
        rec["mcp"] = audit_ring(a.lens, a.out / "runs", rec["runs"])
    for k, b in output_files(rec).items():
        with (a.out / k).open("xb") as f:
            f.write(b)
    return short(rec)


def main(argv=None, lens_root=None):
    args = cli(argv, lens_root)
    try:
        result = dispatch(args)
        if hasattr(args, "out"):
            result["output"] = str(args.out)
        rc = 0
    except (ValueError, LookupError, AttributeError, TypeError, OSError, OverflowError,
            RecursionError, subprocess.SubprocessError) as error:
        status = error.status if isinstance(error, Issue) else (
            "exists" if isinstance(error, FileExistsError) else "invalid")
        result = {"status": status, "reason": str(error)[:350]}
        rc = 2
    print(json.dumps(result, ensure_ascii=False))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
