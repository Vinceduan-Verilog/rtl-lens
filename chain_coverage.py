"""Compare physical citations in draft text with the selected transaction only."""

import json
import re
from collections import Counter, defaultdict
from itertools import groupby

import reverse_transaction as reverse
import table_review
from consumption_review import _CONFLICT, _REPORT, _SUPPORTED, _assertion, _phases, _transfer
from transaction_selfcheck import _literal

# Bare numbers, times, file:line and unqualified "line 42" may refer to RTL.
_INLINE = re.compile(
    r"(?<![\w./:$#])(?:日志(?:\s*(?:第|行号?))?|log(?:\s*lines?)?|L)(?:\s*[:：#])?\s*"
    r"([1-9]\d{0,15})(?:\s*[-~～–—至]\s*L?([1-9]\d{0,15}))?"
    r"(?!\w|\.\d|\s*(?:[fpnum]?s\b|[-~～–—至]))", re.I | re.ASCII,
)
_SOURCE_COLUMN = re.compile(
    r"(?:源|源码|来源)?文件(?:名|路径)?|(?:源)?代码|源码|路径|(?:source|rtl)?file(?:name)?|"
    r"source|path|rtl", re.I,
)
_SOURCE_BEFORE = re.compile(
    r"\.(?:s?vh?|vhdl?|py|c(?:pp)?|h(?:pp)?|rb|pl)\b[\s`*#:(：（\[]*$"
    r"|(?:源码|源文件|RTL)[\s`*#:(：（\[]*$", re.I | re.ASCII,
)
_FLAGS = re.I | re.ASCII
_DATA = r"(?:\b(?:(?:r_?)?data|payload)\b|数据|载荷|总线值)"
_PORT = r"(?:读(?:口|端|侧)|read[- ](?:port|side))"
_OBSERVED = r"(?:可见|看(?:到|见)|观测到|观察到|已(?:经)?(?:出现|到|呈现)|visible|observed|present)"
_VISIBLE = re.compile(
    rf"{_DATA}.{{0,20}}?{_OBSERVED}|{_OBSERVED}.{{0,20}}?{_DATA}|"
    rf"{_PORT}.{{0,10}}?(?:已(?:经)?有|已见|可见|看到)(?:\s*0x[0-9a-f]+|{_DATA})|"
    rf"{_DATA}.{{0,12}}?已(?:经)?在{_PORT}", _FLAGS)
_ABSENT = re.compile(
    rf"(?:未|没(?:有)?|不曾)到(?:达)?{_PORT}|{_PORT}.{{0,10}}?(?:看不到|未见|没有){_DATA}|"
    rf"{_DATA}.{{0,10}}?(?:不可见|未出现|没有出现|看不到|not (?:yet )?visible)|"
    rf"{_DATA}\s*(?:尚|还)?(?:未|没(?:有)?)到(?:达)?(?=$|[，。；、,; ]|{_PORT})|"
    rf"{_DATA}.{{0,10}}?(?:has not|had not|hasn't) (?:yet )?(?:reached|arrived)", _FLAGS)
_TAKEN = re.compile(
    r"(?:接纳|消费|出队|握手|取走|读出|弹出|\b(?:accepted|consumed|transferred|dequeued|handshake)\b)",
    _FLAGS)
_NOT_TAKEN = re.compile(
    r"(?:未|没(?:有)?|无|不)(?:发生|产生|构成|完成|被|能|被实际)?(?:有效|实际)?"
    r"(?:接纳|消费|出队|握手|取走|读出|弹出)|"
    r"(?:接纳|消费|出队|握手)(?:条件)?(?:失败|(?:未|没有|不)(?:发生|产生|完成|满足|成立))|"
    r"\b(?:not|never|no) (?:yet )?(?:accepted|consumed|transferred|dequeued|handshake)\b", _FLAGS)
_UNCERTAIN = re.compile(
    r"[?？若]|假设|可能|如果|比如|例如|预期|应为|期望|不能(?!消费|接纳|握手|出队|取走|读出|弹出)|"
    r"不代表|并非|不是|假如|"
    r"不等于|取决于|未确认|未证实|沿后|下一拍|随后|之后|才会|将会|"
    r"\b(?:if|would|might|may|expected|example|assuming|post|later|next|should)\b", _FLAGS)
_VALUE = re.compile(
    rf"(?<![\w.])((?:r_?)?(?:valid|ready|data)|payload|empty|pop|fire|数据|载荷)"
    rf"\s*(?:[=:：为是]|\bis\b)\s*({table_review._WORD})(?![\w'+\-*/]|\.\d)", _FLAGS)
_BUS_WORD = re.compile(
    rf"(?:{_PORT}|{_DATA})\s*(?:已(?:经)?)?(?:可见|看到|有|见)\s*"
    rf"(0x[0-9a-f](?:_?[0-9a-f])*)(?![\w'+\-*/]|\.\d)", _FLAGS)
_BOTH = re.compile(r"(?<![\w.])valid\s*=\s*ready\s*=\s*([01])(?![\w'+\-*/]|\.\d)", _FLAGS)
_SEMANTIC_BLOCK = {
    "valid": re.compile(r"无效|valid\s*(?:为低|未拉高|低电平)|\binvalid\b", _FLAGS),
    "ready": re.compile(r"背压|反压|未就绪|ready\s*(?:为低|未拉高|低电平)|backpressure|not ready", _FLAGS),
    "empty": re.compile(r"仍空|为空|空标志(?:置位|为高)|\bis empty\b", _FLAGS),
}
_LIMIT = 9007199254740991
_GATES = ("valid", "ready", "rvalid", "rready", "r_valid", "r_ready", "empty", "pop", "fire")
_BUS_COLUMNS = frozenset(_GATES + ("data", "rdata", "r_data", "payload"))


def _mentions(draft, *, annotate=True):
    """Use annotate=False to keep original table text for other column-aware readers."""
    text = []
    fence = None
    for line in draft.splitlines():
        mark = line.lstrip()[:3]
        if mark in ("~~~", "```"):
            if not fence or mark == fence:
                fence = None if fence else mark
            text.append("")
        else:
            text.append("" if fence else line)
    result = defaultdict(list)
    # In a file table, even L-prefixed cells can denote source locations.
    # Allow only an explicitly labelled log column to supply citations there.
    source_rows = set()
    for index, header, cells in table_review._tables("\n".join(text)):
        source = any(_SOURCE_COLUMN.fullmatch(h.replace(" ", "")) for h in header)
        if source:
            source_rows.add(index)
        if not cells or len(header) != len(cells):
            continue
        groups = [
            table_review._references(cell)
            for label, (_, cell) in zip(header, cells)
            if (not source or re.search(r"日志|log", label, re.I))
            and (table_review._LINE.fullmatch(label.replace(" ", ""))
                 or (label.lower() in table_review._CITATION and re.match(r"[Ll#第]", cell)))
        ]
        if len(groups) == 1:
            # Bind literal bus cells on this row only. A prose-only cell,
            # expected value or another log row cannot supply an actual gate.
            labels = [label.lower() for label in header]
            counts = Counter(labels)
            columns = [f"{label}={cell}" for label, (_, cell) in zip(labels, cells)
                       if not source and label in _BUS_COLUMNS and counts[label] == 1
                       and table_review._unsigned(cell) is not None]
            context = " ".join([text[index - 1], *columns]) if annotate else text[index - 1]
            for n in groups[0]:
                if n <= _LIMIT:
                    result[n].append(context)
    for index, line in enumerate(text, 1):
        if index in source_rows:
            continue
        for match in _INLINE.finditer(line):
            if (match[0][:3].lower() != "log" and match[0][0].lower() == "l"
                    and _SOURCE_BEFORE.search(line, 0, match.start())):
                continue
            first, last = int(match[1]), int(match[2] or match[1])
            if first <= last < first + 32 and last <= _LIMIT:
                for n in range(first, last + 1):
                    result[n].append(line)
    return result


def references(draft):
    """For optional reverse lookup. Never silently choose a subset of a long list."""
    refs = _mentions(draft)
    return sorted(refs) if len(refs) <= 32 else []


def _clauses(mentions):
    """Keep explanations local to one citation. A range can span unlike stages."""
    owners = defaultdict(set)
    for n, texts in mentions.items():
        for text in texts:
            owners[text].add(n)
    result = defaultdict(list)
    for text, lines in owners.items():
        refs = list(_INLINE.finditer(text))
        if len(refs) <= 1:
            for n in lines:
                result[n].append((text, lines))
            continue
        for i, ref in enumerate(refs):
            first, last = int(ref[1]), int(ref[2] or ref[1])
            if not first <= last < first + 32:
                continue
            stop = refs[i + 1].start() if i + 1 < len(refs) else len(text)
            targets = set(range(first, last + 1))
            for n in lines & targets:
                result[n].append((text[ref.end():stop], targets))
    return result


def _canonical(name):
    return re.sub(r"^r_?(?=data|valid|ready)", "", name.lower())


def _explanation(text, sample, require_gate):
    """Classify direct statements about pre-edge bus values, never FIFO ownership."""
    text = re.sub(r"\x60|\*\*", " ", text)
    if _UNCERTAIN.search(text):
        return "unexplained"
    text = _BOTH.sub(r"valid=\1 ready=\1", text)
    gates = {_canonical(k): v for k, v in sample["gates"].items()}
    blockers = {_canonical(k) for k in sample.get("blocked_by", ())}
    observed = bool(_VISIBLE.search(text))
    reason = any(pattern.search(text) for k, pattern in _SEMANTIC_BLOCK.items() if k in blockers)
    claims = set()
    words = [("data", word) for word in _BUS_WORD.findall(text)]
    for key, token in _VALUE.findall(text) + words:
        key = _canonical(key)
        if key in ("payload", "数据", "载荷"):
            key = "data"
        value = table_review._unsigned(token)
        if value is None:
            continue
        if key == "data":
            if value != int(sample["data"], 16):
                return "conflicting"
            observed = True
        elif key in gates:
            if value != gates[key]:
                return "conflicting"
            claims.add(key)
    negative = bool(_NOT_TAKEN.search(text))
    positive = bool(_TAKEN.search(_NOT_TAKEN.sub("", text)))
    if _ABSENT.search(text):
        if re.search(r"有效数据|valid (?:data|payload)", text, _FLAGS):
            return "unexplained"
        return "conflicting"
    if blockers:
        if positive and not negative and not re.search(r"等待|等候|待消费|待接纳|waiting", text, _FLAGS):
            return "conflicting"
        if observed and (reason or claims & blockers or (negative and not require_gate)):
            return ""
    else:
        if negative and not positive:
            return "conflicting"
        if positive or "fire" in claims or {"valid", "ready"} <= claims or {"pop", "empty"} <= claims:
            return ""
    return "unexplained"


def _gap(sample, lines, mentions, clauses, require_gate):
    """One precise explanation per run suffices. Never erase a contrary citation."""
    cited = sorted(lines & mentions.keys())
    stage = "wait" if sample.get("blocked_by") else "accept"
    if not cited:
        return dict(code="missing_" + stage, line=sample["line"])
    explained = False
    for n in cited:
        for text, targets in clauses.get(n, ()):
            if not targets <= lines:
                continue
            kind = _explanation(text, sample, require_gate)
            if kind == "conflicting":
                return dict(code="conflicting_" + stage, line=n)
            if not kind:
                explained = True
    if not explained:
        return dict(code="unexplained_" + stage, line=cited[0])


def _read_gates(p):
    return {key: p.get(key) for key in _GATES if key in p.fields}


def _visibility(probes, path, mentions, *, require_gate=True, contexts=None):
    """Recheck all raw waits, including those omitted by the reverse display budget."""
    if not path.get("write") or not path.get("consume") or not path.get("not_consumed"):
        return {}
    lookup = {p.line: p for p in probes}
    write = lookup.get(path["write"]["line"])
    read = lookup.get(path["consume"]["line"])
    if not write or not read or write.scope != read.scope:
        return {}
    data = write.payload("w")
    if data is None or read.payload("r") != data or read.gate != _SUPPORTED:
        return {}
    if any(p.phase == "@barrier" and write.tick <= p.tick <= read.tick for p in probes):
        return {}
    waits = [p for p in probes if write.tick < p.tick < read.tick
             and p.scope == read.scope and p.port in ("r", "?")]
    if len(waits) != len(path["not_consumed"]) + path.get("not_consumed_omitted", 0):
        return {}
    if any(p.phase != "pre" or p.port != "r" or p.gate != _CONFLICT
           or p.get("fire") == 1 or not reverse._same_clock(p, read) or p.payload("r") != data
           for p in waits):
        return {}
    # A matching pointer must not paper over an unknown or changing channel.
    points = [write, *waits, read]
    for k in ("slot", "id", "ch", "detail", "wp", "rp", "wg_next", "wg_r1", "wg_r2"):
        values = [_literal(p.fields[k]) if k == "slot" else p.get(k) for p in points if k in p.fields]
        if None in values or (k in ("slot", "id", "ch", "detail", "rp") and len(set(values)) > 1):
            return {}
    contexts = mentions if contexts is None else contexts
    clauses = _clauses(contexts)
    runs, gaps = [], []
    for gates, run in groupby(waits, _read_gates):
        lines = [p.line for p in run]
        blocked = [k for k, v in gates.items() if v == (1 if k == "empty" else 0)]
        bits = {_canonical(k): v for k, v in gates.items()}
        if not blocked or bits.get("valid") == bits.get("ready") == 1:
            return {}
        sample = dict(line=lines[0], through=lines[-1], count=len(lines),
                      data=hex(data), gates=gates, blocked_by=blocked)
        cited = next((n for n in lines if n in mentions), None)
        if cited and cited != lines[0]:
            sample["cited"] = cited
        gap = _gap(sample, set(lines), contexts, clauses, require_gate)
        if gap:
            gaps.append(gap)
        # Keep contrary citations and their actual samples even on a long trace.
        priority = 2 if not gap else 0 if gap["code"] == "conflicting_wait" else 1
        runs.append((priority, sample))
    accept = dict(line=read.line, data=hex(data), gates=_read_gates(read))
    gap = _gap(accept, {read.line}, contexts, clauses, require_gate)
    if gap:
        gaps.append(gap)
    shown = [s for _, s in sorted(runs, key=lambda item: item[0])[:4]]
    issues = sorted(gaps, key=lambda g: not g["code"].startswith("conflicting_"))[:6]
    result = dict(sample="pre", waits=sorted(shown, key=lambda s: s["line"]), accept=accept,
                  gaps=sorted(issues, key=lambda g: g["line"]),
                  scope="Matching bus bits only. A blocked sample proves neither a valid item "
                        "nor ownership. Check each run and the separate accepted edge.")
    if len(runs) > 4:
        result["omitted_waits"] = len(runs) - 4
    if len(gaps) > 6:
        result["omitted_gaps"] = len(gaps) - 6
    return result


def _related(read, other):
    for point in (read, other):
        for name in ("id", "ch", "slot"):
            if name in point.fields and _literal(point.fields[name]) is None:
                return False
    return (reverse._same_clock(read, other)
            and False not in reverse._identity(other, read, ("ch", "id")))


def _destination(rows, path, hints):
    """Return a unique same-edge post line, never promote later candidates."""
    selected = reverse._window(rows).get(path["consume"]["line"])
    if not selected:
        return
    read, probes = selected
    probes = reverse._epoch(probes, read)
    scopes = (read.scope, read.scope.rpartition(".")[0])
    posts = [p for p in probes if p.phase == "post" and p.tick == read.tick
             and reverse._near(read, p)]
    same_post = None
    if (len(posts) == 1 and posts[0].scope in scopes and _related(read, posts[0])
            and path.get("post", {}).get("line") == posts[0].line):
        same_post = posts[0].line
    later = [p for p in probes if p.tick > read.tick]
    if not later:
        return same_post

    # Never cross an intervening clock sample or skip an ambiguous destination.
    tick = [p for p in later if p.tick == later[0].tick and reverse._near(read, p)]
    if not posts and len(tick) == 1:
        p = tick[0]
        if p.scope in scopes and p.phase == "post" and _related(read, p):
            hints["later_post_candidate"] = p.line

    # These accesses can be entirely unrelated (for example, status polling).
    # Offer raw locations to inspect. Never count them as a linked stage.
    accesses = []
    counts = Counter((p.scope, p.tick) for p in later)
    boundary = next((p.tick for p in later if p.scope == read.scope
                     and p.port in ("?", "r") and p.gate != _CONFLICT), None)
    for p in later:
        if boundary is not None and p.tick >= boundary:
            break
        if not p.scope or (p.scope != read.scope and not read.scope.startswith(p.scope + ".")):
            continue
        if (p.label.upper() in {"APB", "ACCESS", "CSR", "READBACK"}
                and counts[p.scope, p.tick] == 1 and _related(read, p)
                and not _assertion(p.label, p.fields)
                and not any(_REPORT.search(str(p.fields.get(k, "")))
                            for k in ("type", "severity", "kind", "level"))
                and set(_phases(p.fields)) == {"pre"} and p.get("write") == 0
                and p.get("addr") is not None and _transfer(p.fields)[0] == _SUPPORTED):
            accesses.append(p.line)
    if accesses:
        hints["unlinked_readbacks"] = accesses[-4:]
    return same_post


def _selected(rows, path, mentions, hints, unresolved, stages):
    """Keep candidate edges separate from a uniquely selected read."""
    if not path:
        return
    if not path.get("consume"):
        for key in ("anchor_candidates", "consume_candidates"):
            if path.get(key):
                hints[key] = [p["line"] for p in path[key]]
        unresolved.append("anchor")
        return

    read = path["consume"]["line"]
    if path.get("write"):
        stages["write"] = [path["write"]["line"]]
        waits = path.get("not_consumed", [])
        if waits:
            selected = reverse._window(rows).get(read)
            # Coverage asks about visibility versus consumption. The separate
            # segment check also requires the specific gate on that edge.
            evidence = _visibility(selected[1], path, mentions, require_gate=False) if selected else {}
            visible = [p.get("cited", p["line"]) for p in evidence.get("waits", ())]
            stages["wait"] = visible or [p["line"] for p in waits]
            if evidence.get("omitted_waits") or not visible and path.get("not_consumed_omitted"):
                unresolved.append("omitted_waits")
            if visible:
                hints["visible_without_accept"] = visible
                if any(g["code"].endswith("_wait") for g in evidence["gaps"]):
                    unresolved.append("visible_without_accept")
    else:
        unresolved.append("write")

    stages["consume"] = [read]
    post = _destination(rows, path, hints)
    if post:
        stages["post"] = [post]
    else:
        unresolved.append("post")
    if path.get("partial"):
        unresolved.append("reverse_gaps")


def _claimed(args, out, mentions, hints, unresolved, stages):
    """Tool arguments are not citations. Check independent interfaces on the same row."""
    targets = set(args.get("lines", ())) | set(args.get("consume_lines", ()))
    targets.update(item["line"] for item in args.get("values", ()))
    missing = []
    for item in args.get("channels", ()):
        n, name = item["line"], item["channel"].lower()
        targets.add(n)
        if name == "default":
            continue
        label = re.compile(rf"(?<!\w){re.escape(name)}(?:_?(?:valid|ready|fire|pop|paired))?(?!\w)",
                           re.I | re.ASCII)
        if not any(label.search(line) for line in mentions.get(n, ())):
            missing.append([n, name])
    if missing:
        hints["channel_not_named"] = missing[:4]
        unresolved.append("channel_names")
    if targets - mentions.keys():
        hints["claims_not_in_draft"] = sorted(targets - mentions.keys())[:8]
        unresolved.append("line_citations")
    edges = out.get("consumption", {})
    supported = set()
    selectors = []
    for point in edges.get("edges", ()):
        if point.get("role") != "consume":
            continue
        if point["status"] == _SUPPORTED:
            supported.add(point["line"])
        elif "available_channels" in point and not point.get("channel"):
            selectors.append([point["line"], point["available_channels"]])
    if supported:
        stages["requested_accepts"] = sorted(supported)
    if selectors:
        hints["select_channels"] = selectors[:2]
    if edges and (edges.get("status") != _SUPPORTED or edges.get("partial")):
        unresolved.append("acceptance")


def review(rows, args, out):
    """Review only explicit draft citations. A mentioned line need not be correct."""
    draft = args.get("draft")
    if not draft or out.get("window", {}).get("time_unit") == "mixed":
        return {}
    path = out.get("reverse", {})
    reports = out.get("chain", {}).get("groups", {})
    if not (path or out.get("consumption") or args.get("lines") or "report" in reports
            or args.get("values")):
        return {}
    mentions = _mentions(draft)
    stages, hints, unresolved = {}, {}, []
    _selected(rows, path, mentions, hints, unresolved, stages)
    _claimed(args, out, mentions, hints, unresolved, stages)
    for name in ("report", "fatal"):
        group = reports.get(name, {})
        if group and not group.get("partial"):
            stages["window_" + name] = group["mentioned"] + group["missing"]
    if not any(k.startswith("window_") for k in stages):
        unresolved.append("checker")
    result = {}
    for name, lines in stages.items():
        result[name] = {"mentioned": [n for n in lines if n in mentions],
                        "missing": [n for n in lines if n not in mentions]}
    missing = any(s["missing"] for s in result.values())
    status = "gaps" if missing else "partial" if unresolved else "references_only"
    packet = {
        "status": status, "partial": True, "stages": result, "unresolved": unresolved,
        "hints": hints,
        "next": [
            "Cite L<n> or a log-line column in the draft. Explain visible stalls, "
            "the accepted pre edge and state change. A later post is not same-edge proof.",
            "Trace readback to the first enabled checker in RTL. Requested edges, window "
            "reports and hints do not establish ownership. Mark missing observations unknown.",
        ],
    }
    if len(json.dumps(packet)) > 2000:
        packet.update(hints={}, reduced=True)
    return packet
