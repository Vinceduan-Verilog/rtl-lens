"""Evidence discovery for symptom-first debugging. Never execute a build or simulation."""

from collections import Counter
import os
import re

import debug_log
import debug_clues
import debug_literals
import debug_intent
import debug_replica
import debug_scopes
from debug_words import Keywords
from debug_lookup import facts
import debug_rtl
import lex_sv
import rtl_scan
from source_search import _check, _path_stat


# These are search priors. Claude supplies design vocabulary in terms, then
# tests alternatives against the reported code, clocks and runtime observations.
RULES = {
    "uvm_connection": (
        r"分析端口|分析连接|计分板.{0,16}(?:连接|收不到)|\banalysis[ _](?:connect\w*|port|export|imp)|\buvm\b.{0,128}\bconnect(?:ion|ed|ing)?\b",
        "connect monitor scoreboard analysis",
        "Trace the analysis port to its subscriber and check whether the monitor publishes the same transaction at the accepted edge.",
    ),
    "bus_error": (
        r"(?<![a-z])(?:slverr|decerr|bresp|rresp)(?![a-z])|错误地址|(?:read|write|bus) (?:fault|error)|读出错|写出错",
        "fault error err addr address resp slot id",
        "Match the failing response ID to the accepted request and the recorded address. Check which transfer owns the reporting slot and when its metadata was captured.",
    ),
    "register": (
        r"寄存器|读回|回读|(?:读|写)(?:地址)?\s*0x|\b(?:csr|apb|reg(?:ister)?s?|readback)\b",
        "addr paddr status rdata prdata count credits irq reg csr",
        "Map the address literal to its decoded read expression. Compare individual fields in expected and actual values, then trace their update and simultaneous events.",
    ),
    "stall": (
        r"反压|背压|卡死|卡住|挂住|超时|不响应|无响应|没(?:有)?响应|收不到|阻塞|停滞|握手|死锁|无法传输|不出数|不动|不返回|超時|不再传输|"
        r"back.?pressure|time[ -]?out|stuck|hang\b|stall|deadlock|no response|not progressing|handshake",
        "ready valid rdy vld stall credit full empty grant busy req ack outstanding fifo stream accept blocked pending",
        "Find the last accepted transfer. Check whether the producer holds its offer and payload while blocked, and whether a credit, slot or completion is returned.",
    ),
    "data": (
        r"数据|字节数(?![据组值])|丢包|丢失|丢数|少一|错包|错位|不匹配|不一致|比对|比错|校验|"
        r"mismatch|corrupt|dropped|data loss|lost |payload|scoreboard",
        "data payload keep strb mask last len count byte valid ready pop push fifo",
        "Compare the first differing accepted beat at ingress, egress and the monitor. Check beat count, byte enables and end markers before blaming the datapath.",
    ),
    "ordering": (
        r"乱序|顺序|次序|串包|重复|out.of.order|reorder|duplicate|wrong id|tag mismatch",
        "id rid bid tag seq slot head tail ptr order outstanding",
        "Track one transaction ID through allocation, completion and reuse. Check whether the scoreboard compares transactions in the protocol's ordering domain.",
    ),
    "reset": (
        r"复位|重置|上电|初始化|reset|startup|initiali[sz]",
        "reset rst rstn resetn init flush clear valid enable",
        "Compare reset assertion and release in each clock domain. Check the first valid transfer against state clearing and monitor startup.",
    ),
    "xprop": (
        r"未知态|高阻|冒[xz]|传[xz]|[xz]态|[xz]传播|[xz]值|xprop|x.prop|unknown value|(?<![a-z0-9_])[xz](?![a-z0-9_])",
        "reset rst init valid enable sel mask",
        "Locate the earliest unknown at a sampled edge. Separate uninitialized storage and competing drivers from data that was never valid.",
    ),
    "config": (
        r"配置|虚接口|工厂|config|(?:^|\W)cfg(?:$|\W)|factory|override|virtual interface|vif\b",
        "cfg config vif mode enable ctrl",
        "Pair config_db get and set by key, type, hierarchy and build order. Check the factory-selected type and the active/passive setting.",
    ),
}
STOP = set(
    "the a an at to is and on in out after before for or it my when this that from of with have does not are has no "
    "uvm_error uvm_fatal uvm_warning uvm_test_top assertion failed failure error fatal line sv svh ns ps top dut "
    "simulation test issue bug please debug source log observed expected actual missing".split()
)
IDENT = re.compile(r"[a-zA-Z_][a-zA-Z0-9_$]{0,95}")
DECLARATIONS = 4096
WINDOW = 8192
MAX_PREVIEWS = 24
READ_BUDGET = 4 * 1024 * 1024
PRODUCT = re.compile(
    r"(?<![0-9])(\d{1,20})(?:\s*(?:frames?|rows?|cols?|columns?|bytes?|bits?|帧|行|列|字节))?\s+[xX](?=\s+\d)",
    re.I,
)
CONCEPTS = (
    (r"反压|背压|back.?pressure|stalled", "ready valid stall hold"),
    (r"搬运|复制|\bp2p\b", "copy"),
    (r"转置|transpose", "transpose"),
    (r"非对齐|未对齐|unaligned|misalign", "align offset mask"),
    (r"队列|\bqueue\b", "queue count push pop"),
    (r"中断", "irq interrupt"),
    (r"终止|中止|取消|\babort", "abort cancel stop"),
    (r"任务链|整链|链式", "chain"),
    (r"完成|结束", "done complete"),
    (r"突发", "burst len"),
    (r"字节|帧间|byte[s]?\b", "byte bytes frame"),
)


def unique(values, n):
    return list(dict.fromkeys(values))[:n]


def vocabulary(symptom, terms, log, aliases=()):
    text = debug_clues.focus(symptom)
    intent = debug_intent.parse(text)
    return _ranking_terms(text, terms, log, aliases or intent.terms, intent)[:3]


def _ranking_terms(text, terms, log, aliases, intent):
    """Use the same focused vocabulary for retrieval and local scoring."""
    cleaned = PRODUCT.sub(r"\1 *", text)
    categories = [
        key
        for key, (pattern, _, _) in RULES.items()
        if re.search(pattern, cleaned, re.I | re.ASCII)
    ]
    if "read_zero" in intent.roles and "register" not in categories:
        categories.insert(0, "register")
    for role, category in (("response_order", "ordering"), ("stream_hold", "stall"),
                           ("fault_priority", "bus_error")):
        if role in intent.roles and category not in categories:
            categories.insert(0, category)
    if not categories and "boundary" in intent.roles:
        categories.append("data")
    explicit = unique([w.lower() for w in lex_sv.identifiers(terms) if IDENT.fullmatch(w)], 16)
    tokens = IDENT.findall(cleaned)
    mentioned = [v.lower() for v in tokens if len(v) > 2 and v.lower() not in STOP]
    if re.search("axi", cleaned, re.I):
        if re.search(r"写|write", cleaned, re.I):
            mentioned += ["bvalid", "bready", "wlast", "wvalid", "wready", "awvalid", "awready"]
        if re.search(r"读|read\b", cleaned, re.I | re.ASCII):
            mentioned += ["rvalid", "rready", "rlast", "arvalid", "arready"]
    for path in log["components"]:
        mentioned.extend(
            re.sub("^u_", "", p.split("[")[0]).lower() for p in path.split(".") if len(p) > 3
        )
    concepts = [
        word
        for pattern, names in CONCEPTS
        if re.search(pattern, cleaned, re.I | re.ASCII)
        for word in names.split()
    ]
    topics = debug_clues.topics(cleaned)
    roles = debug_clues.qualifiers(cleaned, topics)
    hints = unique(
        explicit + list(aliases[:12]) + topics + roles + concepts + mentioned,
        32,
    )
    words = unique(hints + [w for cat in categories for w in RULES[cat][1].split()], 64)
    return categories or ["unknown"], Keywords(hints), Keywords(words), topics, roles


def module_window(reader, row, budget):
    """Seek to one declaration, read only a bounded prefix and validate both ends."""
    path = reader.root / row["file"]
    stat = _path_stat(path, reader.root)
    _check(stat, row)
    loc = reader.db.execute(
        "SELECT line,pos FROM loc WHERE fid=? AND line<=? ORDER BY line DESC LIMIT 1",
        (row["id"], row["line"]),
    ).fetchone()
    first, pos = loc if loc else (1, 0)
    if first < 1 or first > row["line"] or pos < 0 or pos > row["size"]:
        raise ValueError("Invalid source location")
    # Refuse an unusually sparse line interval rather than reading an entire file.
    with path.open("rb") as f:
        _check(os.fstat(f.fileno()), row, stat)
        f.seek(pos)
        raw = f.read(min(WINDOW if first == row["line"] else 192 * 1024, budget))
        _check(os.fstat(f.fileno()), row, stat)
    _check(_path_stat(path, reader.root), row, stat)
    start = 0
    delta = row["line"] - first
    if delta:
        if raw.count(b"\n") < delta:
            return "", len(raw)
        # Sparse offsets are line starts. Skip large runs of short lines in C.
        lo, hi = 0, len(raw)
        while lo < hi:
            mid = (lo + hi) // 2
            count = raw.count(b"\n", lo, mid)
            if count >= delta:
                hi = mid
            else:
                delta -= count
                lo = mid + 1
                delta -= int(raw[mid] == 10)
        start = lo
    data = raw[start : start + WINDOW]
    if pos + start + len(data) < row["size"] and b"\n" in data:
        data = data[: data.rfind(b"\n") + 1]
    return data.decode("utf-8-sig", errors="replace"), len(raw)


def preview(row, text, labels, sites):
    """Get real candidate names from a units-only file, without promoting it."""
    if not text:
        return []
    tokens, lines = lex_sv.tokenize(text)
    tokens, lines = tokens[:1400], lines[:1400]
    leads = []
    # A failing property can be reported before the file has full detail.
    if "assert" in tokens and len(sites) < 12:
        current = None
        for i, w in enumerate(tokens):
            if w in ("module", "interface") and i + 1 < len(tokens):
                current = tokens[i + 1]
            if w in ("endmodule", "endinterface"):
                current = None
            if (
                current == row["name"]
                and w == "assert"
                and i >= 2
                and tokens[i - 1] == ":"
                and tokens[i - 2] in labels
            ):
                sites.append(
                    dict(
                        file=row["file"],
                        line=row["line"] + lines[i - 2] - 1,
                        kind="assertion_preview",
                        name=tokens[i - 2],
                        scope=current,
                    )
                )
                break
    # Match the indexed representation and keep guards with their assignments.
    # Nothing read here is written back to the user's index.
    for kind, scope, name, target, detail, i, _ in rtl_scan.extract(tokens, lines):
        if scope != row["name"]:
            continue
        if kind == "guard" and leads and leads[-1]["kind"] == "driver":
            leads[-1]["controls"].append((target, detail))
        if kind in ("port", "driver", "bind"):
            leads.append(
                dict(
                    id=len(leads),
                    path=row["file"],
                    first=row["line"] + lines[i] - 1,
                    name=name,
                    target=target,
                    kind=kind,
                    detail=detail[:500],
                    controls=[],
                )
            )
    return leads


def source_fact(row):
    return {
        k: row[k]
        for k in ("file", "line", "kind", "name", "scope", "target", "detail")
        if row.get(k)
    }


def report_sites(reader, log, symptom, file, scope, coverage):
    sites = []
    for location in log["locations"]:
        suffix = "/" + location["file"]
        rows = reader.db.execute(
            "SELECT path,lines FROM src WHERE lang='sv' AND "
            "(path=? OR substr(path,-length(?))=?) AND (?='' OR path=?) LIMIT 7",
            (location["file"], suffix, suffix, file, file),
        ).fetchall()
        for path, n in rows[:6]:
            if 1 <= location["line"] <= n:
                sites.append(
                    {
                        "file": path,
                        "line": location["line"],
                        "kind": "log_location",
                        "reason": "Reported location, verify build revision and source",
                        "ambiguous_basename": len(rows) > 1,
                    }
                )
    labels = unique(
        log["ids"] + [w for w in IDENT.findall(symptom) if len(w) > 2 and w.lower() not in STOP], 32
    )
    exact = []
    if labels:
        for row in facts(reader, ("report", "assertion"), 24, labels, file):
            if (scope and row["scope"] != scope) or (
                row["kind"] == "report" and log["ids"] and row["name"] not in log["ids"]
            ):
                continue
            exact.append(source_fact(row))
    if log["ids"] and not any(s["kind"] == "report" for s in exact) and not scope:
        # Compatibility with pre-0.4 databases. Sample known verification files.
        rows = facts(reader, ("class", "config_get", "connect"), 192, file=file)
        seen = set()
        for r in rows:
            if r["file"] in seen:
                continue
            seen.add(r["file"])
            if len(seen) > 12:
                break
            try:
                text, used = module_window(reader, dict(r, line=1), 65536)
                coverage["bytes_read"] += used
            except (ValueError, OSError):
                coverage["skipped"] += 1
                continue
            for ln, line in enumerate(text.split("\n"), 1):
                tag = debug_log.report_match(line, log["ids"])
                if tag:
                    exact.append(
                        {
                            "file": r["file"],
                            "line": ln,
                            "kind": "report_preview",
                            "name": tag,
                            "reason": "Sampled single line. Verify comment and surrounding context.",
                        }
                    )
                    if len(exact) >= 8:
                        break
            if len(exact) >= 8:
                break
    first = log.get("first_error", "")
    exact.sort(
        key=lambda r: (
            "[" + r["name"] + "]" not in first,
            not any(x["file"] == r["file"] and x["line"] == r["line"] for x in sites),
            log["ids"].index(r["name"]) if r["name"] in log["ids"] else 10,
        )
    )
    sites.sort(key=lambda r: os.path.basename(r["file"]) + ":" + str(r["line"]) not in first)
    # Keep exact matches even if many different includes share one basename.
    return exact[:8] + sites[:6]


def verification(reader, categories, hints, sites, file, module):
    if "config" in categories or any("config" in s.get("detail", "").lower() for s in sites):
        kinds = ("config_get", "config_set", "override")
    elif set(categories) & {"stall", "data", "ordering", "uvm_connection"} or sites:
        kinds = ("connect", "receive", "send", "start", "finish_item", "config_get", "config_set")
    else:
        return []
    pool = facts(reader, kinds, 512, file=file)
    scored = []
    for r in pool:
        if module and r["scope"] != module:
            continue
        score = 3 if hints.first(r["scope"] + " " + r["name"] + " " + r["target"]) else 0
        if r["kind"] == "connect" and (score or sites or file or module or "config" in categories):
            score += 2
        if r["kind"] == "connect" and "uvm_connection" in categories:
            score += 9
        if r["kind"] in ("config_get", "config_set") and "config" in categories:
            score += 4
        for site in sites[:6]:
            if site["file"] == r["file"]:
                score += 3
                if abs(site["line"] - r["line"]) <= 5:
                    score += 8
        if score or file or module:
            scored.append((score, r))
    scored.sort(key=lambda pair: -pair[0])
    out = []
    for _, r in scored:
        if len(out) >= 4:
            break
        site = source_fact(r)
        if site not in out:
            out.append(site)
        if r["kind"] in ("config_get", "config_set"):
            other = "config_get" if r["kind"] == "config_set" else "config_set"
            for pair in facts(reader, (other,), 2, [r["name"]], file):
                if (not module or pair["scope"] == module) and source_fact(pair) not in out:
                    out.append(source_fact(pair))
    return out[:4]


_PAIR_PORT = re.compile(r"(.+?)_(valid|vld|ready|rdy)(?:_[io])?", re.I)


def _transport_ports(sampled, intent):
    """Rank only matching response interfaces already in the bounded preview."""
    if not intent.roles.keys() & {"response_order", "stream_hold", "fault_priority"}:
        return 0
    inputs, outputs = set(), set()
    offers, takes = set(), set()
    diagnostic = False
    for net in sampled:
        if net["kind"] != "port" or net["target"] not in ("input", "output"):
            continue
        words = debug_clues.fields(net["name"])
        inbound = net["target"] == "input"
        (inputs if inbound else outputs).update(words)
        if not inbound and words & {"fault", "error", "err", "cause"}:
            diagnostic |= bool(words & {"addr", "address", "cause", "code", "detail", "resp"})
        port = _PAIR_PORT.fullmatch(net["name"])
        if port:
            if inbound and port[2].lower() in {"ready", "rdy"}:
                takes.add(port[1].lower())
            if not inbound and port[2].lower() in {"valid", "vld"}:
                offers.add(port[1].lower())
    if "fault_priority" in intent.roles:
        return 50 if {"rresp", "bresp"} <= inputs and diagnostic else 0
    # A return channel must receive data and drive backpressure. Do not pair
    # e.g. a command VALID with a separate status READY on the same module.
    rx = {"rvalid", "rlast"} <= inputs and "rready" in outputs
    pairs = offers & takes
    if rx and pairs:
        tags = {"arvalid", "arid"} <= outputs and "rid" in inputs
        response = any(debug_clues.fields(k) & {"rsp", "resp", "response", "reply", "return"}
                       for k in pairs)
        return 33 + 8 * tags + 30 * response
    return 0


def _select_units(reader, module, file, labels, hints, words, sites, coverage, pins, aliases):
    exact = [module] if module else labels
    kinds = ("module", "interface")
    pinned = facts(reader, kinds, 32, exact, file) if exact else []
    rows = [] if module else facts(reader, kinds, DECLARATIONS + 1, file=file)
    coverage["declaration_cap_hit"] = len(rows) > DECLARATIONS
    probes = {}
    if len(rows) > MAX_PREVIEWS and (pins or aliases):
        probes = debug_scopes.probe(reader.db, pins, aliases, file)
        if probes and coverage["declaration_cap_hit"]:
            # Confirm both the declaring file and type before admitting a late
            # match. A duplicate name in a different file receives no bonus.
            for fid, scope in sorted(probes, key=probes.get, reverse=True)[:12]:
                for hit in facts(reader, kinds, 8, [scope], file):
                    if hit["id"] == fid:
                        pinned.append(hit)
        coverage["scopes_from_names"] = len(probes)
    seen = set()
    ranked = []
    site_paths = {s["file"] for s in sites}
    for r in pinned + rows[:DECLARATIONS]:
        key = r["file"], r["name"], r["line"]
        if key in seen:
            continue
        seen.add(key)
        unit = r["name"]
        name = unit + " " + r["file"]
        score = (60 if unit in exact else 0) + (35 if r["file"] in site_paths else 0)
        score += probes.get((r["id"], unit), 0)
        score += 18 if hints.first(name) else 0
        # Shared project prefixes alone should not outweigh specific block names.
        fields = set(re.split("[^a-z0-9]+", unit.lower()))
        score += min(3, len(fields.intersection(hints.terms))) * 9
        score += 8 if words.first(name) else 0
        score += 5 if re.search(r"(?:^|_)top(?:_|$)", unit, re.I) else 0
        ranked.append((score, r))
    coverage["declarations_considered"] = len(ranked)
    ranked.sort(key=lambda pair: -pair[0])
    if len(ranked) <= MAX_PREVIEWS:
        return ranked
    selected = []
    families = Counter()
    deferred = []
    # Take different families before examining many replicated definitions.
    for score, r in ranked:
        family = re.sub(r"\d+", "#", r["name"])
        if families[family] >= 2 and not module and score < 35:
            deferred.append((score, r))
            continue
        families[family] += 1
        selected.append((score, r))
        if len(selected) >= MAX_PREVIEWS:
            break
    return selected + deferred[: MAX_PREVIEWS - len(selected)]


def _diverse_signals(leads, limit, pins):
    leads.sort(key=lambda pair: -pair[0])
    signals = []
    used = set()
    counts = Counter()
    deferred = []
    per_scope = Counter()
    for _, item in leads:
        k = item["file"], item["module"], item["signal"]
        family = k[:2] + (re.sub(r"\d+", "#", k[2]),)
        if k in used or (counts[family] >= 2 and k[2] not in pins):
            continue
        used.add(k)
        counts[family] += 1
        per_scope[k[:2]] += 1
        if per_scope[k[:2]] > 3 and k[2] not in pins:
            deferred.append(item)
        else:
            signals.append(item)
    return (signals + deferred)[:limit]


def _checks(categories, log, sites, symptom):
    checks = [RULES[c][2] for c in categories if c in RULES][:3]
    if log["ids"] or log["locations"]:
        checks.insert(
            0,
            "Locate the first report and inspect its guard and inputs. Compare the expected transaction with the monitor's sampling edge.",
        )
    if not checks:
        checks.append(
            "Identify the first observable divergence between expected and actual behavior. Try terms from the interface, checker or transaction."
        )
    if any(s["kind"].startswith("assertion") for s in sites):
        checks.insert(
            0,
            "Inspect the failing assertion, its clock, disable condition, antecedent and expected delay. Compare sampled cycles with the implementation.",
        )
    if any(s["kind"] == "literal" for s in sites):
        checks.insert(
            0,
            "Literal matches are sampled leads. Verify the transaction in the test and trace its active mode before choosing a block. Check widths, units and aliases.",
        )
    if re.search(r"字节|bytes?\b|偏移|offset|跨页", symptom, re.I):
        checks.append(
            "Reconstruct transfers from the actual bus width, page split, alignment and enabled lanes. Track bytes accepted versus retained on each handshake. Do not assume every beat is full."
        )
    if "register" in categories:
        checks.insert(
            0,
            "Before changing a shared flag, run signal(module,signal,readers=true,depth=1). Compare its other consumers with the reporting logic. Check coincident events and independently visible outputs. A fix for one field can break another.",
        )
    checks.append(
        "Test a competing explanation, such as a monitor sampling error, using the same transaction and cycle. Record the observation that would rule it out."
    )
    return checks


def _lead_score(item, tier, score, hints, words, categories, scoped):
    hit = words.first(item["signal"])
    related = hit or words.first(item["detail"]) or words.first(item["reason"])
    if not related and not (scoped or score >= 18 or "X/Z literal" in item["reason"]):
        return None
    points = score + (20 if hit else 0) + (18 if hints.first(item["signal"]) else 0)
    # A declaration preview can end halfway through a statement. Prefer a
    # matching interface over a generic partial driver in this tier.
    if tier != "units" and item["kind"] in ("driver", "bind"):
        points += 6
    # Surface at least one state update alongside interface matches.
    if item["kind"] == "driver" and "guard" in item["detail"]:
        points += 10
    if hit and hit in words.terms[: len(hints.terms) + 2]:
        points += 5
    if "stall" in categories and hit in ("ready", "rdy", "credit", "stall"):
        points += 5
    if tier == "full":
        points += 10
    return points


def investigate(
    reader,
    symptom,
    module="",
    file="",
    terms="",
    limit=8,
    address=None,
    length_bytes=None,
    beat_bytes=None,
):
    """Find starting points. The calling agent decides what to trace and verify."""
    if not symptom.strip() or len(symptom) > 4096:
        raise ValueError("Use a short symptom or log excerpt of at most 4096 characters.")
    if (
        file
        and not reader.db.execute(
            "SELECT 1 FROM src WHERE path=? AND lang='sv'", (file,)
        ).fetchone()
    ):
        raise ValueError("Use the exact project-relative path of an indexed HDL file.")
    log = debug_log.parse(symptom)
    focus_text = debug_clues.focus(symptom)
    intent = debug_intent.parse(focus_text)
    replica = debug_replica.parse(focus_text)
    aliases = (replica.terms if replica else []) + intent.terms
    categories, hints, words, topics, roles = _ranking_terms(focus_text, terms, log, aliases, intent)
    pins = unique([n for n in lex_sv.identifiers(terms) if IDENT.fullmatch(n)], 16)
    connections = bool(
        re.search(
            r"级间|模块间|实例间|串联|级联|(?:实例|模块|流水级).{0,12}(?:连接|互连)|"
            r"interconnect|cascad|between (?:the )?(?:two )?(?:instances|stages|modules)|"
            r"(?:instances|stages|modules).{0,80}connect",
            focus_text,
            re.I,
        )
    )
    geometry = None
    if any(v is not None for v in (address, length_bytes, beat_bytes)):
        geometry = debug_clues.geometry(address, length_bytes, beat_bytes)
    coverage = dict(
        bytes_read=0,
        skipped=0,
        modules_sampled=0,
        partial=True,
        boundary="Bounded candidates only. Unseen units, later code and unindexed files can change the diagnosis.",
    )
    from failure_sites import Candidates

    checkers = Candidates(symptom, focus_text, terms)
    sites = report_sites(reader, log, symptom, file, module, coverage)
    context = verification(reader, categories, hints, sites, file, module)
    # A file prefix is not a module scope. Never leak other scopes on a narrowed query.
    if not module:
        anchor_text = geometry["address"] + " " + symptom if geometry else symptom
        sites += debug_literals.anchors(
            reader, anchor_text, hints.terms, file, coverage, topics, checkers=checkers
        )
    # Names known from the report or the agent deserve exact lookup even if
    # the first declaration page ends before them.
    labels = unique(IDENT.findall(terms) + IDENT.findall(focus_text), 48)
    # Report IDs, exact paths and literal examples still come from the full input.
    preview_labels = unique(log["ids"] + labels + IDENT.findall(symptom), 48)
    selected = _select_units(
        reader, module, file, labels, hints, words, sites, coverage, pins, aliases
    )
    leads = []
    options = {}
    interface_files = {}
    for score, r in selected:
        tier = r["tier"]
        sampled = None
        if tier == "units":
            left = READ_BUDGET - coverage["bytes_read"]
            if left <= 0:
                if r["file"] not in options and (module or file or score >= 18):
                    options[r["file"]] = dict(file=r["file"], tier="full", bytes=r["size"])
                continue
            try:
                text, n = module_window(reader, r, left)
                coverage["bytes_read"] += n
                sampled = preview(r, text, preview_labels, sites)
                if not module and not file and not pins and not log["ids"] and not log["locations"]:
                    relevance = _transport_ports(sampled, intent)
                    if relevance >= 40:
                        interface_files[r["file"]] = max(relevance, interface_files.get(r["file"], 0))
                        score += relevance
                coverage["unit_previews"] = coverage.get("unit_previews", 0) + 1
            except (OSError, ValueError):
                coverage["skipped"] += 1
                coverage["needs_refresh"] = True
                continue
        items = debug_rtl.candidates(
            reader,
            r["name"],
            categories,
            hints.terms,
            limit=18 if topics or intent.terms else 12,
            file=r["file"],
            topics=unique(aliases + topics, 36),
            intent=intent if intent.terms else None,
            coverage=coverage,
            pins=pins,
            connections=connections,
            preview=sampled,
            replica=replica,
        )
        coverage["modules_sampled"] += 1
        relevant = False
        for pos, item in enumerate(items):
            operation = item.pop("_operation", 0)
            points = _lead_score(
                item,
                tier,
                score,
                hints,
                words,
                categories,
                module or file or operation or item["signal"] in pins,
            )
            if points is None:
                continue
            relevant = True
            points += debug_clues.score(item, topics, roles) + operation
            if item["signal"] in pins:
                points += 90
            leads.append((points - pos, dict(item, tier=tier)))
        if tier != "full" and (relevant or module or file or score >= 18):
            options[r["file"]] = dict(file=r["file"], tier="full", bytes=r["size"])
    signals = _diverse_signals(leads, limit, pins)
    if (topics or intent.terms) and not log["ids"] and not log["locations"]:
        updates = list(debug_rtl.upstream_updates(reader, signals))
        sites[3:3] = updates
    for site in sites:
        source = reader.db.execute(
            "SELECT tier,size FROM src WHERE path=?", (site["file"],)
        ).fetchone()
        if source and source["tier"] != "full":
            options[site["file"]] = dict(file=site["file"], tier="full", bytes=source["size"])
    interfaces = sorted(interface_files, key=interface_files.get, reverse=True)
    focus = unique([p for p in interfaces[:2] if p in options] +
                   [s["file"] for s in sites + signals if s["file"] in options] + list(options), 4)
    sites += context
    checks = _checks(categories, log, sites, focus_text)
    for role, instruction in (
        (
            "response_order",
            "Compare outstanding responses with slots still owned by the sink. Track one tag "
            "through issue, return, data storage and consumption. Check same-edge retirement.",
        ),
        (
            "stream_hold",
            "Check each stream separately. Compare the held payload before and after a shared "
            "source changes owner, then find the next accepted beat on the stalled stream.",
        ),
        (
            "fault_priority",
            "Verify both response handshakes, the first-fault capture guard, and the original "
            "transaction address. Sample the latched context before a later clear.",
        ),
        (
            "boundary",
            "Compare full-width address arithmetic with sliced increments. Separate packet "
            "acceptance, the stored cursor and the address handshake.",
        ),
        (
            "read_zero",
            "Compare the stored payload with its valid bit. Check the write guard, clock-domain "
            "crossing, read capture and completed bus response separately.",
        ),
        (
            "credit",
            "Trace the class or owner stored with a queue entry through completion and release. "
            "Check each occupancy counter and its arithmetic width.",
        ),
    ):
        if role in intent.roles:
            checks.insert(0, instruction)
            break
    result = dict(
        categories=categories,
        signals=signals,
        evidence=sites[:limit],
        focus_candidates=[options[k] for k in focus],
        checks=checks,
        coverage=coverage,
    )
    if log.get("first_error"):
        result["first_report_hint"] = log["first_error"]
    if checkers.items:
        final = checkers.result()
        if final:
            if coverage.get("needs_refresh"):
                final.update(needs_refresh=True, priority="tentative")
            result["final_checks"] = final
    if geometry is not None:
        result["address_check"] = geometry
    if log["components"]:
        result["component_hints"] = log["components"][:3]
    if result.get("final_checks", {}).get("sites"):
        result["next"] = (
            "Check the candidate comparison, its enable and caller arguments against the failing run. "
            "Reuse any excerpts before requesting more source."
        )
    elif signals or sites:
        result["next"] = (
            "Check the strongest lead against the first mismatch. Compare input, guard and stored value. "
            "Read missing source only if it can distinguish causes."
        )
    else:
        result["next"] = (
            "No specific evidence in this sample. Inspect overview and project_files. Retry with another module, file or design terms, or obtain the first failing comparison and its expected result."
        )
    if coverage.get("needs_refresh"):
        result["next"] = (
            "Some sampled sources are stale or unavailable. Refresh the index and check coverage before using these results."
        )
    return result
