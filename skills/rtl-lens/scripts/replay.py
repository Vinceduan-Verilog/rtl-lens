"""Validate complete evidence sets. Simulation is opt-in and restricted to the bundled design."""
from pathlib import Path
import shutil
import subprocess
import time

from pairs import (ARMS, RULE, LABELS, Issue, binary, check_pair, check_rule,
                   contract_hash, digest, encoded, load_pool, make_plan, plan_files,
                   read_json, require)
from records import assess, inspect_run


def write_new(root, files):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=False)
    for name, data in files.items():
        with (root / name).open("xb") as stream:
            stream.write(data)


def validate_plan(plan, contract):
    check_rule(plan["rule"])
    require(plan["schema"] == "rtl-pair/plan-1" and plan["evidence"] == "plan_only"
            and plan["columns"] == list(LABELS) and plan["contract_hash"] in (contract_hash(contract), digest(encoded(contract))),
            "计划与协议或版本不符")
    require(type(plan["budget"]) is int and 2 <= plan["budget"] <= 32 and
            plan["used"] == 2 and plan["remaining"] == plan["budget"] - 2, "预算不符")
    rows = check_pair([plan["P"], plan["R"]], contract)
    require(all(len(x) == 9 for x in (plan["P"], plan["R"])), "执行计划必须为九列")
    origin = plan["origin"]
    require(isinstance(origin, dict) and set(origin) == {"P", "R"}, "缺少 P/R 来源")
    if plan["anchor_id"] is None:
        require(origin == {"P": "generated", "R": "generated"} and "pool_sha256" not in plan
                and "pool_seed" not in plan, "生成模式来源冲突")
        expected = make_plan(contract, RULE, seed=plan["P"][6], budget=plan["budget"])
        require(all(plan[key] == expected[key] for key in "PR"), "生成参数与计划不一致")
    else:
        need = "P" if origin["P"] == "pool" else "R"
        require(set(origin.values()) <= {"pool", "paired"} and "pool" in origin.values()
                and type(plan["anchor_id"]) is int and plan["anchor_id"] == plan[need][0],
                "候选来源与锚点冲突")
        requested = plan.get("requested_id")
        require(requested is None or type(requested) is int and
                any(requested == plan[k][0] and origin[k] == "pool" for k in "PR"),
                "指定锚点与输出行不符")
        signature = plan["pool_sha256"]
        require(isinstance(signature, str) and len(signature) == 64 and
                all(k in "0123456789abcdef" for k in signature) and
                (plan["pool_seed"] is None or type(plan["pool_seed"]) is int), "缺候选摘要或种子错误")
    return rows


def load_plan(folder, contract, pool=None):
    plan = read_json(folder / "plan.json")
    validate_plan(plan, contract)
    if pool is not None:
        require(digest(binary(pool)) == plan.get("pool_sha256"), "提供的候选池摘要不匹配")
        raw = load_pool(pool, plan["pool_seed"])
        require(raw is not None, "缺少候选池")
        again = make_plan(contract, RULE, raw, plan["budget"], anchor=plan.get("requested_id"))
        require(all(plan[k] == again[k] for k in ("P", "R", "origin", "anchor_id")), "实际池和计划来源不符")
    for name, content in plan_files(plan).items():
        if name.endswith(".txt"):
            require(binary(folder / name).replace(b"\r\n", b"\n") == content,
                    f"冻结计划与输入文件 {name} 不一致")
    return plan


def expectation(plan, profile, expected):
    return dict(schema="rtl-pair/expectation-1", profile=profile, expected=expected,
                plan_sha256=digest(encoded(plan)))


def evaluate(folder, contract, plan, profile, expected="fault"):
    rows = validate_plan(plan, contract)
    declaration = folder / "expectation.json"
    declared = declaration.exists() or declaration.is_symlink()
    if declared:
        saved = read_json(declaration)
        if expected is None:
            expected = saved["expected"]
        require(saved == expectation(plan, profile, expected),
                "运行清单与计划、接口或指定预期冲突", "conflict")
    elif expected is None:
        expected = "fault"
    require(expected in ("fault", "healthy"), "未知预期")
    if profile == "ring":
        ring = read_json(Path(__file__).resolve().parents[1] / "examples/ring/contract.json")
        require(contract == ring, "示例接口与声明契约不符")
    else:
        raise Issue("尚未映射的观察接口", "incompatible")
    groups = {}
    for arm in ARMS:
        loc = folder / arm
        require(loc.resolve().parent == folder.resolve(), "运行目录越界")
        rec = inspect_run(loc, rows[int(arm.endswith("-R"))], profile, contract["behavior"]["capacity"],
                          fault=(expected == "fault" and arm.startswith("before-")))
        rec.update(run=arm, arm=arm)
        groups[arm] = rec
    outcomes = assess(groups, expected)
    for arm, g in groups.items():
        pause = g["pause"]
        require((pause["pointer"] != pause["pointer_at_edge"]) ==
                (expected == "fault" and arm == "before-P"), "环形队列逻辑头地址不符")
        require((pause["peek_before"] != pause["peek_at_edge"]) == arm.endswith("-P"),
                "预取对照未达到")
    events = [v for r in groups.values() for v in r["events"]]
    return dict(kind="replay", profile=profile, expected=expected, format="VCD",
                expectation_bound=declared,
                provenance="behavior_and_parameters",
                plan_sha256=digest(encoded(plan)), status="verified", outcomes=outcomes,
                vectors=dict(zip("PR", rows)), runs=list(groups.values()),
                totals=dict(changes=sum(r["vcd_changes"] for r in groups.values()), pre=len(events),
                            edges=sum(e["edge_ps"] is not None for e in events)))


def invoke(argv, cwd, log):
    start = time.perf_counter()
    with log.open("xb") as f:
        proc = subprocess.run([str(a) for a in argv], cwd=cwd, stdin=subprocess.DEVNULL,
                              stdout=f, stderr=subprocess.STDOUT, timeout=30, check=False)
    require(proc.returncode == 0, f"命令退出 {proc.returncode}，详见 {log.name}", "run_failed")
    return round((time.perf_counter() - start) * 1000, 3)


def run_ring(plan_dir, dest, healthy=False, pool=None):
    src = Path(__file__).resolve().parents[1] / "examples/ring"
    contract = read_json(src / "contract.json")
    plan = load_plan(plan_dir, contract, pool)
    cc, runner = shutil.which("iverilog"), shutil.which("vvp")
    require(cc and runner, "未找到同一环境的 Icarus iverilog / vvp", "unavailable")
    dest.mkdir(parents=True, exist_ok=False)
    dest = dest.resolve()
    expected = "healthy" if healthy else "fault"
    # Record the falsifiable prediction before compiling either variant.
    with (dest / "expectation.json").open("xb") as file:
        file.write(encoded(expectation(plan, "ring", expected)))
    elapsed = {}
    for rev in ("before", "after"):
        fault = int(rev == "before" and not healthy)
        elapsed[rev] = invoke([cc, "-g2012", "-s", "pair_tb", f"-Ppair_tb.FAULT={fault}",
                               "-o", rev + ".vvp", src / "queue.sv", src / "tb.sv"],
                              dest, dest / (rev + "-compile.log"))
    for arm in ARMS:
        rev, side = arm.split("-")
        loc = dest / arm
        write_new(loc, {"input.txt": plan_files(plan)[side + ".txt"]})
        elapsed[arm] = invoke([runner, dest / (rev + ".vvp"), "+INPUT=input.txt"], loc, loc / "sim.log")
    rec = evaluate(dest, contract, plan, "ring", expected)
    rec.update(engine="Icarus", milliseconds=elapsed, provenance="compiled_locally",
               pool_check="matched" if pool else ("generated" if plan["anchor_id"] is None else "not_checked"),
               binaries={r: digest(binary(dest / (r + ".vvp"))) for r in ("before", "after")},
               source={k: digest(binary(src / k)) for k in ("queue.sv", "tb.sv", "contract.json")})
    return rec
