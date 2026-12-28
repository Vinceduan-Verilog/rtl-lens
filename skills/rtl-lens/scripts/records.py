"""Check the observation contract, keeping requests separate from physical transfers."""
import re

from pairs import ARMS, VCD_LIMIT, Issue, binary, digest, parse_rows, require
from waves import MAX_FRAMES, Wave


def log_frames(raw, end_ps):
    pending = []
    result = []
    case = None
    opened = finished = False
    # Only the simulator's file-name footer may contain native Windows bytes.
    for num, raw_line in enumerate(raw.splitlines(), 1):
        if not raw_line.strip():
            continue
        if raw_line == b"VCD info: dumpfile run.vcd opened for output.":
            require(not (opened or pending or result or case), f"日志 L{num} 重复或中途启动转储")
            opened = True
            continue
        footer = re.fullmatch(
            rb"(?:(?:[A-Za-z]:)?[^\r\n:]*[\\/])?tb\.sv:\d+: "
            rb"\$finish called at (\d+) \(1ps\)", raw_line
        )
        if footer:
            require(case and not finished and int(footer[1]) == end_ps,
                    f"日志 L{num} 结束记录重复或与波形终点不符")
            finished = True
            continue
        try:
            line = raw_line.decode("utf-8")
        except UnicodeDecodeError as error:
            raise Issue(f"日志 L{num} 损坏或非 UTF-8") from error
        fields = line.strip().split(",")
        if fields[0] not in ("OBS", "PRE", "EDGE", "CASE"):
            # This is a closed observation format. Unknown simulator messages
            # may include failures preceded by timestamps or severity markers.
            require(re.fullmatch(r"(?i)UVM_(?:ERROR|FATAL)\s*:\s*0", line.strip()),
                    f"日志 L{num} 含未识别信息或额外错误")
            continue
        require(case is None, "每个文件只能绑定一次运行")
        require(line.isascii(), f"日志 L{num} 采样字段不是 ASCII")
        if fields[0] == "OBS":
            require(len(result) < MAX_FRAMES, "日志超过局部记录范围")
            require(not pending, f"L{num} 缺少上一拍 EDGE")
            require(len(fields) == 10, f"L{num} 非九列 OBS")
            pending = [list(map(int, fields[1:])), num]
        elif fields[0] == "PRE":
            require(len(pending) == 2, f"L{num} PRE 未配对")
            values = [s.split("=", 1) for s in fields[1:]]
            require(all(len(f) == 2 for f in values), "PRE 字段损坏")
            vals = dict(values)
            require(set(vals) == set("c sent got age pending wr stall req count rptr valid out0 out1 expect0 expect1".split())
                    and len(vals) == len(values), "PRE 字段缺失或重复")
            pending += [vals, num]
        elif fields[0] == "EDGE":
            require(len(pending) == 4 and len(fields) == 11, f"L{num} EDGE 缺失或重复")
            vals = [int(x, 10 if i < 7 else 16) for i, x in enumerate(fields[1:])]
            result.append(pending + [vals, num])
            pending = []
        else:
            require(len(fields) == 4 and fields[3] in ("FAIL_HEAD", "PASS"), "终止状态未知或非目标异常")
            if pending:
                require(len(pending) == 4 and fields[3] == "FAIL_HEAD", "CASE 前缺少时钟沿")
                result.append(pending + [None, None])
            case = (int(fields[1]), int(fields[2]), fields[3], num)
    require(case and result and len(result) <= MAX_FRAMES, "缺 CASE、空日志或周期超限")
    return case, result


def inspect_run(directory, row, profile, capacity, *, fault):
    require(parse_rows(binary(directory / "input.txt").decode("ascii")) == [row],
            "实跑输入与冻结向量不符")
    log, stream = binary(directory / "sim.log"), binary(directory / "run.vcd", VCD_LIMIT)
    wave = Wave(stream, profile)
    case, frames = log_frames(log, wave.end)
    wave.bind(row, fault)
    ident, n, pos, stall, gap, aux, seed, lag, span = row
    require(case[0] == ident, "向量编号与日志不符")
    require(wave.rises == [5000, 15000] + [25000 + j * 10000 for j in range(len(frames)) if frames[j][4]],
            "VCD 与日志中的真实上升沿不一致")
    require(case[1] == len(wave.rises), "CASE 周期未对应最后执行沿")
    require(wave.get("meta_c", wave.end) == case[1],
            "波形终点周期号不符")
    require(wave.end == (case[1] * 10000 + (2000 if case[2] == "FAIL_HEAD" else 0)),
            "VCD 末尾截断或有未归属的后续记录")
    sent = got = 0
    age = -1
    armed = False
    events = []
    word_prefix = 0x5A3C0000

    def word(offset):
        return word_prefix | (seed << 8) | offset

    for i, (obs, ol, pre, pl, edge, el) in enumerate(frames):
        c = 2 + i
        require(int(pre["c"]) == c and obs[:2] == [ident, c], f"错序或缺拍 c={c}")
        count = sent - got
        if age < 0 and got == pos and count:
            age = 0
        if age == aux:
            armed = True
        hold = int(0 <= age < stall)
        req = min(count, 2 if armed else 1) if not hold or armed else 0
        planned = 0 if hold else req
        write = int(sent < n and count < capacity)
        require(0 <= count <= capacity, "队列超界")
        require(obs == [ident, c, age, hold, int(armed), req, planned, got, got],
                f"OBS 意图、存量或时间错误 c={c}")
        require([int(pre[k]) for k in ("sent", "got", "age", "pending", "wr", "stall", "req", "count")]
                == [sent, got, age, int(armed), write, hold, req, count], f"PRE 与计划不符 c={c}")
        tick = 10000 * c + 2000
        pins = wave.pins(tick)
        modulus = 5
        cycle_name = "meta_c"
        require(wave.get(cycle_name, tick) == c, "周期号与 VCD 不符")
        require(pins["rptr"] == (got + int(fault and age == 1 and aux == 0)) % modulus,
                f"头指针越界或位置不符 c={c}")
        require(pins["occ"] == count and pins["tail"] == sent % 5 and pins["pushed"] == write,
                "环形队列存量或写入位置不符")
        pop = [int(planned >= 1), int(planned >= 2)]
        require([pins["pop0"], pins["pop1"]] == pop, "消费位置、前缀或组合许可不符")
        require(pins["flush"] == 0 and pins["enqueue"] == write and (not write or pins["word"] == word(sent)),
                f"清空或真实写入序列不一致 c={c}")
        valid = (1 << min(2, count)) - 1
        require(pre["valid"] == format(valid, '02b'), f"有效位错误 c={c}")
        require([pins[k] for k in ("clock", "reset", "stall", "request", "rptr", "valid")]
                == [0, 1, hold, req, int(pre["rptr"]), valid], f"引脚与 PRE 不一致 c={c}")
        actual = [int(pre[k], 16) for k in ("out0", "out1")]
        expected = [word(got), word(got + 1)]
        require(pins["data"] == actual[0] + (actual[1] << 32), f"VCD 数据不符 c={c}")
        require([int(pre[k], 16) for k in ("expect0", "expect1")] == expected,
                f"检查器期望与独立队列不符 c={c}")
        wrong = actual[:min(2, count)] != expected[:min(2, count)]
        entry = dict(c=c, epoch=1, pre_ps=tick, obs_line=ol, pre_line=pl, edge_line=el,
                     request=req, blocked=bool(hold), count=count, before_got=got,
                     intent_count=planned, edge_ps=None, consumed=None,
                     pointer=pins["rptr"], pointer_at_edge=None, pointer_change_line=None,
                     actual=[f"{x:08x}" for x in actual[:min(2, count)]],
                     expected=[f"{x:08x}" for x in expected[:min(2, count)]],
                     mismatch=wrong, vcd_data_line=wave.item("data", tick)[1])
        events.append(entry)
        if edge is None:
            require(wrong and i == len(frames) - 1 and case[2] == "FAIL_HEAD",
                    "未推进的末拍缺少目标错误")
            continue
        require(not wrong, f"未在第一个真实错序处停止 c={c}")
        et = tick + 3000
        require(wave.pins(et - 1) == pins, f"PRE 到采样沿前的引脚发生额外变化 c={c}")
        require(edge == [et // 1000, c, hold, req, pins['pop0'], pins['pop1'],
                         pins['rptr'], valid, *actual], f"EDGE 与引脚不一致 c={c}")
        require(pins['pop0'] + pins['pop1'] == planned, f"请求与真实允许消费不符 c={c}")
        require(wave.get("clock", et) == 1, f"缺少实际时钟沿 c={c}")
        ptr, pline = wave.item("rptr", et)
        entry.update(edge_ps=et, consumed=planned, pointer_at_edge=ptr)
        post = wave.pins(et)
        end_count = count + write - planned
        require(post["valid"] == (1 << min(2, end_count)) - 1,
                f"沿后有效位或排空错误 c={c}")
        next_got, next_sent = got + planned, sent + write
        require(post["occ"] == end_count and post["tail"] == next_sent % 5,
                f"沿后存量或尾指针错误 c={c}")
        for lane in range(min(2, end_count)):
            value = word(next_got + lane)
            if hold and fault and req:
                # A one-slot advance may expose a stale entry from the prior wrap.
                address = (next_got + 1 + lane) % 5
                last = next_sent - 1 - (next_sent - 1 - address) % 5
                value = word(last) if last >= 0 else 0
            require((post["data"] >> (lane * 32)) & 0xffffffff == value,
                    f"沿后第 {lane} 路数据不符 c={c}")
        step = req if fault else planned
        require(ptr == (pins["rptr"] + step) % modulus, f"指针增量错误 c={c}")
        if ptr != pins["rptr"]:
            entry.update(pointer_change_line=pline)
        if hold:
            post_data, post_line = wave.item("data", et)
            observed = [post_data & 0xffffffff, post_data >> 32]
            require(wave.get("valid", et) == 3, "写入后两项未能同时观察到")
            require(wave.get("data", tick + 10000) == post_data, "恢复检查前输出变化")
            entry.update(output_final=[f"{x:08x}" for x in observed],
                         post_data_line=post_line, output_mismatch=observed != expected)
        if "peek" in pins:
            peek = wave.get("peek", et)
            require(peek == ((pins["rptr"] + req) % 5 if req else pins["peek"]),
                    "预取地址增量不符")
            entry.update(peek_before=pins["peek"], peek_at_edge=peek)
        got += planned
        sent += write
        if planned:
            armed = False
        if age >= 0:
            age += 1
    blocked = [i for i, v in enumerate(events) if v["blocked"]]
    require(len(blocked) == 1 and blocked[0] + 1 < len(events), "未覆盖完整暂停和恢复")
    j = blocked[0]
    stop, resume = events[j:j + 2]
    require(stop["consumed"] == 0 and stop["count"] == 1 and resume["count"] == 2
            and resume["request"] == 2 and resume["pointer"] == stop["pointer_at_edge"],
            "实际执行未达到单项暂停后双取条件")
    if case[2] == 'FAIL_HEAD':
        require(aux == 0 and resume["mismatch"] and resume is events[-1] and
                resume["consumed"] is None and resume["actual"][0] == resume["expected"][1],
                "非目标首错特征")
    else:
        require(got == sent == n and resume["consumed"] == 2 and len(events) >= 3
                and all(e["count"] == 0 for e in events[-3:]), "未完整排空或恢复沿无效")
    return {"case": ident, "status": case[2], "case_line": case[3], "pause": stop,
            "resume": resume, "scope": wave.scope, "events": events, "parameters": wave.params,
            "vcd_changes": len(wave.events), "vcd_hash": digest(stream), "log_hash": digest(log)}


def assess(records, expected="fault"):
    require(set(records) == set(ARMS), "四格缺失或标签不符")
    ref = records["before-P"]["pause"]
    for k in ARMS:
        current = records[k]
        early = k.endswith("-P")
        wait = current["pause"]
        require(wait["output_mismatch"] == current["resume"]["mismatch"], "沿后与恢复检查不一致")
        require(wait["request"] == int(early) and wait["consumed"] == 0
                and all(wait[v] == ref[v] for v in ("c", "count", "before_got", "expected", "actual")),
                "两组的暂停前历史或提前请求不匹配")
        target = k == "before-P" and expected == "fault"
        wanted = "FAIL_HEAD" if target else "PASS"
        require(current["status"] == wanted, f"{k} 实际 {current['status']} 预期 {wanted}", "conflict")
    return {k: records[k]["status"] for k in ARMS}
