"""Small, deterministic adapter for the explicit-request dual dequeue family."""
import hashlib
import json
from pathlib import Path


VERSION = "0.48.0"
VCD_LIMIT = 16 << 20
RULE = {
    "schema": "edgeweave/ring-demo-1",
    "module": "demo_ring",
    "permit": "permit_i",
    "request": "want_i",
    "accepted": [
        "take_first_o",
        "take_next_o"
    ],
    "logical_head": "head_q",
    "speculative": "peek_q",
    "comparison": "accepted_items_in_write_order"
}
LABELS = ("id", "n", "pos", "stall", "gap", "aux", "payload_seed", "lag", "span")
ARMS = ("before-P", "before-R", "after-P", "after-R")


class Issue(ValueError):
    def __init__(self, reason, status="insufficient"):
        super().__init__(reason)
        self.status = status


def require(truth, reason, status="insufficient"):
    if not truth:
        raise Issue(reason, status)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def binary(path, limit=8 << 20):
    path = Path(path)
    require(path.is_file() and not path.is_symlink(), f"需要普通文件 {path.name}")
    with path.open("rb") as f:
        b = f.read(limit + 1)
    require(len(b) <= limit, f"文件超限 {path.name}，请导出单次运行的局部证据")
    return b


def nondup(entries):
    data = {}
    for k, v in entries:
        require(k not in data, f"重复字段 {k}", "invalid")
        data[k] = v
    return data


def read_json(path):
    return parse_json(binary(path))


def parse_json(blob):
    def bad(_):
        raise Issue("非法数值", "invalid")
    return json.loads(blob.decode("utf-8-sig"), object_pairs_hook=nondup, parse_constant=bad)


def encoded(data):
    return (json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode()


def contract_hash(c):
    return digest(json.dumps(c, ensure_ascii=False, sort_keys=True, allow_nan=False,
                             separators=(",", ":")).encode())


def exact(x, v):
    return type(x) is type(v) and x == v


def gate(c):
    """Only the sampled one-in, prefix-two-out protocol is supported."""
    require(isinstance(c, dict), "契约必须为 JSON 对象", "invalid")
    b = c.get("behavior")
    require(isinstance(b, dict), "缺 behavior 接口语义")
    wanted = {"clocks": 1, "lanes": 2, "event": "pending", "buffered": True,
              "stall_request": True, "packing": 1, "cross_packet": False,
              "fallthrough": False, "odd_start": False}
    missing, wrong = [], []
    for obj, params in [(c, {"profile": "fifo", "aux": True}), (b, wanted)]:
        for k, v in params.items():
            if k not in obj or obj[k] is None:
                missing.append(k)
            elif not exact(obj[k], v):
                wrong.append(k)
    for k in ("request_while_stalled_legal", "ordered_prefix", "allow_request_change"):
        if b.get(k) is not True:
            (missing if b.get(k) is None else wrong).append(k)
    require(not wrong, "不符合本规则的协议条件 " + ", ".join(wrong), "incompatible")
    require(not missing, "接口语义未确认 " + ", ".join(missing))
    for k, obj in (("depth", c), ("capacity", b), ("max_n", c)):
        require(type(obj.get(k)) is int, "缺少整数 " + k)
    require(2 <= b["capacity"] <= c["depth"] and c["max_n"] >= 2,
            "无法容纳或提供两项", "incompatible")
    return b


def check_rule(rule):
    require(isinstance(rule, dict) and set(rule) == set(RULE) and
            json.dumps(rule, sort_keys=True) == json.dumps(RULE, sort_keys=True),
            "机制不在当前验证范围，不能自动复用", "incompatible")


def vector(v, c):
    require(isinstance(v, list) and len(v) in (7, 9) and all(type(x) is int for x in v),
            "向量须为 7 或 9 个整数", "invalid")
    r = v + ([0, 1] if len(v) == 7 else [])
    i, n, pos, stall, gap, aux, seed, lag, span = r
    require(0 <= i <= 2147483647 and 1 <= n <= min(c["max_n"], 128) and 0 <= pos < n
            and stall in (0, 1, 2, 3, 4, 8, 16) and gap in (0, 1, 2, 4)
            and -1 <= aux <= stall and 1 <= seed <= 255
            and lag in (0, 1) and (lag == 0 or aux == stall) and span in (1, 2, 4, 8),
            f"向量 {i} 含非法取值", "invalid")
    return r


def parse_rows(s):
    try:
        return [[int(v) for v in row.split()] for row in s.splitlines() if row.strip()]
    except ValueError as error:
        raise Issue("向量须为十进制整数", "invalid") from error


def as_text(r):
    return " ".join(map(str, r)) + "\n"


def comparable(r):
    return r[1:5] + r[6:]


def feasible(r):
    return r[1] >= r[2] + 2 and r[3:5] == [1, 0] and r[7:] == [0, 1]


def check_pair(rows, c):
    gate(c)
    require(len(rows) == 2, "必须同时提供 P、R 两条输入", "invalid")
    a, b = (vector(x, c) for x in rows)
    require(a[0] != b[0] and comparable(a) == comparable(b), "编号必须不同，仅允许 aux 不同", "invalid")
    require(feasible(a) and a[5] == 0 and b[5] == b[3],
            "需要暂停一拍、连续写入、可达双取和单次意图", "incompatible")
    return a, b


def load_pool(path, seed):
    if path is None:
        require(seed is None, "指定池种子时须提供候选池", "invalid")
        return None
    p = Path(path)
    if p.suffix.lower() == ".json":
        obj = read_json(p)
        if isinstance(obj, list):
            require(seed is None, "单池不能再指定池种子", "invalid")
            return obj
        require(isinstance(obj, dict) and seed is not None and str(seed) in obj, "请指定存在的池种子")
        return obj[str(seed)]["expanded"]
    require(seed is None, "文本是单池，不能再指定池种子", "invalid")
    return parse_rows(binary(p).decode("utf-8-sig"))


def make_plan(c, rule, rows=None, budget=32, seed=17, anchor=None):
    check_rule(rule)
    gate(c)
    require(type(budget) is int and 2 <= budget <= 32, "预算须为 2 至 32 条，不发半对", "budget")
    require(type(seed) is int and 1 <= seed <= 255, "载荷种子超限", "invalid")
    if rows is None:
        require(anchor is None, "指定锚点需要原始池", "invalid")
        a = [1, min(4, c["max_n"]), 0, 1, 0, 0, seed, 0, 1]
        b = [2] + a[1:5] + [1] + a[6:]
        origins = ["generated", "generated"]
        parent = None
    else:
        require(isinstance(rows, list) and 0 < len(rows) <= 4096, "空池或单池超限", "invalid")
        candidates = [vector(v, c) for v in rows]
        ids = {r[0] for r in candidates}
        require(len(ids) == len(rows), "向量编号重复", "invalid")
        require(len({tuple(v[1:]) for v in candidates}) == len(candidates), "重复输入行", "invalid")
        by_key = {}
        for r in candidates:
            if feasible(r) and r[5] in (0, 1):
                by_key.setdefault(tuple(comparable(r)), {}).setdefault(r[5], r)
        require(by_key, "没有同机制可用的锚点，不能跨种子拼接或改停顿长度")
        # Prefer an existing pair, then a shorter legal transaction. No outcomes are read.
        if anchor is not None:
            require(type(anchor) is int and anchor in ids, "锚点编号不存在", "invalid")
            by_key = {k: g for k, g in by_key.items() if any(v[0] == anchor for v in g.values())}
            require(len(by_key) == 1, "所选行不满足本规则的适用条件")
        k, group = min(by_key.items(), key=lambda ent: (-len(ent[1]), ent[0]))
        parent = group[0][0] if 0 in group else group[1][0]
        new_id = next(v for v in range(1, len(ids) + 2) if v not in ids)
        a, b = [group.get(aux, [new_id, *k[:4], aux, *k[4:]]) for aux in (0, 1)]
        origins = ["pool" if x in group else "paired" for x in (0, 1)]
    check_pair([a, b], c)
    return {"schema": "rtl-pair/plan-1", "rule": rule, "contract_hash": contract_hash(c),
            "columns": list(LABELS), "P": a, "R": b, "origin": dict(zip("PR", origins)),
            "anchor_id": parent, "budget": budget, "used": 2, "remaining": budget - 2,
            "evidence": "plan_only",
            **({} if rows is None else {"pool_sha256": digest(encoded(rows)), "pool_seed": None,
                                         "requested_id": anchor})}


def plan_files(plan):
    return {"plan.json": encoded(plan),
            "P.txt": as_text(plan["P"]).encode(), "R.txt": as_text(plan["R"]).encode(),
            "pair.txt": (as_text(plan["P"]) + as_text(plan["R"])).encode()}
