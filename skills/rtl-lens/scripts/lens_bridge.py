"""Optional real stdio replay through an explicitly supplied trusted EdgeWeave checkout."""
import importlib.util
from pathlib import Path
import sys
import tempfile
import time

from pairs import VCD_LIMIT, binary, digest, require
from waves import Wave, PROFILES


def audit_ring(root, runs_dir, records):
    root = root.resolve()
    client_module = root / "mcp_bench.py"
    require(client_module.is_file() and (root / "lens.py").is_file(),
            "请指向可信的沿迹源码包根目录", "unavailable")
    spec = importlib.util.spec_from_file_location("pair_edgeweave_stdio", client_module)
    client = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(client)
    src = Path(__file__).resolve().parents[1] / "examples" / "ring"
    scope, mapping = PROFILES["ring"]
    names = [scope + "." + f for k, (f, _) in mapping.items()
             if k in ("clock", "reset", "request", "stall", "rptr", "data", "valid", "pop0", "pop1", "peek")]
    totals = []
    with tempfile.TemporaryDirectory(prefix="pair-rtl-") as tmp:
        db = Path(tmp) / "work.db"
        for r in records:
            file = (runs_dir / r["arm"] / "run.vcd").resolve()
            blob = binary(file, VCD_LIMIT)
            require(digest(blob) == r["vcd_hash"], "复核时 VCD 已变化")
            wave = Wave(blob, "ring")
            cmd = [sys.executable, "-I", "-B", str(root / "lens.py"), "serve", "--profile", "lean",
                   "--root", str(src), "--source", "queue.sv", "--db", str(db), "--capture", str(file)]
            with (runs_dir / r["arm"] / "mcp.stderr").open("xb") as log:
                svc = client.Stdio(cmd, log)
                try:
                    info = svc.initialize()
                    if not db.exists():
                        svc.build("index_refresh", 60)
                    seed = {"module": "demo_ring", "signal": "head_q"}
                    tree = svc.call("signal", **seed)
                    if tree["status"] == "needs_full":
                        svc.build("index_focus", 60, file="queue.sv", tier="full")
                        tree = svc.call("signal", **seed)
                    require(tree["status"] == "ok" and not tree["truncated"] and
                            tree["freshness"]["status"] == "verified", "沿迹未确认头指针驱动")
                    drivers = [v["line"] for v in tree["steps"] if v["kind"] == "driver"
                               and v["name"] == "head_q" and "advance" in v["detail"]]
                    require(len(drivers) == 1, "沿迹驱动候选不唯一")
                    events, costs = [], []
                    for start in range(0, wave.end + 1, 30000):
                        end = min(start + 29999, wave.end)
                        t0 = time.perf_counter()
                        out = svc.call("trace_events", terms=" ".join(names),
                                       start=str(start), end=str(end), limit=64)
                        costs.append(round((time.perf_counter()-t0)*1000, 3))
                        require(out["format"] == "vcd" and out["time_unit"] == "1ps"
                                and not out["partial"] and not out["truncated"] and not out["warnings"]
                                and out["matched"] == len(out["rows"]), "沿迹窗口缺证或截断")
                        events.extend([e["line"], int(e["time"]), e["signal"], e["width"], e["value"].lower()]
                                      for e in out["rows"])
                    require(events == wave.events and digest(binary(file, VCD_LIMIT)) == r["vcd_hash"],
                            "沿迹与局部 VCD 不符")
                    totals.append(dict(arm=r["arm"], matched=len(events), info=info,
                                       driver_line=drivers[0], window_ms=costs, peak_mib=svc.memory()))
                finally:
                    svc.close()
    return totals
