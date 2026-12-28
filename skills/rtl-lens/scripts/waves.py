"""Bounded VCD adapter for the supplied Icarus queue testbench.

No interpolation across reset, missing pulses or dump gaps. Times are raw ps.
"""
from bisect import bisect_right
from collections import defaultdict
import re

from pairs import require, Issue


RING = {
    "clock": ("clock_i", 1), "reset": ("reset_ni", 1), "stall": ("permit_i", 1),
    "request": ("want_i[1:0]", 2), "valid": ("offer_o[1:0]", 2),
    "rptr": ("head_q[2:0]", 3), "data": ("items_o[63:0]", 64),
    "pop0": ("take_first_o", 1), "pop1": ("take_next_o", 1),
    "pushed": ("push", 1), "occ": ("occupancy_q[2:0]", 3), "tail": ("tail_q[2:0]", 3),
    "peek": ("peek_q[2:0]", 3), "enqueue": ("write_i", 1),
    "word": ("payload_i[31:0]", 32), "flush": ("kill_i", 1),
}
PROFILES = {"ring": ("pair_tb.queue", RING)}
MAX_FRAMES = 512
LAST_PS = (MAX_FRAMES + 2) * 10000 + 2000


def number(bits):
    require(not set(bits) - set("01"), "需要的引脚含 X/Z，无法确认")
    return int(bits, 2)


class Wave:
    def __init__(self, blob, profile):
        scope, names = PROFILES[profile]
        self.scope = scope
        wanted = {scope + "." + s: (k, w) for k, (s, w) in names.items()}
        self.reported = {"clock", "reset", "stall", "request", "rptr", "valid", "data",
                         "pop0", "pop1", "peek"}
        top = scope.split(".")[0]
        meta = ["n", "pos", "stall", "gap", "aux", "seed"]
        meta += ["lag", "span", "c", "ident"]
        wanted.update({f"{top}.{item}[31:0]": ("meta_" + item, 32) for item in meta})
        params = {"pair_tb.FAULT": None, "pair_tb.queue.FAULT": None}
        self.params = {}
        param_ids = {}
        self.values = defaultdict(list)
        self.times = defaultdict(list)
        self.events = []
        text = blob.decode("ascii")
        require(re.search(r"\$timescale\s+1\s*ps\s*\$end", text), "要求 1 ps VCD 时标")
        net, stack, found, last = {}, [], set(), -1
        in_body = False
        for i, ln in enumerate(text.splitlines(), 1):
            ln = ln.strip()
            if not ln:
                continue
            if not in_body:
                if ln.startswith("$scope "):
                    stack.append(ln.split()[2])
                elif ln.startswith("$upscope"):
                    stack.pop()
                elif ln.startswith("$var "):
                    f = ln.split()
                    full = ".".join(stack + ["".join(f[4:-1])])
                    if full in params:
                        require(full not in param_ids.values() and f[1] == "parameter"
                                and int(f[2]) == 1,
                                "参数声明不符")
                        param_ids[f[3]] = full
                    if full in wanted:
                        role, width = wanted[full]
                        require(role not in found and f[3] not in net, "重复声明或歧义引脚 " + full)
                        require(int(f[2]) == width, "位宽不符 " + full)
                        found.add(role)
                        net[f[3]] = (role, full, width)
                elif ln.startswith("$enddefinitions"):
                    require(not stack and found == {a for a, _ in wanted.values()},
                            "缺少引脚 " + str(sorted({a for a, _ in wanted.values()} - found)))
                    in_body = True
                continue
            if ln.startswith("#"):
                require(ln[1:].isdigit() and last <= int(ln[1:]) <= LAST_PS,
                        "VCD 时间倒退或超出局部记录范围")
                last = int(ln[1:])
                continue
            if ln.startswith("$comment ") and ln.endswith("$end"):
                continue
            if ln in ("$dumpvars", "$end") or (ln == "$dumpall" and last < 0):
                continue
            if ln[0] == "$":
                raise Issue(f"VCD L{i} 存在停录或未支持的指令")
            if ln[0] in "bB":
                bits, key = ln[1:].split()
            elif ln[0] in "01xXzZ":
                bits, key = ln[0], ln[1:]
            else:
                raise Issue(f"VCD L{i} 非受支持的数字变化")
            if key in param_ids:
                pin = param_ids[key]
                require(last < 0 and pin not in self.params, "编译参数被覆盖")
                self.params[pin] = number(bits.lower())
            if key not in net:
                continue
            require(last >= 0, "值变化缺少时刻")
            role, full, width = net[key]
            bits = bits.lower()
            require(0 < len(bits) <= width and set(bits) <= set("01xz"), "VCD 非法位串")
            if role in self.reported:
                self.events.append([i, last, full, width, bits])
            self.times[role].append(last)
            self.values[role].append((bits, i))
        require(in_body and all(self.times[n] for n in names), "VCD 头或引脚不完整")
        require(set(self.params) == set(params), "缺编译参数")
        for name, value in params.items():
            require(value is None or self.params[name] == value, "实例参数不一致 " + name)
        self.end = last
        require(len(self.times["clock"]) == len(set(self.times["clock"])), "时钟同 tick 发生多次变化")
        self.rises = []
        prev = None
        for t, (s, _) in zip(self.times["clock"], self.values["clock"]):
            v = number(s)
            require(v != prev and (prev is not None or v == 0), "时钟缺少初值或下降沿")
            if v:
                self.rises.append(t)
            prev = v
        reset = [(t, number(row[0])) for t, row in zip(self.times["reset"], self.values["reset"])]
        require(reset == [(0, 0), (20000, 1)], "复位证据不完整或跨复位，拒绝合并")

    def bind(self, vector, fault):
        fields = ("ident", "n", "pos", "stall", "gap", "aux", "seed", "lag", "span")
        for name, expected in zip(fields, vector):
            changes = self.values["meta_" + name]
            require(len(changes) == 1 and number(changes[0][0]) == expected,
                    f"波形记录与向量字段 {name} 不符")
        require(all(v == int(fault) for v in self.params.values()), "FAULT 参数与运行组不匹配")
        clock = self.times["clock"]
        require(len(clock) == 1 + self.end // 5000
                and all(t == i * 5000 for i, t in enumerate(clock)),
                "时钟未完整记录到末沿或时刻不符")
        require(all(number(v) == 0 for v, _ in self.values["flush"]), "清空信号不在适用范围")
        for role, times in self.times.items():
            require(len(times) == len(set(times)), f"同一 tick 多次变化暂不判定 {role}")
            for t, (bits, _) in zip(times, self.values[role]):
                if t >= 20000:
                    require(t % 5000 == 0 and not set(bits) - set("01"),
                            f"仿真时基或四态证据异常 {role} @ {t} ps")
        for role in ("rptr", "data", "valid"):
            require(all(t < 20000 or t % 10000 == 5000 for t in self.times[role]),
                    f"输出在非采样沿改变 {role}")
        for role in ("enqueue", "word", "stall", "request"):
            require(all(t % 10000 == 0 for t in self.times[role]),
                    f"{role} 在非驱动时刻变化")

    def item(self, signal, at):
        p = bisect_right(self.times[signal], at) - 1
        require(p >= 0 and at <= self.end, f"{signal} 缺少 {at} ps 的值")
        bits, line = self.values[signal][p]
        return number(bits), line

    def get(self, signal, at):
        return self.item(signal, at)[0]

    def pins(self, at):
        r = {role: self.get(role, at) for role in self.times if not role.startswith("meta_")}
        r["stall"] = 1 - r["stall"]
        require(r["request"] in (0, 1, 3), "非法前缀请求 10")
        r["request"] = {0: 0, 1: 1, 3: 2}[r["request"]]
        return r
