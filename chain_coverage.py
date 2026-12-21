"""Compare physical citations in draft text with the selected transaction only."""

import json
import re
from collections import Counter, defaultdict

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
_VISIBLE = re.compile(
    r"(?<![a-z])(?:r_?data|data|payload|visible)(?![a-z])|可见|已出现|已到达|载荷|数据|总线值",
    re.I | re.ASCII,
)
_BLOCKED = re.compile(
    r"valid\s*[=为]\s*0|ready\s*[=为]\s*0|empty\s*[=为]\s*1|等待|阻塞|背压|"
    r"未(?:握手|接纳|消费|出队|读取)|stall|block|not (?:accepted|consumed)|backpressure", re.I,
)
_LIMIT = 9007199254740991


def _mentions(draft):
    """Return each cited row with its surrounding prose or table row, never SVA code."""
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
            for n in groups[0]:
                if n <= _LIMIT:
                    result[n].append(text[index - 1])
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
            stages["wait"] = [p["line"] for p in waits]
            if path.get("not_consumed_omitted"):
                unresolved.append("omitted_waits")
            # reverse._source checks matching known data for every retained stall.
            visible = [p["line"] for p in waits if "data" in p]
            if visible:
                hints["visible_without_accept"] = visible
                if not any(_VISIBLE.search(s) and _BLOCKED.search(s)
                           for n in visible for s in mentions.get(n, ())):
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
