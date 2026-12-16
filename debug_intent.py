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
_ACCEPT = {"ack", "fire", "accept", "accepted", "handshake", "ready", "transfer", "xfer"}
_DONE = {"done", "end", "last", "final", "complete", "finished", "returned", "stop", "eop"}
_LOAD = {"load", "reload", "preset", "init", "start", "setup", "begin", "launch", "write"}
_CLEAR = {"clear", "clr", "ack", "w1c"}
_RESET = re.compile(r"^(?:[apsh]?rst|[apsh]?reset)n?$")
_ACTION = re.compile(
    r"(?P<clear>清除|清零|清空|写一清|clear|w1c)|"
    r"(?P<load>装载|加载|重装|预置|初值|\b(?:re|pre)?load(?:ed|s|ing)?\b|preset)|"
    r"(?P<down>递减|减一|自减|decrement|count(?:s|ing)?[ -]?down)|"
    r"(?P<up>递增|加一|自增|累加|increment|increase|count(?:s|ing)?[ -]?up)"
)
_STATE_HINTS = (
    (r"启动|开始|start|launch", _LOAD),
    (r"结束|终止|最后|finish|terminal|last|stop|\bend\b", _DONE),
    (r"下降沿|falling", {"fall", "falling", "negedge"}),
    (r"上升沿|rising", {"rise", "rising", "posedge"}),
    (r"空闲|idle", {"idle"}),
    (r"超时|timeout", {"timeout", "expire", "expired"}),
    (r"出错|错误|error|fault", {"error", "err", "fault"}),
)
_OBJECTS = (
    (r"指令|instruction|retir", "instr inst insn instret minstret retire retired"),
    (r"周期|\bcycles?\b", "cycle cycles mcycle"),
    (r"字节|\bbytes?\b", "byte bytes"),
    (r"比特|位数|\bbits?\b", "bit bits"),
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
_BRACES = re.compile(r"\{([^{}]{1,256})\}")
_REDUCE = re.compile(r"[|&^~]\s*$")
_BIT_OR = re.compile(r"(?<!\|)\|(?!\|)")
_ELSE = re.compile(r"!\(\s*[^()]{1,160}\)")
_LOW = re.compile(r":\s*0\s*\]")
_DATA_ROLES = {"result", "mux", "buffer", "capture", "commit", "accumulate", "invert", "state"}


def _fields(text):
    text = text if text.islower() else _CAMEL.sub(r"\1_\2", text).lower()
    parts = set(_FIELD.findall(text))
    return parts | {p.rstrip("0123456789") for p in parts if p[-1].isdigit() and p[0].isalpha()}


def _gates(guard):
    # The scanner renders a preceding branch as !( test ) in its else.
    # Ignore simple negated groups for positive cues, without solving logic.
    return _fields(_ELSE.sub("", guard))


def _joined(expr):
    """Require two data operands. Ignore reductions and constant extensions."""
    for group in _BRACES.finditer(expr):
        if "," not in group[1] or _REDUCE.search(expr[: group.start()]):
            continue
        if sum(bool(identifiers(part)) for part in group[1].split(",")) >= 2:
            return True
    return False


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
    action = "down" if has(r"倒计|倒数") else ""
    for match in _ACTION.finditer(text):
        action = match.lastgroup
    accept = has(r"接收|握手|接受|成功交付|accept|handshake")
    if (
        timer
        or action == "down"
        or has(
            r"计数|水位|占用量|周期数|剩余(?:长度|数量|字节|位)|\b(?:counters?|counts?|occupancy|increment)\b"
        )
    ):
        roles["count"] = (_TIMER + " " if timer else "") + _COUNT
        if has(r"剩余|remaining|left\b"):
            roles["count"] = "remaining left remain " + roles["count"]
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
        timer
        or action == "clear"
        or has(r"待处理|挂起|置位|屏蔽|掩码|pending|assert|mask|acknowledge")
    ):
        roles["irq"] = _IRQ
        if not action and has(r"acknowledge"):
            action = "clear"
        if has(r"使能|屏蔽|掩码|mask|enable"):
            roles["filter"] = "mask unmasked enable en"
    if has(
        r"写掩码|字节(?:使能|选通|掩码)|写选通|\b(?:wstrb|wmask|tkeep|strobes?)\b|"
        r"(?:byte|lane)[ -]?(?:enables?|mask|strobe)|write[ -]?(?:mask|strobe)"
    ) or (has(r"字节|\bbytes?\b") and has(r"覆盖|误写|overwrit|clobber")):
        roles["mask"] = _MASK
    if has(
        r"寄存器(?:堆|组|文件)|操作数|读端口|双读|reg(?:ister)?[ -]?file|operand|read port|dual[ -]read"
    ):
        roles["read"] = _READ
    high = has(r"高半|高(?:\s*\d+\s*)?位|\b(?:upper|high) (?:\d+[ -]?)?(?:half|bits?|word)")
    low = has(r"低半|低(?:\s*\d+\s*)?位|\b(?:lower|low) (?:\d+[ -]?)?(?:half|bits?|word)")
    if high or low or has(r"写回|write[ -]?back|高低半"):
        if has(r"乘法|相乘|乘积|\b(?:mul|multipl\w*|product)\b"):
            roles["math"] = _MUL
        elif has(r"除法|商|余数|divid|quotient|remainder"):
            roles["math"] = "div divide divider quotient remainder"
        if "math" in roles or has(r"结果|result|alu"):
            roles["result"] = _RESULT
        elif has(r"读回|读出|读高|读低|选择|read|select|mux"):
            roles["result"] = "rdata read data " + _RESULT
    if has(
        r"多路选择|选择器|\b(?:mux|multiplexer)\b|(?:选择|切换)(?:输入|数据源)|(?:input|data) select"
    ):
        roles["mux"] = "sel select mux src source"
    if has(r"极性|反相|polarity|inversion|active[- ](?:low|high)"):
        roles["invert"] = "invert inv polarity inverted"
    if has(r"校验和|checksum|异或|xor\b|crc\b") and has(
        r"累加|累计|更新|寄存|accumulat|update|checksum"
    ):
        roles["accumulate"] = "acc accum checksum sum crc xor"
    fragment = has(
        r"拼接|拼合|拼成|组装|碎片|跨字|打包|fragment|concatenat|reassembl|\bpack(?:ed|ing)?\b"
    ) or (
        has(r"半字|半段|half[ -]?word|halves|合并|join")
        and has(r"取指|压缩|缓存|缓冲|fetch|compress|buffer|fragment")
    )
    residual = has(
        r"剩余字节|余下字节|未用完|unused (?:part|portion|bytes?)|leftover|remaining bytes?"
    )
    if residual:
        roles["residual"] = "remaining remain left residue leftover carry spill unused"
    if (
        fragment
        or residual
        or has(
            r"锁存|暂存|保存.{0,6}(?:数据|载荷)|缓冲寄存器|buffered|latched|skid buffer|capture.{0,8}(?:data|payload)"
        )
        or (has(r"缓存|缓冲|\bbuffer\b") and has(r"残留|上一次|过期|更新|stale|overwrite|update"))
    ):
        roles["buffer"] = ("pack packed pair " if fragment else "") + _BUFFER
        if has(r"取指|压缩指令|fetch|compressed instruction"):
            roles["fetch"] = _FETCH
    if has(r"时间戳|timestamp|time stamp"):
        roles["capture"] = "timestamp stamp time ts"
    elif has(r"快照|snapshot") and "result" not in roles:
        roles["capture"] = "snapshot snap frozen"
    if has(r"生效|影子寄存|shadow|take effect|become active") and has(
        r"寄存|暂存|更新|register|update"
    ):
        roles["commit"] = "active shadow live apply commit"
    states = set()
    if has(
        r"状态机|状态(?:跳转|转移|切换|更新|卡)|下一状态|\b(?:fsm|state machine|next state|state transition)\b"
    ):
        roles["state"] = _STATE
        for pattern, labels in _STATE_HINTS:
            if has(pattern):
                states.update(labels)
        if accept:
            states.update(_ACCEPT)
    part = "high" if high and not low else "low" if low and not high else ""
    return Intent(
        roles,
        action,
        timer,
        fragment,
        _ordinal(text) if "read" in roles else (),
        accept,
        states,
        part,
    )


class Intent:
    def __init__(self, roles, action, timer, fragment, ordinal, accept, states, part):
        self.roles = {k: frozenset(v.split()) for k, v in roles.items()}
        # Keep the first aliases of each active role in the bounded SQL prefix sample.
        first = [word for value in roles.values() for word in value.split()[:3]]
        self.terms = list(dict.fromkeys(first + " ".join(roles.values()).split()))[:24]
        self.action, self.timer, self.fragment, self.ordinal = action, timer, fragment, ordinal
        self.accept, self.states, self.part = accept, states, part
        self.data = bool(_DATA_ROLES.intersection(roles))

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
                best = min(90, points), why

        if "count" in roles or "pointer" in roles or "rotate" in roles:
            self._progress(name, dst, expr, guard, offer)
        if "irq" in roles and dst & roles["irq"]:
            gate = _gates(guard)
            src = _fields(expr)
            timer_gate = self.timer and bool(gate & _TIMERS)
            points = 18 + 14 * bool(dst & {"pend", "pending"})
            if self.action == "clear":
                if "&" in expr and (src & _CLEAR or "~" in expr):
                    offer(72 + 18 * ("|" in expr), "interrupt bit clear candidate")
                if _ZERO.fullmatch(expr) and gate & _CLEAR:
                    offer(78, "interrupt clear guard")
            elif gate and _ONE.fullmatch(expr):
                points += 28
            if "filter" in roles and "&" in expr and src & roles["filter"]:
                offer(82, "interrupt enable/mask operand")
            offer(
                points + 30 * timer_gate,
                "timer in interrupt guard" if timer_gate else "interrupt name",
            )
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

        if self.data:
            self._datapath(module, name, dst, expr, guard, event, offer)
        return best

    def _progress(self, name, dst, expr, guard, offer):
        """Separate initialization, counting and arbitration updates."""
        roles = self.roles
        select = "?" in expr
        clear = self.action == "clear"
        pointer = "pointer" in roles and any(
            w.endswith("ptr") or w in roles["pointer"] for w in dst
        )
        counts = "count" in roles or pointer
        if counts and (dst.intersection(roles.get("count", ())) or pointer):
            offer(15, "counter or pointer name")
            if clear and _ZERO.fullmatch(expr):
                gate = _gates(guard)
                reset = any(_RESET.fullmatch(w) for w in gate)
                offer(
                    90 if gate & _CLEAR else 36 if reset else 80,
                    "counter or pointer zero assignment",
                )
            if self.action == "load" and not _ZERO.fullmatch(expr):
                gate = _gates(guard)
                sources = identifiers(expr)
                load = bool(gate & _LOAD)
                feedback = any(_SUFFIX.sub("", n) == _SUFFIX.sub("", name) for n in sources)
                runtime = gate and not any(_RESET.fullmatch(w) for w in gate)
                if load or (not feedback and (select or (runtime and sources))):
                    offer(
                        42 + 34 * load + 14 * select,
                        "guarded load candidate" if load else "load candidate",
                    )
        if (counts or "rotate" in roles) and ("+" in expr or "-" in expr) and '"' not in expr:
            for operand, op in _STEP.findall(expr):
                if counts and _SUFFIX.sub("", operand) == _SUFFIX.sub("", name):
                    points = 28 + 12 * (self.action == ("down" if op == "-" else "up"))
                    if "count" in roles:
                        points += 18 * bool(dst & roles["count"])
                        points += 26 * bool(dst.intersection(roles.get("object", ())))
                        points += 18 * (self.timer and bool(dst & _TIMERS))
                    if pointer:
                        points += 18 + 22 * bool(dst.intersection(roles.get("side", ())))
                    if self.accept and _gates(guard) & _ACCEPT:
                        points += 12
                    if clear or self.action == "load" or self.fragment:
                        points //= 3
                    why = "subtraction" if op == "-" else "addition"
                    offer(
                        points,
                        why + (" with same name" if operand == name else " with related name"),
                    )
                # The next priority may follow the winner instead of the old pointer.
                if op == "+" and "rotate" in roles:
                    winner = bool(_fields(operand) & _WINNER)
                    if winner or pointer or dst & {"rr", "arb", "rotate", "robin"}:
                        points = 32 + 34 * winner + 8 * bool(dst & roles["rotate"])
                        points += 16 * bool(_fields(guard) & (_WINNER | _ACCEPT | _DONE))
                        offer(
                            points, "selected index plus offset" if winner else "arbitration step"
                        )

    def _datapath(self, module, name, dst, expr, guard, event, offer):
        roles = self.roles
        select = "?" in expr
        sources = identifiers(expr)
        src = _fields(" ".join(sources))
        sliced = bool(_SLICE.search(expr))
        if "capture" in roles and dst & roles["capture"] and sources:
            offer(44 + 20 * bool(event) + 14 * bool(guard), "captured value")
        if "commit" in roles and dst & roles["commit"] and sources:
            shadow = bool(src & roles["commit"])
            offer(26 + 36 * shadow + 18 * bool(guard), "staged register update")
        if "invert" in roles and select and ("~" in expr or "!" in expr):
            offer(56 + 26 * bool(src & roles["invert"]), "conditional inversion")
        if (
            "accumulate" in roles
            and dst & roles["accumulate"]
            and name in sources
            and ("^" in expr or "+" in expr)
        ):
            offer(56 + 24 * bool(_fields(guard) & _ACCEPT), "accumulator feedback")
        if "result" in roles:
            math = roles.get("math", frozenset())
            context = bool((_fields(module) | dst | src) & math)
            if dst & roles["result"] or context:
                extract = sliced or ">>" in expr
                if extract or (select and dst & roles["result"]):
                    points = 14 + 18 * context + 22 * select + 24 * extract + 12 * bool(event)
                    if self.part and extract and not select:
                        points += 18 * ((self.part == "low") == bool(_LOW.search(expr)))
                    offer(points, "result slice/shift" if extract else "result selection")
                if dst & math and src & math and "{" in expr:
                    offer(26, "arithmetic control names")
        if "mux" in roles and (select or (guard and sources and _fields(guard) & roles["mux"])):
            offer(32 + 24 * bool((dst | src) & roles["mux"]), "conditional selection")
        if "buffer" in roles and sources:
            held = bool(dst & roles["buffer"])
            joined = "{" in expr and _joined(expr)
            clocked = bool(_EDGE.search(event[:256]))
            shift = "<<" in expr or ">>" in expr
            if self.fragment and shift and _BIT_OR.search(expr) and len(sources) >= 2:
                offer(76 + 12 * clocked, "shift and bitwise OR")
            if "residual" in roles and (shift or any(op == "-" for _, op in _STEP.findall(expr))):
                relevant = bool(dst & roles["residual"]) or held
                offer(
                    26 + 34 * relevant + 14 * clocked,
                    "residual shift" if shift else "residual subtraction",
                )
            if held or (clocked and dst & _DATA) or (self.fragment and joined):
                points = 18 + 24 * held + 12 * clocked + 8 * bool(guard)
                if "fetch" in roles and (src | _fields(guard)) & roles["fetch"]:
                    points += 18 if held else 6
                if self.fragment and not joined and (not sliced or "{" in expr):
                    points = 15
                elif self.fragment:
                    points += 14 * sliced + 24 * joined
                    if joined and "object" in roles:
                        points += 10 * min(2, len(src & roles["object"]))
                elif self.accept and _gates(guard) & _ACCEPT:
                    points += 16
                offer(
                    points,
                    "fragment concatenation" if joined else "buffer/data update",
                )
        if "state" in roles and dst & roles["state"]:
            gate = _gates(guard)
            points = 18 + 10 * bool(sources) + 12 * bool(gate & roles["state"])
            points += 14 * select + 10 * ("&&" in guard)
            points += 22 * bool((src | gate) & self.states)
            if self.states & _DONE and any(c in expr + guard for c in "=<>"):
                points += 18
            offer(points, "conditional state update" if guard or select else "state name")
