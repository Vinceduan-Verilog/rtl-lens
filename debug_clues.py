"""Domain vocabulary and arithmetic checks for an observed failure.

No design names or layout assumptions belong here. A topic is a retrieval
hint, never a claim about the active path or whether an offer was accepted.
"""

import re

_TOPICS = (
    (r"槽位|槽号|\bslots?\b", "slot retire reserved release alloc"),
    (r"回放|重放|\breplay(?:ed|ing)?\b", "replay"),
    (r"时间戳|\btime[ _-]?stamp\b", "timestamp stamp time"),
    (r"快照|\bsnapshot\b", "snapshot snap capture"),
    (r"循环冗余|(?<![a-z])crc(?![a-z])", "crc"),
    (
        r"除法|相除|求余|余数|\b(?:divid\w*|division|remainder|quotient)\b",
        "div divide quotient remainder",
    ),
    (r"乘法|相乘|乘积|\bmultipli\w*", "mul multiply product"),
    (r"移位|左移|右移|\bshift\w*\b", "shift shifter"),
    (r"取指|\b(?:instruction )?fetch\b", "fetch instr pc"),
    (r"分支预测|\bbranch\b", "branch predict"),
    (r"有效(?:位|信号|数据|标[志记])|是否有效|\bvalid(?:ity)?\b", "valid vld"),
    (r"\bwishbone\b", "wishbone wb wbm wbs"),
    (
        r"(?<![a-z])(?:AXI[34]?(?:[-_ ]?lite)?|AHB|APB)\s*(?:读数据|reads?\b)|\bread data\b",
        "rdata rready rvalid",
    ),
    (
        r"(?<![a-z])(?:AXI[34]?(?:[-_ ]?lite)?|AHB|APB)\s*(?:写数据|writes?\b)|\bwrite data\b",
        "wdata wvalid wready",
    ),
    (r"散写|分散写|(?<![a-z])scatter", "scatter sg"),
    (r"聚读|聚集读|汇聚读|(?<![a-z])gather", "gather sg"),
    (r"暂停|挂起|(?<![a-z])(?:pause|suspend)", "pause paused suspend"),
    (r"恢复运行|解除暂停|(?<![a-z])resume", "resume unpause"),
    (r"轮转|轮询仲裁|round[ _-]?robin|(?<![a-z])rr(?![a-z])", "rr arb grant"),
    (r"仲裁|优先级|arbitrat|priority", "arb grant priority"),
    (r"描述符|descriptor", "descriptor desc"),
    (r"预取|预读|prefetch", "prefetch prefetched"),
    (r"任务链|链表|链式|\b(?:job|task|descriptor) chain\b|linked list", "chain successor link"),
    (r"跨帧|帧间|跨行|行间距|步长|stride|row pitch", "frame stride pitch row"),
    (r"转置|transpose", "transpose"),
    (r"中断|interrupt|(?<![a-z])irq", "irq interrupt"),
    (r"校验位|奇偶校验|parity", "parity"),
    (r"溢出|overflow|overrun", "overflow overrun"),
    (r"下溢|underflow|underrun", "underflow underrun"),
    (r"乱序|out.of.order|reorder", "reorder order"),
    (r"未对齐|非对齐|misalign|unaligned", "unaligned align"),
    (
        r"(?<![a-z])(?:slverr|decerr|rresp|bresp)(?![a-z])|错误地址|读出错|写出错|(?:read|write|bus) (?:fault|error)|(?:fault|error) address",
        "fault error err",
    ),
)
_READ = re.compile(r"读(?:取|突发|请求|操作|返回|响应|出错)|\bread\b|\brresp\b", re.I | re.ASCII)
_WRITE = re.compile(r"写(?:入|突发|请求|操作|返回|响应|出错)|\bwrite\b|\bbresp\b", re.I | re.ASCII)
_ADDRESS = re.compile(r"地址|addr(?:ess)?|偏移|offset", re.I)
_CLAUSE = re.compile(
    r"[，,。；;！\r\n]+|(?<![不非])但(?:是)?|然而|可是|(?<=正常)[而却]|(?<=正确)[而却]"
    r"|(?<=[a-zA-Z0-9)])\.\s+(?=[a-zA-Z])"
)
_OK = re.compile(
    r"(?:正常(?:结束|完成|工作)?|正确|符合预期|成功|无误|通过|"
    r"(?:没有|无)(?:总线(?:读写)?报?错(?:误)?|错误|问题|异常)|没问题|"
    r"\bno bus errors?(?: on (?:software )?(?:reads?|writes?))?|"
    r"\b(?:correct|normal|passed|passes))"
    r"(?:的?\s*0x[0-9a-f]+|\s*\(0x[0-9a-f]+\))?[.!]?$",
    re.I | re.ASCII,
)
# Keep uncertain clauses intact. A negation may be several characters away
# from the status, and a healthy suffix may describe recovery from a fault.
_DOUBT = re.compile(
    r"[未不非没]|无(?:法|效|响应)|失败|异常|超时|卡住|停滞|丢失|重复|错位|错误(?!地址|码|类型)|"
    r"偶尔|有时|平时|原本|本来|起初|此前|先前|一开始|应该|应当|本应|期望|预期|假如|如果|是否|"
    r"注错|注入|反而|仍然|依旧|还是|[?？]|才|只(?:有|在|能|剩)|仅|"
    r"(?:[两二三四五六七八九十多几]|[0-9]+)\s*次|\b(?:only|barely|after retries)\b|"
    r"\b(?:not|never|no|unable|failed|failure|mismatch|timeout|stuck|expected|should|sometimes)\b|uvm_(?:error|fatal)",
    re.I | re.ASCII,
)
_CONTINUATION = re.compile(
    r"^(?:之后|随后|后来|然后|接着|从此|偶尔|有时|下一拍|现在|"
    r"(?:启动|上电|初始化|复位|运行)(?:之?后|时)|运行)?(?:就|再也|仍|才|开始)?"
    r"(?:递增|递减|加载|清零|跳转|计数)?"
    r"(?:卡死|卡住|超时|异常|停滞|失败|死锁|出错|未|不再|没有|无法|无响应|丢失)"
)


def focus(symptom):
    """Exclude short, explicitly healthy clauses only from weak scoring."""
    keep = []
    removed = False
    parts = [p for p in map(str.strip, _CLAUSE.split(symptom)) if p]
    for i, part in enumerate(parts):
        # "没有错误" can be reassuring, "并非没有错误" cannot.
        status = _OK.search(part) if len(part) <= 64 else None
        if (
            status
            and not _DOUBT.search(part[: status.start()])
            # "计数器正常，随后卡死" needs the subject of the first clause.
            and not (i + 1 < len(parts) and _CONTINUATION.match(parts[i + 1]))
        ):
            removed = True
        else:
            keep.append(part)
    return "，".join(keep) if removed and keep else symptom


def topics(symptom):
    names = []
    for pattern, words in _TOPICS:
        if re.search(pattern, symptom, re.I | re.ASCII):
            names.extend(words.split())
    return list(dict.fromkeys(names))[:12]


def qualifiers(symptom, labels):
    """Use transaction direction and address roles to disambiguate bus clues."""
    words = []
    if "fault" in labels:
        if _ADDRESS.search(symptom):
            words.extend(["fault_addr", "err_addr", "addr", "address"])
        for pattern, terms in (
            (_READ, "rd_addr araddr rd rresp read"),
            (_WRITE, "wr_addr awaddr wr bresp write"),
        ):
            if pattern.search(symptom):
                words.extend(terms.split())
        if re.search(r"slverr|decerr|[rb]resp", symptom, re.I):
            words.append("axi")
    if re.search(r"源(?:地址|数据|端)|\bsource\b", symptom, re.I | re.ASCII):
        words.extend(["source", "src"])
    if "frame" in labels and _ADDRESS.search(symptom):
        # A comparison at the destination alone says nothing about which
        # endpoint advanced incorrectly. Narrow this hint to addressing strides.
        if re.search(r"目的(?:地址|数据|端|区)|目标地址|\bdestination\b", symptom, re.I | re.ASCII):
            words.extend(["destination", "dest", "dst"])
        words.extend(["base", "addr", "address"])
    if "chain" in labels and re.search(r"切换|下一|后继|next|advance", symptom, re.I):
        words.extend(["next", "advance", "successor", "channel"])
    if "prefetch" in labels and re.search(r"撤销|失效|取消|invalid|cancel", symptom, re.I):
        words.extend(["valid", "invalidate", "cancel", "clear"])
    if "irq" in labels and re.search(r"队列|\bqueue\b", symptom, re.I | re.ASCII):
        words.extend(["queue", "fifo"])
    if re.search(r"应答|响应|response|acknowledg", symptom, re.I):
        words.extend(["ack", "resp", "return"])
    if re.search(r"符号|负数|signed|negative", symptom, re.I):
        words.extend(["sign", "signed", "negative"])
    if re.search(r"完成|结束|completion|complet(?:ing|ed)", symptom, re.I):
        words.extend(["done", "complete", "ready", "ack"])
    return words


def fields(name):
    text = re.sub("([a-z])([A-Z])", r"\1_\2", name).lower()
    return set(re.findall("[a-z][a-z0-9]*", text))


def score(item, labels, roles):
    """Prefer matching guarded state transitions over generic interface ports."""
    if not labels:
        return 0
    name = fields(item["signal"])
    unit = fields(item["module"])
    primary = name.intersection(labels)
    if not primary:
        primary = {t for t in labels if len(t) >= 4 and any(p.endswith(t) for p in name)}
    feature = (name | unit).intersection(roles)
    feature.update(t for t in roles if len(t) >= 4 and any(p.endswith(t) for p in name))
    detail = item["detail"]
    nearby = fields(detail).intersection(labels)
    points = 0
    if primary:
        points += 32 + 6 * min(2, len(primary) - 1)
    elif nearby:
        points += 11
    if unit.intersection(labels):
        points += 18
    if points or ("fault" in labels and len(feature) >= 2):
        points += min(len(feature), 3) * 12
        if name.intersection(roles) and primary:
            # A handshake qualifier which enables another update is often
            # more useful than the bus payload that happens to be gated.
            points += 14
            if "guards " in item["reason"]:
                points += 16
        if item["kind"] == "driver" and " | guard " in detail:
            points += 9
            if " | event " in detail:
                points += 6
    return points


def geometry(address, length_bytes=None, beat_bytes=None):
    """Explicit byte coordinates only. No inferred burst sequence."""
    if not isinstance(address, str) or not re.fullmatch(
        r"(?:0[xX][a-fA-F0-9]{1,16}|[0-9]{1,20})", address
    ):
        raise ValueError("address must be an unsigned decimal or 0x byte address (64 bits)")
    start = int(address, 16 if address.lower().startswith("0x") else 10)
    if start >= 1 << 64:
        raise ValueError("address exceeds 64 bits")
    page = start & ~4095
    data = {
        "address": hex(start),
        "page_start": hex(page),
        "offset": start - page,
        "bytes_to_next_4k": 4096 - (start - page),
        "next_4k": hex(page + 4096),
        "basis": "Supplied byte range only. No inferred AXI bursts, beat count, lane enables or accepted transfers.",
    }
    if length_bytes is not None:
        if type(length_bytes) is not int or length_bytes < 1 or start + length_bytes > 1 << 64:
            raise ValueError("Expected a positive length_bytes that fits the address space")
        end = start + length_bytes - 1
        data.update(
            length_bytes=length_bytes, last_byte=hex(end), boundaries_crossed=(end - page) // 4096
        )
    if beat_bytes is not None:
        if (
            type(beat_bytes) is not int
            or not 1 <= beat_bytes <= 128
            or beat_bytes & (beat_bytes - 1)
        ):
            raise ValueError("beat_bytes must be a power of two between 1 and 128")
        data.update(beat_bytes=beat_bytes, offset_in_beat=start % beat_bytes)
    return data
