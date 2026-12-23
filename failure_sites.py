"""Rank possible terminal checks. No source location can establish execution."""

import json
import re

import checker_path
from debug_log import parse

_TERMS = re.compile(r"[a-z][a-z0-9]+", re.ASCII)
_GENERIC = set(
    "test tests tb data expected value got error case cases svh fatal check assert "
    "sv rtl dut line scope time ns ps pre post posedge negedge iff property logic "
    "input output and the addr if else module begin end valid ready".split()
)
_CONCEPTS = (
    (r"写地址|写入地址|write (?:burst )?addr|\baw(?:addr|valid|ready)?\b", "aw awaddr"),
    (r"读地址|read (?:burst )?addr|\bar(?:addr|valid|ready)?\b", "ar araddr"),
    (r"字节(?:使能|选通|掩码)|写掩码|byte enable|strobe|wstrb", "wstrb strb strobe"),
    (r"(?:写|数据)?末拍(?:标[记志]|信号)|\bwlast\b", "wlast"),
    (r"寄存器|回读|读回|软件读|register|readback|\bapb\b", "reg register prdata status"),
    (r"(?:错误|故障)(?:记录|详情|明细|地址|位置)|(?:fault|error)[ _](?:detail|record|info|addr)",
     "record detail details info"),
    (r"调度|派发|仲裁|分发|发射次序|dispatch|schedul|arbitrat",
     "dispatch schedule scheduler sched arb arbitration arbiter issue grant winner pick priority"),
    (r"次序|顺序|乱序|先后|排序|\border(?:ing)?\b", "order ordering reorder sequence seq"),
    (r"字节数|累计字节|写入.{0,8}字节|byte count|\bbytes\b", "bytes count length"),
    (r"任务链|链式|链表|链.{0,5}(?:结束|状态|完成)|\bchain\b", "chain linked"),
    (r"状态字|状态寄存器|完成计数|status word", "status completed"),
    (r"中断|interrupt|\birq\b", "irq interrupt"),
    (r"校验和|checksum|\bcrc\b", "checksum crc"),
    (r"越界|范围外|超出范围|out of (?:bounds|range)|outside|\boob\b",
     "outside bounds range oob limit overflow"),
    (r"存储(?:器|模型)|内存|\bmemory\b", "memory mem ram"),
    (r"聚集|聚读|gather", "gather"),
    (r"队列|queue", "queue"),
    (r"超时|超時|timeout|timed out", "timeout timed"),
    (r"比对|失配|不匹配|不符|不一致|mismatch|miscompare", "mismatch compare miscompare"),
)
_RECORD_FIELDS = (
    (r"地址|\baddr(?:ess)?\b", {"addr", "address", "awaddr", "araddr"}),
    (r"字节|长度|\b(?:bytes?|length)\b", {"bytes", "byte", "nbytes", "count", "cnt", "len", "length"}),
)
_RULES = [(re.compile(p, re.IGNORECASE | re.ASCII), words.split()) for p, words in _CONCEPTS]
_DIRECTION = re.compile(r"(写|读|write|read)(?:入|出|地址| address)?\s*"
                        r"(?:越界|范围外|超限|outside|out of (?:bounds|range))", re.I)
_COMPARISON = re.compile(r"!=|==|[<>]|\b(?:want|expected|expect|got)\b", re.I)
_REFERENCE_DIFFERENCE = re.compile(
    r"\b(?:expected|reference|golden|predicted|exp|ref)(?:_[a-z0-9_]+)?\s*!==?"
    r"|!==?\s*(?:expected|reference|golden|predicted|exp|ref)(?:_[a-z0-9_]+)?\b", re.I)
_NUMBER = re.compile(
    r"(?<![\w$])(?:(?:0x|(?:\d{1,4})?'s?h)([a-f0-9_]{1,32})|(\d{1,10}))(?![\w$'])",
    re.I | re.ASCII,
)
_REFERENCE = re.compile(
    r"(?<![\w.$])([A-Za-z0-9_+@./-]{1,236}\.(?:svh?|svi|vh?))"
    r"[)'\x60\"]?[ \t]*(?:[:：,(（]|#[Ll]|[ \t]+line\s*)[ \t]*([0-9]{1,9})(?![\w])", re.ASCII
)
_REVIEW_BYTES = 768 * 1024
_REVIEW_FILES = 24

# Keep selector values attached to their roles. A stride of 5 is not channel 5.
_CALL_KEYS = {
    "channel": {"通道", "ch", "chan", "channel", "lane"},
    "slot": {"槽位", "槽号", "slot"},
    "stride": {"间隔", "间距", "步长", "stride", "step", "gap", "pitch", "spacing", "interval"},
    "expected": {"期望", "预期", "应为", "expected", "exp", "expect", "want", "wanted", "golden"},
    "addr": {"地址", "addr", "address"},
}
_CN = "零一二三四五六七八九十"
_LITERAL = re.compile(
    r"(?:([0-9]{1,4})?'([hdb])([a-f0-9][a-f0-9_]{0,31})|0x[a-f0-9][a-f0-9_]{0,31}|[0-9]{1,10})",
    re.I | re.ASCII,
)
_HINT_VALUE = rf"(?:{_LITERAL.pattern}|[{_CN}]{{1,3}})"
_CALL_HINT = re.compile(
    r"(?P<key>通道|槽位|槽号|间隔|间距|步长|期望|预期|应为|地址|"
    r"(?<![\w$])(?:channel|chan|ch|lane|slot|stride|step|gap|pitch|spacing|interval|"
    r"expected|expect|wanted|want|addr(?:ess)?|[a-z_]\w{0,63}(?=\s*[:=])))"
    r"\s*(?:(?:读回|回读)?的?(?:地址|值)|编号|号|id|addr(?:ess)?|value)?\s*"
    rf"(?:[=:：#]|应为|为|是|is\b)?\s*(?P<value>{_HINT_VALUE})(?![\w$'百千万{_CN}])"
    rf"(?P<group>\s*(?:\.{{1,3}}|[/,、~&，至到和与或–—-]|(?:and|or|to|through)\b)\s*#?\s*{_HINT_VALUE})?",
    re.I | re.ASCII,
)
_CONTROL = re.compile(r"(?:不是|并非|排除|正常对照(?:组)?[是为:：]?|\bnot)\s*$", re.I | re.ASCII)


def _literal(text):
    """Whole unsigned literals only. Never use widths, subexpressions or low bits."""
    match = _LITERAL.fullmatch(text)
    if not match:
        return
    if not match[2]:
        return int(text.replace("_", ""), 16 if text.lower().startswith("0x") else 10)
    try:
        value = int(match[3].replace("_", ""), {"d": 10, "h": 16, "b": 2}[match[2].lower()])
    except ValueError:
        return
    if not match[1] or (int(match[1]) and value.bit_length() <= int(match[1])):
        return value


def _call_key(name):
    parts = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name).lower().split("_")
    if parts[-1] in {"idx", "id", "index", "num", "no", "bytes"}:
        parts.pop()
    if parts and parts[0] in _CALL_KEYS["expected"]:
        return "expected_addr" if parts[-1] in _CALL_KEYS["addr"] else "expected"
    for key, names in _CALL_KEYS.items():
        if parts and parts[-1] in names:
            return key
    return name.lower()


def _caller_hints(focus):
    import debug_clues

    choices = {}

    def collect(match):
        prefix = match.string[max(0, match.start() - 20):match.start()]
        if _CONTROL.search(prefix) or (match["key"] == "应为" and prefix.endswith("不")):
            return " "
        text = match["value"]
        if len(text) == 1 and text in _CN:
            value = _CN.index(text)
        elif re.fullmatch("[一二三四五六七八九]?十[一二三四五六七八九]?", text):
            tens, units = text.split("十")
            value = 10 * (_CN.index(tens) if tens else 1) + (_CN.index(units) if units else 0)
        else:
            value = _literal(text)
        if match["group"] or (text == "一" and match.string[match.end():].startswith(
                ("直", "致", "样", "起", "共", "旦", "次"))):
            value = None
        key = _call_key(match["key"])
        if key == "expected" and "_" in match["key"]:
            key = match["key"].lower()  # An explicit field such as expected_count.
        elif key == "expected" and address:
            key = "expected_addr"
        choices.setdefault(key, set()).add(value)
        return " "

    # Keep line numbers and healthy controls out of weak numeric evidence too.
    focus = debug_clues.focus(re.sub(r"[(（]?正常(?:对照|的)[)）]?(?=[，,。；;]|$)", "正常", focus))
    focus = " ".join(_REFERENCE.sub(" ", focus).split())
    address = re.search(r"地址|\baddr(?:ess)?\b", focus, re.I | re.ASCII)
    rest = _CALL_HINT.sub(collect, focus, count=32)
    hints = {key: next(iter(vals)) for key, vals in choices.items()
             if len(vals) == 1 and None not in vals}
    return hints, _values(rest)


def _rank_fields(hints, arguments, nearby):
    """Direct, compatible field bindings precede weaker lexical setup hints."""
    def role(name):
        if name.lower() in hints:
            return name.lower()
        key = _call_key(name)
        if key == "expected_addr" and key not in hints:
            return "expected"
        if name.lower() in _CALL_KEYS["expected"] and "expected_addr" in hints:
            return "expected_addr"
        return key

    direct = {}
    for name, expression in arguments.items():
        key = role(name)
        if key in hints:
            value = _literal(expression)
            if value is not None:
                direct.setdefault(key, set()).add(value)
    setup = {}
    matched = sum(values == {hints[k]} for k, values in direct.items())
    if len(direct) == matched < len(hints):
        for name, expression in nearby:
            key = role(name)
            if key in hints and key not in direct and key not in setup:
                setup[key] = _literal(expression)
    consistent = all(v is None or hints[k] == v for k, v in setup.items())
    nearby_matches = sum(v is not None for v in setup.values()) if consistent else 0
    return matched, matched - len(direct) if matched else 0, nearby_matches


def _words(text):
    return set(_TERMS.findall(text.lower())) - _GENERIC


def _values(text):
    return {int(a.replace("_", ""), 16) if a else int(b)
            for a, b in _NUMBER.findall(text)[:32] if a.strip("_") or b} - {0, 1}


def _size(result):
    return len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode("utf8"))


class Candidates:
    """Use only sampled source bytes. Never open a path found in the symptom or draft."""

    def __init__(self, symptom, focus, terms="", *, review=False):
        log = parse(symptom)
        self.paths = log["locations"]
        self.report = log.get("first_error") or ""
        self.ids = set(log["ids"])
        self.words = _words(focus + " " + terms)
        self.focus = focus
        self.concepts = {w for p, ws in _RULES if p.search(focus) for w in ws}
        self.record_fields = [tokens for pattern, tokens in _RECORD_FIELDS
                              if "record" in self.concepts and re.search(pattern, focus, re.I | re.ASCII)]
        self.expectation = bool(re.search(r"预期|期望|应为|expected|want(?:ed)?\b", focus, re.I))
        direction = _DIRECTION.search(focus)
        if direction:
            self.concepts.add("write" if direction[1].lower() in ("写", "write") else "read")
        self.items = []
        self.examined = 0
        self.sources = []
        self.review = review
        self.log_lines = {}
        self.names = {}

    @property
    def active(self):
        return bool(self.paths or self.concepts or self.report or self.ids)

    possible = staticmethod(checker_path.possible)

    def collect(self, path, raw, code, literals):
        self.sources.append((path, raw, code))
        base = path.split("/")[-1]
        self.names[base] = self.names.get(base, 0) + 1
        if code is None or self.examined >= 512 or not self.possible(code):
            return
        tags = _words(path)
        locations = {p["line"] for p in self.paths if base == p["file"]}
        for item in checker_path.sites(path, raw, code, 64, locations):
            if self.examined >= 512:
                break
            self.examined += 1
            summary = " ".join(item.get(k, "") for k in ("text", "condition", "label"))
            words = set(_TERMS.findall(summary.lower()))
            common = words & self.words
            topics = words & self.concepts
            score = 3 * min(len(common), 4) + 9 * len(topics)
            if topics & {"awaddr", "araddr", "outside", "bounds", "oob", "crc"}:
                score += 8
            if item["call"] == "assert":
                score -= 2
            if "condition" in item and _COMPARISON.search(item["condition"] + " " + item["text"]):
                score += 3
                if (topics and self.expectation and "timeout" not in self.concepts
                        and _REFERENCE_DIFFERENCE.search(item["condition"])):
                    score += 6
            if literals:
                score += 2
            scope = _words(item.get("scope", ""))
            nearby = scope & (self.words | self.concepts)
            score += 4 * min(2, len(nearby)) + 2 * min(3, len(tags & (self.words | self.concepts)))
            if ("dispatch" in self.concepts and "order" in self.concepts
                    and topics & {"issue", "dispatch", "scheduler", "arbiter", "grant", "winner", "pick"}
                    and _REFERENCE_DIFFERENCE.search(item.get("condition", ""))):
                # An explicit reference choice outranks a duplicate or engine check.
                score += 18
            if self.record_fields:
                # Prefer the requested fields in a comparison over a summary status check.
                reads = " ".join(r["text"] for r in item.get("read_candidates", ()))
                context = words | scope | set(_TERMS.findall(reads.lower()))
                matched = sum(bool(context & field) for field in self.record_fields)
                if matched and context & {"err", "error", "fault", "record", "detail", "details", "info"}:
                    topics.add("record")
                    score += 20 * matched
                    if len(re.findall(r"!==?|===?", item.get("condition", ""))) > 1:
                        score += 12
                elif not matched and context & {"bitmap", "mask", "status", "summary", "flags"}:
                    score -= 16
            exact_id = item["call"].startswith(("\x60uvm_", "uvm_report_")) and any(
                '"' + tag + '"' in item["text"] for tag in self.ids
            )
            # A lexical match cannot outrank an explicit source location.
            score = max(0, min(score + 30 * exact_id, 90))
            if not self.review and item["line"] in locations:
                item["reported_basename_line"] = True
                score += 100
            stamp = self.log_lines.get((base, item["line"]))
            if stamp:
                item["report_line"] = stamp
                score += 120
            if not (common or topics or stamp or item.get("reported_basename_line")
                    or exact_id or nearby or literals):
                continue
            strong = bool(stamp or item.get("reported_basename_line") or exact_id or
                          len(topics) >= 2 or (topics and score >= 19))
            self.items.append((score, item, strong))

    def result(self, draft=None):
        if not self.items:
            return None
        ranked = sorted(self.items, key=lambda x: (-x[0], x[1]["file"], x[1]["line"]))
        score, first, strong = ranked[0]
        specific = (strong and first.get("condition") and first["gate"] != "assert_pass"
                    and not first["condition"].endswith("…")
                    and (len(ranked) == 1 or score >= ranked[1][0] + 4))
        sites = []
        for _, original, _ in ranked[:3]:
            item = original.copy()
            if self.names.get(item["file"].split("/")[-1], 0) > 1:
                item["ambiguous_basename"] = True
            sites.append(item)
        if sites[0].get("ambiguous_basename"):
            specific = False
        if first.get("scope"):
            hints, values = _caller_hints(self.focus)

            def rank(text):
                return (len(_words(text) & (self.words | self.concepts))
                        + 4 * len(_values(text) & values))

            def fields(arguments, nearby):
                return _rank_fields(hints, arguments, nearby)

            calls = checker_path.callers(self.sources, first["scope"], rank,
                                         rank_fields=fields if hints else None,
                                         declaration=(first["file"], first["task_line"]))
            if calls:
                sites[0]["callers"] = calls
        out = dict(status="static_candidates", partial=True, sites=sites,
                   priority="specific" if specific else "tentative",
                   verify="Sampled prefixes only. Check caller arguments, guard and actual "
                          "comparison after the last transfer. Report locations match basename "
                          "and line only. Static sites and possible callers do not prove execution.")
        # Decide citations before trimming. A longer diagnostic must not convert
        # a reference to the second candidate into a request for a rewrite.
        if draft is not None:
            out = annotate(out, draft)
        calls = sites[0].get("callers", [])
        witness = next((c for c in calls if c.get("defaulted")), None)
        for caller in reversed(calls):
            if caller is not witness and _size(out) > 1910:
                caller.pop("arguments", None)
                caller.pop("defaulted", None)
        if witness and _size(out) > 1910:
            out["verify"] = ("Sampled prefixes only. Check guard and arguments. Basename and line "
                             "matches and lexical callers do not prove execution.")
        while _size(out) > 1910:
            if len(sites) > 1:
                sites.pop()
                out["omitted"] = out.get("omitted", 0) + 1
            elif len(calls) > 1:
                calls.pop(0 if calls[-1] is witness else -1)
            elif witness and len(witness["text"]) > 48:
                witness["text"] = witness["text"][:47] + "…"
            elif witness and sites[0].get("read_candidates"):
                sites[0]["read_candidates"].pop(0)
            elif witness:
                witness.pop("arguments")
                witness.pop("defaulted")
                witness = None
            elif calls:
                calls.pop()
            elif sites[0].get("read_candidates"):
                sites[0].pop("read_candidates")
            else:
                return None
        return out


def _mentions(text, site):
    base = site["file"].split("/")[-1]
    for ref in _REFERENCE.finditer(text):
        path = re.sub(r"^(?:\./)+", "", ref[1])
        if path != site["file"] and path != base:
            continue
        if int(ref[2]) in (site["line"], site.get("condition_line")):
            if path == base and site.get("ambiguous_basename"):
                return "ambiguous"
            return "exact"
    if site.get("scope"):
        name = re.compile(r"(?<![\w$])" + re.escape(site["scope"]) + r"(?![\w$])", re.ASCII)
        for line in text.splitlines():
            if name.search(line) and re.search(
                r"\$(?:fatal|error)|检查器|(?:失败|报错|状态|实际)比较|比较失败|checker|mismatch",
                line, re.I
            ):
                return "scope"
    return None


def annotate(checks, draft):
    """Indicate a citation, without judging the proposed checker's correctness."""
    if not checks or not checks.get("sites"):
        return None
    sites = checks["sites"]
    text = draft[:32768].replace("\\", "/")
    refs = [_mentions(text, site) for site in sites]
    first = refs[0]
    status = "missing"
    if any(refs):
        status = "ambiguous"
        if first == "exact" and refs.count("exact") == 1:
            status = "exact"
        elif first == "scope" and refs.count("scope") == 1 and checks.get("priority") == "specific":
            status = "exact"
    return dict(checks, draft_reference=status)


def _lookup(reader, name, args):
    import debug_literals
    import debug_stimulus

    matcher = args["matcher"]
    rows = debug_literals.prefixes(reader, matcher.concepts, "", (), matcher, _REVIEW_FILES)
    left = _REVIEW_BYTES
    stale = False
    for row, _ in rows:
        if not left:
            break
        n = min(row["size"], left, debug_literals.PREFIX)
        if n <= 0:
            continue
        left -= n
        try:
            raw = debug_literals._read(reader, row, n)
        except (OSError, ValueError):
            stale = True
            continue
        matcher.collect(row["path"], raw,
                        debug_stimulus.clean(raw) if matcher.possible(raw) else None, {})
    checks = matcher.result(args["draft"]) or {}
    if stale and not checks:
        return dict(status="unavailable", needs_refresh=True, sites=[])
    if checks:
        checks["bytes_read"] = _REVIEW_BYTES - left
        if stale:
            checks.update(needs_refresh=True, priority="tentative")
            if checks.get("draft_reference") == "exact":
                checks["draft_reference"] = "ambiguous"
    return checks


def for_draft(project, draft, rows):
    """Return a small independent source sample for an answer draft, if available."""
    if not project or not (hasattr(project, "call") or hasattr(project, "db")):
        return None
    from capture_review import _marker

    sample = draft[:32768]
    matcher = Candidates("", sample, review=True)
    trusted = [r for r in (rows or ()) if r.get("line") and r.get("text") and not any(
        r.get(k) for k in ("clipped", "truncated", "unterminated", "weak_time_field")
    )]
    reports = 0
    for row in trusted[:512]:
        marker = _marker(dict(row, byte=row.get("byte")))
        if marker:
            matcher.report = marker["severity"]
            reports += 1
            match = marker.get("reported")
            if match and match not in matcher.paths:
                matcher.paths.append(match)
                matcher.log_lines[match["file"], match["line"]] = marker["line"]
            text = row["text"][:256]
            matcher.words.update(_words(text))
            matcher.concepts.update(w for p, ws in _RULES if p.search(text) for w in ws)
            if reports >= 4:
                break
    # A terminal event is a retrieval hint. It is not evidence of a failure.
    for row in trusted[-3:]:
        words = _words(row["text"][:384])
        if words & {"memory", "ram", "mem"}:
            matcher.concepts.update(("memory", "ram", "mem"))
        if words & {"apb", "prdata"}:
            matcher.concepts.update(("apb", "prdata", "status", "reg"))
        matcher.concepts.update(words & {"scoreboard"})
    if not matcher.active:
        return None
    args = {"matcher": matcher, "draft": sample}
    try:
        if hasattr(project, "call"):
            result = project.call("failure_sites", args, _lookup)
        else:
            result = _lookup(project, "failure_sites", args)
    except (ValueError, OSError):
        return None
    return result if result and ("sites" in result) else None
