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
_REST = "tail carry remaining remain left residue leftover spill unused residual"
_RESIDUAL = frozenset(_REST.split())
_PACK = "data payload shift shifted merge joined align lane pack carry tail residual"
_STRIDE = {"stride", "pitch", "step"}
_LOCATION = {"base", "addr", "address", "src", "dst", "source", "dest", "cursor", "ptr"}
_BOUNDARY = "addr address cursor page block next base offset carry step incr awaddr araddr"
_ADDR_PARTS = _LOCATION | {"block", "page", "offset", "carry"}
_QUALIFIER = {"valid", "vld", "validity", "present", "seen"}
_DIAGNOSTIC = {"error", "err", "fault", "record", "detail", "cause", "exception", "status"}
_ACCOUNT = "credit credits used free slot count occupancy balance available room"
_OWNER = {"reserved", "reservation", "owned", "owner", "owed", "busy", "pending",
          "used", "occupied", "inflight", "outstanding", "valid"}
_OFFER = {"free", "eligible", "available", "vacant", "allocatable"}
_KEEP = {"park", "parked", "save", "saved", "held", "hold", "skid", "shadow", "spill", "buf", "buffer"}
_SELECT = {"stream", "channel", "owner", "sel", "select", "mux", "ram", "bank"}
_ORDER_DST = _OWNER | _OFFER | {"ram", "reorder", "slot", "buffer"}
_HOLD_DST = _KEEP | _SELECT | _DATA
_RECORD = "record entry class kind tag queue fifo info completion meta type owner event cq"
_RELEASE = {"dequeue", "pop", "retire", "consume", "release", "return", "ack", "take"}
_CARRY = re.compile(
    r"\{\s*([a-zA-Z_][\w$]*)\s*\[[^\[\]]{1,48}:[^\[\]]{1,48}\]\s*,"
    r"\s*\(?\s*\1\s*\[[^\[\]]{1,48}:[^\[\]]{1,48}\]\s*\+(?![:=])"
)
_READ_ZERO = re.compile(
    r"(?:读(?:到|回|出|取(?=结果|值)|(?=零))|回读|返回|(?:全|均|总|都|一直)(?:为|是)?|只剩|实际)"
    r"(?:的?值|的?数据|结果|仍|却|总是|一直|全部|全|均|都|为|是|了|[:：=\s]){0,8}"
    r"(?:零|0x0+|0+)(?![\w']|\.\d|\s*个?字节)|"
    r"\b(?:reads?|reading|readback|returns?|returned|got|actual(?: value)?|all)"
    r"(?:\s+(?:out|only|back|as|all|is|are|always|data|value)){0,5}[\s:=]+"
    r"(?:zero(?:es|s)?|0x0+|0+)\b(?!\.\d|\s*(?:returns?|bytes?|bits?)\b)",
    re.ASCII,
)
_ZERO_CONTEXT = re.compile(
    r"(?P<expected>预期|期望|不得|本应|应该|不应|不能|禁止|(?<!响)应|"
    r"\b(?:expect(?:ed)?|should|must|never|not)\b)|"
    r"实际|但|却|反而|[，,。；;！!?\n]|\b(?:actual|but|instead|observed|got)\b", re.ASCII
)
_DEPENDENCY = {"dependency", "dependencies", "deps", "older", "predecessor", "pending", "blocked"}
_ISSUE = {"dispatch", "issue", "pop", "dequeue", "retire", "grant", "complete", "release"}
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
    r"(?P<clear>清除|清零|清空|写一清|\b(?:clear(?:ed|s|ing)?|w1c)\b)|"
    r"(?P<load>装载|加载|重装|预置|初值|\b(?:re|pre)?load(?:ed|s|ing)?\b|preset)|"
    r"(?P<down>递减|减一|自减|decrement|count(?:s|ing)?[ -]?down)|"
    r"(?P<up>递增|加一|自增|累加|increment|increase|count(?:s|ing)?[ -]?up)",
    re.ASCII,
)
_FAIL_BEFORE = re.compile(
    r"(?:不|未|没(?:有)?|无法|停止|漏|误|意外|重复|异常|错误地|"
    r"\b(?:never|not|cannot|(?:doesn|isn|won|can|didn|aren)['’]t|stops?|stopped|"
    r"no\s+longer|(?:fails?|failed|unable)\s+to)\b)"
    r"(?:能|会|再|自动|继续|正常|正确|被|按时|地){0,3}\s*$", re.ASCII
)
_FAIL_AFTER = re.compile(
    r"\s*(?:了|操作|功能)?(?:失败|无效|异常|不生效|错误|出错|不对|两次|多次|[2-9]次|"
    r"(?:s|ing|ed)?\s*(?:twice|failed|is (?:wrong|broken)|doesn['’]t work)\b)", re.ASCII
)
_OBSERVED = re.compile(r"(?:实际|结果|反而|却)(?:仍|却|会|是|发生|了|自动|被){0,2}\s*$")
_EXPECTED = re.compile(r"(?:预期|期望|应该|应当|本应)(?:会|是|正常|自动|被){0,2}\s*$")
_CONDITION = re.compile(r"\s*(?:之?[前后]|[时再]|期间)")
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
# Match a simple shifted operand, never a part-select in the shift amount.
_SHIFTED_PART = re.compile(
    r"(?:^|[?:(,|&{])\s*(\()?\s*[a-zA-Z_][\w$]*\s*"
    r"\[[^\[\]?]{1,64}(?<!:):(?!:)[^\[\]?]{1,64}\]\s*(?(1)\)\s*)(>>|<<)"
)
_MASK_CLEAR = re.compile(r"(?:^|[?:(|])\s*([a-zA-Z_][\w$]*)\s*(?:\[[^\[\]]{1,48}\]\s*)?&\s*~")
_OBSERVED_ZERO = re.compile(
    r"(?:实际|读到|读回|变成|变为|全为|都是|补成|得到|出现|"
    r"(?:字节|数据)(?:局部|部分|全)?为|"
    r"\b(?:actual(?: value)?|got|reads?(?: as)?|observed|returned|received|becomes?|turns? into)\b)"
    r"[\s:=：为是值到]*(?:0x0+|0+|零|zeros?)(?![a-z0-9_']|\.\d|\s*(?:bytes?\b|个?字节))",
    re.ASCII,
)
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


def _observed(pattern, text):
    """A later observation supersedes a preceding expectation in the same clause."""
    for m in pattern.finditer(text):
        if m[0].startswith(("实际", "actual", "observed", "got")):
            return True
        context = list(_ZERO_CONTEXT.finditer(text[max(0, m.start() - 80) : m.start()]))
        if not context or not context[-1]["expected"]:
            return True
    return False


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
        re.ASCII,
    )
    if not matches:
        return ()
    value = "".join(matches[-1])
    for i, label in enumerate(("first", "second", "third", "fourth")):
        if value == label or value[0] in ("一二三四"[i], "abcd"[i], str(i + 1)):
            return (str(i + 1), "abcd"[i], label)
    return ()


def _action(text):
    """Prefer the failing update over setup or a later incidental action."""
    best, action = -2, ""
    for match in _ACTION.finditer(text):
        before = text[max(0, match.start() - 24) : match.start()]
        after = text[match.end() : match.end() + 24]
        if _OBSERVED.search(before):
            return match.lastgroup
        if _EXPECTED.search(before):
            score = -1
        elif _FAIL_BEFORE.search(before) or _FAIL_AFTER.match(after):
            score = 1
        else:
            score = -1 if _CONDITION.match(after) else 0
        if score > best:
            best, action = score, match.lastgroup
    return action


def _transaction_roles(roles, text, has):
    """Require context and symptom together. Constants remain report anchors only."""
    # A delayed receiver, interleaved streams and simultaneous fault reports
    # require different evidence. Avoid matching ordinary stalls or telemetry.
    response = has(r"回包|读响应|读返回|返回数据|读请求|读命令|\b(?:response|responses|read|reads|returns?)\b")
    corrupted = has(
        r"混入|串入|夹杂|覆盖|串[包流路]|错[序位]|重复|旧数据|丢[失数包]|少(?:了)?[一二两三\d]|"
        r"不匹配|不一致|不对|破坏|\b(?:corrupt\w*|stale|lost|missing|duplica\w*|mismatch|overwri\w*|wrong)\b"
    )
    stalled = has(r"反压|背压|暂停|阻塞|停顿|恢复|停了|解除|\b(?:back.?pressure|stall\w*|blocked|resume\w*|held)\b")
    if response and corrupted and has(
        r"乱序|先到|先回|后发|多笔|下一笔|下一条|复用|提前释放|槽位|"
        r"\b(?:out.of.order|reorder\w*|reus\w*|outstanding|slots?|next (?:request|burst|read))\b"
    ):
        roles["response_order"] = "reserved slot free reorder replay retire owed available owner credit outstanding"
        read = has(r"读|读取|\b(?:ar|arid|rlast|rvalid|rid|read\w*)\b")
        write = has(r"写|\b(?:aw|bid|bvalid|writ\w*)\b")
        if read != write:
            roles["return_direction"] = "rd read rid rlast ar" if read else "wr write bid bresp aw"
    if stalled and corrupted and has(
        r"交错|交替|切换|[双两多二12]路|多流|双流|跨流|"
        r"\b(?:interleav\w*|switch\w*|alternat\w*|streams|channels|shared|dual)\b"
    ):
        roles["stream_hold"] = "parked hold saved data payload stream replay mux buffer ready valid stalled"
    if (
        has(r"同时|同拍|同一?周期|并发|一起|冲突|优先|\b(?:concurrent\w*|simultaneous\w*|same (?:cycle|edge)|priority|collid\w*)\b")
        and has(r"读|读取|\b(?:rresp|read\w*)\b") and has(r"写|\b(?:bresp|writ\w*)\b")
        and has(r"错误响应|报错|读错|写错|故障|异常码|错误码|首错|诊断|"
                r"\b(?:faults?|errors?|slverr|decerr|rresp|bresp)\b")
        and has(r"记录|留下|状态|首[个错]|诊断|[错误]码|地址|优先|\b(?:first|record\w*|latche\w*|address|code|priority)\b")
    ):
        roles["fault_priority"] = "fault error cause resp code addr status first rresp bresp"
    if has(r"地址|游标|(?<![a-z])(?:[arw]*addr(?:ess)?|cursor)\b") and (
        has(r"回绕|回卷|折返|进位|跨页|过页|越页|页尾|跨\s*\d+\s*k|wrap|carry|page boundary")
        or (
            has(r"[读写]地址|(?:read|write) addr|a[wr]addr\b")
            and has(
                r"(?:落在|落到|跳到|本应|预期|期望|实际|expected|instead of)"
                r"(?:为|是|值|地址|[:：= ]){0,6}0x[0-9a-f]+"
            )
            and len(set(re.findall(r"0x[0-9a-f]+", text))) >= 2
            and not has(r"寄存器|回读|读回|\b(?:register|csr|readback)\b")
        )
    ):
        roles["boundary"] = _BOUNDARY
    report = has(
        r"寄存器|状态字|读回|回读|读到|读出|\bread data\b|(?:错误|故障|异常)(?:详情|信息|码|记录|状态)|"
        r"\b(?:registers?|csr|readback|(?:fault|error|exception)[ -](?:record|detail|code|status)s?)\b"
    )
    if report and _observed(_READ_ZERO, text):
        roles["read_zero"] = "valid vld record rdata prdata data status entry register"
        if has(r"错误|故障|异常|error|fault|exception"):
            roles["diagnostic"] = "fault err error detail cause"
    accounting = has(r"信用|额度|配额|可用(?:数量|槽|空间)|credit|capacity|quota|free slots?")
    drained = has(
        r"出队|归还|取走|释放|取空|排空|弹出|收回|回收|"
        r"\b(?:drain|popp?|retir|consum|releas|dequeue|return)\w*|read(?:ing)? all"
    )
    deficit = accounting and has(r"异常|不足|不对|错误|偏[高低大小]|错位|少一|wrong|underflow")
    if deficit or (accounting and drained) or (
        drained and has(r"队列|queue|fifo") and has(r"期望|实际|读回|回读|错|expected|readback|mismatch")
    ):
        roles["credit"] = _ACCOUNT
        roles["entry"] = _RECORD


def parse(symptom):
    """Resolve bilingual cues once per request. Weak qualifiers need a context."""
    text = symptom[:4096].lower()
    roles = {}

    def has(pattern):
        # HDL words can touch a Chinese verb without a separating space.
        return bool(re.search(pattern, text, re.ASCII))

    _transaction_roles(roles, text, has)

    timer = has(r"定时器|定时中断|计时|看门狗|倒数|\b(?:timer|watchdog|countdown|prescaler)\b")
    action = _action(text) or ("down" if has(r"倒计|倒数") else "")
    accept = has(r"接收|握手|接受|成功交付|accept|handshake")
    if (
        timer
        or action == "down"
        or has(
            r"计数|水位|占用量|(?:周期|字节|报文|包|拍)数(?![据组值])|"
            r"剩余(?:长度|数量|字节|位)|\b(?:counters?|counts?|occupancy|increment)\b"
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
        r"寄存器(?:堆|组|文件)|操作数|读端口|双读|第[一二三四1234](?:个|路|组)?读|"
        r"reg(?:ister)?[ -]?file|operand|read port|dual[ -]read"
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
        r"剩余(?:数据|字节)|余下(?:数据|字节)|未用完|unused (?:part|portion|bytes?)|"
        r"leftover|(?:remaining|residual) (?:data|bytes?)"
    )
    # A plain address, an expected zero or a successful completion alone
    # does not identify a data alignment problem.
    # "No missing bytes" and "read 0 bytes" describe quantities, not a zeroed lane.
    loss_text = re.sub(
        r"\b(?:no|without) (?:missing|lost|dropped|zeroed) bytes?\b|"
        r"\b(?:no )?bytes? (?:are |were )?not (?:lost|missing|dropped|zeroed)\b|"
        r"(?:没有|未|并未)(?:丢失|丢了|丢掉)(?:字节|数据)",
        "",
        text,
        flags=re.ASCII,
    )
    missing = re.search(
        r"丢失?了?(?:部分|[一二两三四五六七八九十几多\d]{1,8}个?)?(?:字节|数据)|"
        r"(?:字节|数据).{0,6}(?:丢失|缺失|变零|丢了)|"
        r"\b(?:missing|lost|dropped|zeroed) bytes?\b|"
        r"\bbytes? (?:(?:is|are) )?(?:lost|missing|dropped|zeroed|zeros?)\b",
        loss_text,
        re.ASCII,
    )
    payload = has(r"字节|数据|载荷|\b(?:bytes?|data|payload|lanes?)\b")
    unaligned = has(r"非对齐|未对齐|不对齐|unaligned|misalign")
    packing = (
        missing
        or (payload and has(r"字节|局部|部分|移位|打包|拼接|分片|"
                            r"\b(?:bytes?|lanes?|shift\w*|pack\w*|slice\w*)\b")
            and _observed(_OBSERVED_ZERO, text))
        or (unaligned and (payload or has(r"搬运|写入|读出|拷贝|\b(?:copy|transfer|write|read)\b")))
    )
    if (
        residual
        and not missing
        and has(
            r"计数|递减|倒数|减一|水位|\b(?:counters?|counts?|countdown|decrement\w*|occupancy)\b"
        )
    ):
        # An explicit count update is stronger evidence than the word "remaining".
        residual = False
        if not has(r"错位|数据错误|变零|补零|corrupt|mismatch|zeroed"):
            packing = False
    if packing or residual or (fragment and has(r"移位|切片|shift|slice")):
        roles["packing"] = _PACK
    if residual:
        roles["residual"] = _REST
    if (
        not packing
        and has(r"转置|步长|跨页|跨行|transpose|stride|pitch|page boundary")
        and has(r"错位|偏移|错误|不符|期望|地址推进|mismatch|wrong|offset|expected|address update")
    ):
        roles["address"] = "addr stride base pitch src dst address cursor row column"
    if has(r"提交|入队|派发|队列|enqueue|submit|submission|dispatch|\bqueue[ds]?\b") and has(
        r"超时|卡死|卡住|不再|停滞|前驱|依赖|timeout|timed out|stuck|stall|deadlock|dependenc"
    ):
        roles["dependency"] = "queue pending dispatch issue release older blocked deps predecessor"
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
        if ("boundary" in roles or "read_zero" in roles or "credit" in roles) and '"' not in expr:
            self._transaction(dst, expr, guard, event, offer)
        if roles.keys() & {"response_order", "stream_hold", "fault_priority"} and '"' not in expr:
            self._transport(dst, expr, guard, event, offer)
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
        if "packing" in roles and '"' not in expr:
            self._packing(dst, expr, offer)
        if "address" in roles and "+" in expr and '"' not in expr:
            operands = _fields(" ".join(identifiers(expr)))
            step = _STEP.search(expr)
            if (dst | operands) & _LOCATION and step and step[2] == "+":
                stride = bool(operands & _STRIDE)
                # Carrying a different cursor over a row or block boundary
                # deserves a closer look than simple counter feedback.
                boundary = bool(_gates(guard) & _DONE)
                changed = _SUFFIX.sub("", step[1]) != _SUFFIX.sub("", name)
                offer(
                    24 + 32 * stride + 14 * boundary + 12 * changed + 8 * bool(event),
                    "address plus stride candidate" if stride else "address step candidate",
                )
        if (
            "dependency" in roles
            and guard
            and "~" in expr
            and '"' not in expr
            and name in _MASK_CLEAR.findall(expr)
        ):
            gate = _gates(guard)
            dependency = bool(dst & _DEPENDENCY)
            if dependency or gate & _ISSUE:
                offer(
                    42 + 22 * dependency + 18 * bool(gate & _ISSUE) + 8 * bool(event),
                    "guarded mask clear on same name",
                )
        return best

    def _transport(self, dst, expr, guard, event, offer):
        """Prefer state transitions relevant to an observed failure, never the literal symptom alone."""
        order = "response_order" in self.roles and not _ORDER_DST.isdisjoint(dst)
        hold = "stream_hold" in self.roles and not _HOLD_DST.isdisjoint(dst)
        priority = "fault_priority" in self.roles and event and not _DIAGNOSTIC.isdisjoint(dst)
        if not (order or hold or priority):
            return
        src = _fields(expr)
        gates = _fields(guard)
        if order:
            side = self.roles.get("return_direction", frozenset())
            direction = 20 if side & (dst | src) else -14 if side else 0
            if dst & _OFFER and src & _OWNER:
                offer(55 + 15 * ("~" in expr or "!" in expr) + direction,
                      "availability from outstanding or ownership state")
            if event and dst & _OWNER and gates & (_RELEASE | _DONE | {"fire", "accepted"}):
                offer(45 + 10 * bool(gates & _RELEASE) + direction, "ownership update on return or retirement")
            if event and dst & {"ram", "reorder", "slot", "buffer"} and src & (_DATA | {"rid", "tag"}):
                offer(42 + direction, "response data or identity stored for later consumption")
        if hold:
            if event and dst & _KEEP and (dst | src) & _DATA and gates:
                offer(65 + 13 * bool((gates | src) & _SELECT), "guarded payload retention across stalls")
            if "?" in expr and dst & _DATA and src & _KEEP:
                offer(68, "live and retained payload selection")
            if event and dst & _SELECT and src & _SELECT and gates:
                offer(44, "selected stream or shared read owner")
        if priority:
            read = (src | gates) & {"read", "rd", "rerr", "rresp", "rfault", "ar", "r"}
            write = (src | gates) & {"write", "wr", "werr", "bresp", "bfault", "aw", "b"}
            if (read or write) and gates & (_DIAGNOSTIC | {"rerr", "werr", "rfault", "bfault"}):
                context = bool(dst & {"addr", "address", "resp", "code", "cause"} and not dst & _QUALIFIER)
                offer(31 + 25 * bool(read and write) + 29 * context,
                      "conditional fault capture and response ownership")

    def _transaction(self, dst, expr, guard, event, offer):
        roles = self.roles
        src = _fields(expr)
        if "boundary" in roles and (
            (dst | src) & _ADDR_PARTS
            or any(w.endswith("addr") for w in dst | src)
        ):
            if "+" in expr and _CARRY.search(expr):
                offer(90, "incremented slice under unchanged high bits; check carry")
            elif _SLICE.search(expr) and re.search(r"\]\s*\+(?![:=])", expr):
                offer(55, "address slice arithmetic; check width")
            elif (dst | src) & _LOCATION and (("+" in expr) or (event and guard and src)):
                offer(38, "address step or capture")
        if "read_zero" in roles:
            diagnostic = "diagnostic" in roles
            valid = bool(dst & _QUALIFIER)
            if valid and event and guard and not _ZERO.fullmatch(expr):
                points = 42 + 12 * bool(_INDEX.search(expr))
                points += 24 * bool(dst & _DIAGNOSTIC) * diagnostic
                points += 16 * bool(src & {"irq", "intr", "mask", "enable", "en"})
                offer(points, "guarded eligibility update; compare with payload capture")
            if dst & roles["read_zero"] and (src or "?" in expr):
                select = "?" in expr or _fields(guard) & _QUALIFIER
                if select or (event and _INDEX.search(expr)):
                    offer(38 + 20 * bool(select), "readback selection or capture")
        if "credit" in roles:
            gate = _gates(guard)
            if dst & roles["credit"]:
                if "-" in expr and gate & _RELEASE:
                    offer(60 + 14 * bool(_INDEX.search(guard)), "guarded resource release")
                elif "-" in expr or "+" in expr:
                    offer(34, "occupancy or availability arithmetic")
            if dst & roles["entry"] and event and guard and src & roles["entry"]:
                packed = "{" in expr and _joined(expr)
                points = 30 + 26 * packed + 18 * bool(_INDEX.search(expr))
                points += 18 * bool(gate & (_DONE | _ACCEPT | _RELEASE))
                offer(points, "guarded entry metadata; verify owner at release")

    @staticmethod
    def _packing(dst, expr, offer):
        """Prefer explicit operations on data over unrelated shifts and counters."""
        if not any(op in expr for op in (">>", "<<", "{", "-")):
            return
        sources = identifiers(expr)
        if not sources:
            return
        src = _fields(" ".join(sources))
        payload = bool((dst | src) & _DATA)
        residual = bool(dst & _RESIDUAL)
        shift = ">>" in expr or "<<" in expr
        if shift:
            part = _SHIFTED_PART.search(expr)
            # A nested shift may scale the count, e.g. data >> (n[3:0] << 3).
            # Only attribute a part-select to the first shifted operand.
            if part and ">>" not in expr[: part.start()] and "<<" not in expr[: part.start()]:
                direction = "right" if part[2] == ">>" else "left"
                offer(
                    64 + 14 * payload + 12 * residual,
                    f"part-select before {direction} shift, check source width",
                )
            if _BIT_OR.search(expr) and len(sources) >= 2:
                offer(54 + 16 * payload, "shift and bitwise OR")
            elif payload or residual:
                offer(32 + 16 * payload + 14 * residual, "data shift candidate")
        elif "{" in expr and _joined(expr):
            offer(42 + 20 * payload + 12 * residual, "fragment concatenation")
        elif residual and any(op == "-" for _, op in _STEP.findall(expr)):
            offer(24 + 24 * bool(dst & {"bytes", "byte", "count", "cnt"}), "residual subtraction")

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
