"""Symptom-specific priors for sampled RTL statements, never runtime claims.

An alias gets a row into the sample. A local operation and its operands can
then distinguish statements writing the same name. Keep these signals of
relevance separate from the more general bus and verification vocabulary.
"""

import re

from lex_sv import identifiers

_TIMER = "timer countdown tick tmr watchdog prescaler"
_TIMERS = frozenset(_TIMER.split())
_COUNT = "count cnt counter ctr tally total"
_IRQ = "irq interrupt intr pending pend ip status"
_MASK = "wstrb strb wmask mask strobe byteen byteenable be keep tkeep"
_READ = "rdata regs regfile rf operand op rs rd read data"
_MUL = "mul mult multiply multiplier product prod mulh mulhu mulhsu"
_RESULT = "result res wb rd out dout mux sel select"
_BUFFER = "buffer buf latch latched hold held saved stage skid spill cache"
_FETCH = "fetch prefetch prefetched ifetch compressed instr insn"
_DATA = {"data", "payload", "din", "dout", "rdata", "wdata", "word", "packet", "flit"}
_STATE = "state fsm phase ns cs"
_POINTER = "ptr pointer head tail index idx"
_ROTATE = "rr arb grant next rotate round robin arbiter winner gnt"
_WINNER = {"winner", "grant", "granted", "gnt", "select", "sel", "chosen", "pick", "owner"}
_ACCEPT = {
    "done",
    "ack",
    "fire",
    "accept",
    "accepted",
    "handshake",
    "ready",
    "complete",
    "returned",
}
_OBJECTS = (
    (r"指令|instruction|retir", "instr inst insn instret minstret retire retired"),
    (r"周期|\bcycles?\b", "cycle cycles mcycle"),
    (r"字节|\bbytes?\b", "byte bytes"),
    (r"拍|\bbeats?\b", "beat beats"),
    (r"报文|包|packet|frame", "pkt packet packets frame"),
    (r"信用|额度|credit", "credit credits"),
    (r"水位|占用|深度|occupancy|fill level", "level occupancy used depth fill"),
)
_CAMEL = re.compile(r"([a-z0-9])([A-Z])")
_FIELD = re.compile("[a-z]+[0-9]*|[0-9]+")
# Only simple operands at the start of an expression, group or ternary arm.
# A member, package constant, base literal or part-select is not feedback.
_STEP = re.compile(r"(?:^|[?(]|(?<!:):)\s*([A-Za-z_][\w$]*)\s*([+-])(?![:>=])")
_SUFFIX = re.compile(r"^(?:next_|nxt_)|_(?:q|d|n|r|reg|next|nxt)$")
_SLICE = re.compile(r"\[[^\[\]?]{1,48}:")
_ONE = re.compile(r"(?:\d*'s?[bodh]|')?0*1", re.IGNORECASE)
_ZERO = re.compile(r"(?:\d*'s?[bodh]|')?0+", re.IGNORECASE)
_EDGE = re.compile(r"\b(?:pos|neg)edge\b")
_INDEX = re.compile(r"\[\s*[~!]?\s*[a-zA-Z_]")
_REDUCE = re.compile(r"[|&^~]\s*\{")


def _fields(text):
    text = text if text.islower() else _CAMEL.sub(r"\1_\2", text).lower()
    parts = set(_FIELD.findall(text))
    return parts | {p.rstrip("0123456789") for p in parts if p[-1].isdigit() and p[0].isalpha()}


def _ordinal(text):
    # The same report may contrast two ports. Use the last explicit operand
    # reference and allow common lettered and one-based naming conventions.
    matches = re.findall(
        r"第([一二三四1234])(?:个|路|组)?(?:读|操作数|源)|"
        r"\b(first|second|third|fourth|[1-4](?:st|nd|rd|th))[- ](?:read|operand|source)|"
        r"\b(?:operand|read port|source)\s*([a-d1-4])\b",
        text,
    )
    if not matches:
        return ()
    value = "".join(matches[-1])
    for i, label in enumerate(("first", "second", "third", "fourth")):
        if value == label or value[0] in ("一二三四"[i], "abcd"[i], str(i + 1)):
            return (str(i + 1), "abcd"[i], label)
    return ()


def parse(symptom):
    """Resolve bilingual cues once per request. Weak qualifiers need a context."""
    text = symptom[:4096].lower()
    roles = {}

    def has(pattern):
        return bool(re.search(pattern, text))

    timer = has(r"定时器|定时中断|计时|看门狗|倒数|\b(?:timer|watchdog|countdown|prescaler)\b")
    down = has(r"递减|倒计|减一|倒数|decrement|count(?:s|ing)?[ -]?down")
    up = has(r"递增|增加|加一|自增|increment|increase|count(?:s|ing)?[ -]?up")
    if (
        timer
        or down
        or has(
            r"计数|水位|占用量|剩余(?:长度|数量|字节)|\b(?:counters?|counts?|occupancy|increment)\b"
        )
    ):
        roles["count"] = (_TIMER + " " if timer else "") + _COUNT
        objects = " ".join(words for pattern, words in _OBJECTS if has(pattern))
        if objects:
            roles["object"] = objects
    if has(r"轮转|轮询|仲裁|公平性|round[ _-]?robin|arbitrat|\b(?:arbiter|fairness)\b"):
        roles["rotate"] = _ROTATE
    if has(r"指针|\b(?:pointer|ptr)\b|队首|队尾|\b(?:fifo|queue) (?:head|tail)\b"):
        roles["pointer"] = _POINTER
        if has(r"写|入队|write|push|enqueue"):
            roles["side"] = "wptr wrptr wr write push tail"
        elif has(r"读|出队|read|pop|dequeue"):
            roles["side"] = "rptr rdptr rd read pop head"
    if has(r"中断|interrupt|\b(?:irq|intr)\b") and (
        timer or has(r"待处理|挂起|置位|清除|pending|assert|clear|acknowledge")
    ):
        roles["irq"] = _IRQ
    if has(
        r"写掩码|字节(?:使能|选通|掩码)|写选通|\b(?:wstrb|wmask|tkeep|strobes?)\b|"
        r"(?:byte|lane)[ -]?(?:enables?|mask|strobe)|write[ -]?(?:mask|strobe)"
    ) or (has(r"字节|\bbytes?\b") and has(r"覆盖|误写|overwrit|clobber")):
        roles["mask"] = _MASK
    if has(
        r"寄存器(?:堆|组|文件)|操作数|读端口|双读|reg(?:ister)?[ -]?file|operand|read port|dual[ -]read"
    ):
        roles["read"] = _READ
    if has(
        r"高半|低半|高位|低位|高[0-9]+位|低[0-9]+位|写回|\b(?:upper|lower|high|low) (?:half|bits?|word)|write[ -]?back"
    ):
        if has(r"乘法|相乘|乘积|\b(?:mul|multipl\w*|product)\b"):
            roles["math"] = _MUL
        elif has(r"除法|商|余数|divid|quotient|remainder"):
            roles["math"] = "div divide divider quotient remainder"
        if "math" in roles or has(r"结果|result|alu"):
            roles["result"] = _RESULT
    if has(
        r"多路选择|选择器|\b(?:mux|multiplexer)\b|(?:选择|切换)(?:输入|数据源)|(?:input|data) select"
    ):
        roles["mux"] = "sel select mux src source"
    fragment = has(r"拼接|拼合|跨字|concatenat|reassembl") or (
        has(r"半字|半段|half[ -]?word|halves|合并|join")
        and has(r"取指|压缩|缓存|缓冲|fetch|compress|buffer|fragment")
    )
    if (
        fragment
        or has(
            r"锁存|暂存|保存.{0,6}(?:数据|载荷)|缓冲寄存器|buffered|latched|skid buffer|capture.{0,8}(?:data|payload)"
        )
        or (has(r"缓存|缓冲|\bbuffer\b") and has(r"残留|上一次|过期|更新|stale|overwrite|update"))
    ):
        roles["buffer"] = _BUFFER
        if has(r"取指|压缩指令|fetch|compressed instruction"):
            roles["fetch"] = _FETCH
    if has(
        r"状态机|状态(?:跳转|转移|切换|更新|卡)|下一状态|\b(?:fsm|state machine|next state|state transition)\b"
    ):
        roles["state"] = _STATE
    return Intent(
        roles,
        down,
        up,
        timer,
        fragment,
        _ordinal(text) if "read" in roles else (),
        has(r"清除|清零|clear|acknowledge"),
    )


class Intent:
    def __init__(self, roles, down, up, timer, fragment, ordinal, clear):
        self.roles = {k: frozenset(v.split()) for k, v in roles.items()}
        # Keep the first aliases of each active role in the bounded SQL prefix sample.
        first = [word for value in roles.values() for word in value.split()[:3]]
        self.terms = list(dict.fromkeys(first + " ".join(roles.values()).split()))[:24]
        self.down, self.up, self.timer = down, up, timer
        self.fragment, self.ordinal, self.clear = fragment, ordinal, clear

    def rank(self, module, name, kind, expr, guard, event):
        """Score at most one strongest local explanation, independently per row."""
        if not self.roles or kind != "driver":
            return 0, ""
        name, module, expr, guard = name[:256], module[:256], expr[:512], guard[:512]
        dst = _fields(name)
        roles = self.roles
        best = (0, "")

        def offer(points, why):
            nonlocal best
            if points > best[0]:
                best = points, why

        pointer = "pointer" in roles and any(
            w.endswith("ptr") or w in roles["pointer"] for w in dst
        )
        counts = "count" in roles or pointer
        if counts and (dst.intersection(roles.get("count", ())) or pointer):
            if self.clear and _ZERO.fullmatch(expr):
                offer(80, "counter or pointer zero assignment")
            else:
                offer(15, "counter or pointer name")
        if (counts or "rotate" in roles) and ("+" in expr or "-" in expr) and '"' not in expr:
            for operand, op in _STEP.findall(expr):
                if counts and _SUFFIX.sub("", operand) == _SUFFIX.sub("", name):
                    points = 28 + 12 * ((op == "-") == self.down and self.down != self.up)
                    if "count" in roles:
                        points += 18 * bool(dst & roles["count"])
                        points += 26 * bool(dst.intersection(roles.get("object", ())))
                        points += 18 * (self.timer and bool(dst & _TIMERS))
                    if pointer:
                        points += 18 + 22 * bool(dst.intersection(roles.get("side", ())))
                    why = "subtraction" if op == "-" else "addition"
                    offer(
                        min(points, 90),
                        why + (" with same name" if operand == name else " with related name"),
                    )
                # The next priority may follow the winner instead of the old pointer.
                if op == "+" and "rotate" in roles:
                    winner = bool(_fields(operand) & _WINNER)
                    if winner or pointer or dst & {"rr", "arb", "rotate", "robin"}:
                        points = 32 + 34 * winner + 8 * bool(dst & roles["rotate"])
                        points += 16 * bool(_fields(guard) & (_WINNER | _ACCEPT))
                        offer(
                            points, "selected index plus offset" if winner else "arbitration step"
                        )

        if "irq" in roles and dst & roles["irq"]:
            timer_gate = self.timer and bool(_fields(guard) & _TIMERS)
            literal = _ZERO if self.clear else _ONE
            update = bool(guard and literal.fullmatch(expr))
            points = 18 + 14 * bool(dst & {"pend", "pending"}) + 28 * update + 30 * timer_gate
            why = "interrupt update" if update else "interrupt name"
            offer(points, "timer in interrupt guard" if timer_gate else why)
        if "mask" in roles:
            mask = bool(dst & roles["mask"]) or any(
                w.endswith(("strb", "mask", "keep")) for w in dst
            )
            shift = "<<" in expr or ">>" in expr
            if mask and shift:
                offer(70 + 16 * bool(_SLICE.search(expr)), "shifted lane mask")
            elif mask:
                offer(
                    24 + 18 * ("?" in expr or "[" in guard) + 10 * ("[" in expr),
                    "lane mask candidate",
                )
            elif shift and _SLICE.search(expr) and "'" in expr:
                offer(34, "shift with indexed operand")
        if "read" in roles and (dst & roles["read"] or any(w.endswith("rdata") for w in dst)):
            indexed = bool(_INDEX.search(expr))
            match = self.ordinal and any(
                w in self.ordinal or (w.endswith(self.ordinal[0]) and not w[-2:].isdigit())
                for w in dst
            )
            points = (
                18 + 26 * indexed + 8 * ("?" in expr) + 16 * bool(_fields(module) & roles["read"])
            )
            if match:
                offer(points + 22, "numbered operand read")
            else:
                offer(points, "indexed operand" if indexed else "operand name")

        if "result" in roles or "mux" in roles or "buffer" in roles or "state" in roles:
            sources = identifiers(expr)
            src = _fields(" ".join(sources))
            select = "?" in expr
            sliced = bool(_SLICE.search(expr))
            if "result" in roles:
                math = roles.get("math", frozenset())
                context = bool((_fields(module) | dst | src) & math)
                if dst & roles["result"] or context:
                    extract = sliced or ">>" in expr
                    if extract or (select and dst & roles["result"]):
                        points = 14 + 18 * context + 22 * select + 24 * extract + 12 * bool(event)
                        offer(points, "result slice/shift" if extract else "result selection")
                    if dst & math and src & math and "{" in expr:
                        offer(26, "arithmetic control names")
            if "mux" in roles and (select or (guard and sources and _fields(guard) & roles["mux"])):
                offer(32 + 24 * bool((dst | src) & roles["mux"]), "conditional selection")
            if "buffer" in roles and sources:
                held = bool(dst & roles["buffer"])
                joined = "{" in expr and "," in expr and not _REDUCE.search(expr)
                clocked = bool(_EDGE.search(event[:256]))
                if held or (clocked and dst & _DATA) or (self.fragment and joined):
                    points = 18 + 24 * held + 12 * clocked + 8 * bool(guard)
                    if "fetch" in roles and (src | _fields(guard)) & roles["fetch"]:
                        points += 18 if held else 6
                    if self.fragment:
                        points = points + 14 * sliced + 14 * joined if sliced or joined else 15
                    offer(
                        min(90, points),
                        "fragment concatenation" if joined else "buffer/data update",
                    )
            if "state" in roles and dst & roles["state"]:
                points = 22 + 18 * bool(sources) + 20 * bool(guard or select)
                points += 16 * bool(_fields(guard) & roles["state"])
                offer(points, "conditional state update" if guard or select else "state name")
        return best
