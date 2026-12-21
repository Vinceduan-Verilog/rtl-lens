"""Read-port samples, kept separate from predicted synchronizer and NBA states."""

import re
from collections import Counter, defaultdict
from decimal import Decimal

import chain_coverage as coverage
import draft_bits
import reverse_transaction as rev
import table_review as table
from consumption_review import _CONFLICT, _SUPPORTED
from reset_barrier import provisional_ticks

_FLAGS = re.I | re.ASCII
_SYNC = re.compile(r"(?:[wr]g_[rw]\d{1,2}|(?:\w{1,32}_)?(?:sync|gray)(?:_?(?:ff|q|[rw]))?_?\d{1,2})",
                   _FLAGS)
_ASSIGN = re.compile(
    rf"(?<![\w.$])({table._NAME})\s*(?:=|为|是|:|：|\bis\b)\s*({table._WORD})"
    r"(?![\w']|\.\d|\s*[-+*/%&^<>=|\\]|[→~～×])", _FLAGS,
)
_UNCERTAIN = re.compile(
    r"未必|不(?:是|为|等于|能|会|应)|并非|没有|若|否定|误写|误以为|修正|假定|而非|例如|"
    r"反例|示例|举例|设想|或|误判|上个|前个|上拍|前拍|上一|前一[拍沿]|下(?:一|个)|随后|之后|稍后|才会|待核|待查|"
    r"原本|改为|→|->|!=|≠|≈|假使|假如|即便|即使|仅当|只有|需要|必须|才[能可]|不排除|"
    r"\b(?:not(?! (?:consumed|accepted|dequeued)\b)|no|may|might|previous|next|afterwards|"
    r"could|would|example|instead)\b",
    _FLAGS,
)
_PHASE = re.compile(r"沿前|沿后|更新前|更新后|\b(?:pre|post)(?:[-_ ]?nba)?\b", _FLAGS)
_TAKEN = re.compile(
    r"(?:[该此本][沿拍])?(?:(?:已(?:经)?|(?P<no>(?:尚|仍)?未|没有))(?:被)?(?:消费|接纳|握手|出队)"
    r"|(?P<not>not )?(?:consumed|accepted|dequeued))", _FLAGS,
)
_NOT_YET = re.compile(r"尚未(?=(?:被)?(?:消费|接纳|握手|出队))")
_END = re.compile(r"[。；;]")
_LIMIT = 6


def _fields(point):
    """Restrict diagnostics to monitor fields. Never synthesize the next pointer."""
    names = list(coverage._GATES) + ["rp"]
    names.extend(sorted(k for k in point.fields if _SYNC.fullmatch(k))[:4])
    result = {}
    for name in names:
        value = point.get(name)
        if value is not None and (name not in coverage._GATES or value in (0, 1)):
            result[name] = value if value <= coverage._LIMIT else hex(value)
    return result


def timeline(probes, write, read):
    """Called only after visibility has checked the path, controls, payload and reset."""
    end = next(p for p in probes if p.line == read)
    begins = next(p.tick for p in probes if p.line == write)
    reads = []
    posts = defaultdict(list)
    for p in probes:
        if not begins < p.tick <= end.tick or p.scope != end.scope or not rev._same_clock(p, end):
            continue
        if p.phase == "post":
            posts[p.tick].append(p)
        elif p.port == "r":
            reads.append(p)
    if (not reads or reads[-1] is not end or len({p.tick for p in reads}) != len(reads)
            or any(p.gate != _CONFLICT for p in reads[:-1]) or end.gate != _SUPPORTED):
        return {}
    # Avoid implying that a long hole in the displayed timeline is one clock.
    selected = reads if len(reads) <= _LIMIT else [reads[0], *reads[1 - _LIMIT:]]
    result = dict(
        clock=end.clock, unit=end.unit, edges=[], omitted=len(reads) - len(selected),
        scope="Sampled read port only. Pre gates decide acceptance. Post requires a separate "
              "same-time sample. The next pre sample cannot establish NBA time or adjacency.",
    )
    for p in selected:
        entry = dict(line=p.line, time=p.row["time"], pre=_fields(p), accepted=p is end)
        after = posts[p.tick]
        if len(after) == 1:
            post = after[0]
            values = _fields(post)
            if values and post.line > p.line and rev._direction(post.label.upper(), post.fields)[0] == "r":
                entry.update(post_line=post.line, post=values)
        result["edges"].append(entry)
    return result


def _contexts(draft):
    """Keep citations local; never pair an assignment with a range or a source location."""
    # Preserve the source/log column rules used to check visibility.
    allowed = defaultdict(set)
    for n, texts in coverage._mentions(draft, annotate=False).items():
        for text in texts:
            allowed[text].add(n)
    lines = draft.splitlines()
    tabular = {}
    for index, header, cells in table._tables(draft):
        # Do not present expected values or unbound phase columns as observations.
        if (not cells or len(cells) != len(header)
                or any((table._IGNORE.search(h) and h.strip() not in
                        ("阻塞条件", "等待条件", "阻挡条件", "阻塞原因", "实际阻塞条件"))
                       or table._NEGATED.search(h)
                       or coverage._SOURCE_COLUMN.fullmatch(h.replace(" ", ""))
                       or _PHASE.search(h) for h in header)):
            tabular[index] = ""
        else:
            tabular[index] = "，".join(cell for _, cell in cells)
    for index, line in draft_bits._lines(draft):
        valid = allowed.get(lines[index - 1])
        if not valid or line.count("\x60") % 2:
            continue
        if index in tabular:
            line = tabular[index]
        elif line.startswith("|") and line.endswith("|"):
            line = "，".join(cell for _, cell in table._cells(line))
        line = line.replace("**", " ").replace("\x60", " ")
        matches = list(coverage._INLINE.finditer(line))
        if not matches:
            if len(valid) == 1:
                yield index, next(iter(valid)), line
            continue
        for i, ref in enumerate(matches):
            if ref[2] or int(ref[1]) not in valid:
                continue
            start = matches[i - 1].end() if i else 0
            prefix = _END.split(line[start:ref.start()])[-1]
            if _UNCERTAIN.search(prefix) or table._IGNORE.search(prefix) or _PHASE.search(prefix):
                continue
            stop = matches[i + 1].start() if i + 1 < len(matches) else len(line)
            yield index, int(ref[1]), line[ref.end():stop]


def _claims(draft):
    for index, ref, text in _contexts(draft):
        if table._IGNORE.search(_NOT_YET.sub("未", text)) or table._NEGATED.search(text):
            continue
        # Bind explicit pre/post phrases only within the cited statement.
        phase = None
        for part in re.split(r"[,，；;]", text.split("。", 1)[0]):
            if _UNCERTAIN.search(part):
                break
            phases = {"pre" if m[0].lower().startswith("pre") or m[0].endswith("前") else "post"
                      for m in _PHASE.finditer(part)}
            if len(phases) > 1:
                break
            if phases:
                phase = next(iter(phases))
            taken = _TAKEN.fullmatch(part.strip(" :：."))
            if taken:
                yield index, ref, phase, "accepted", int(not any(taken.groups()))
            for m in _ASSIGN.finditer(part):
                if _SYNC.fullmatch(m[1]) or m[1] in coverage._GATES or m[1] == "rp":
                    yield index, ref, phase, m[1], table._unsigned(m[2])


def _observations(samples, refs):
    # Usually just one or two ticks are cited. Still account for every sibling
    # at that time, including duplicates at equivalent decimal timestamps.
    indices = Counter(r["line"] for r in samples if rev._line(r.get("line")))
    times = [(r, Decimal(r["time"])) for r in samples if rev._line(r.get("line"))
             and isinstance(r.get("time"), str) and rev._DECIMAL.fullmatch(r["time"])]
    wanted = {t for r, t in times if r.get("line") in refs}
    barriers = set(provisional_ticks(samples))
    counts = Counter()
    candidates = []
    for row, tick in times:
        if tick not in wanted:
            continue
        p = rev._parse(row) if indices.get(row.get("line")) == 1 else None
        if not p or p.phase == "@barrier":
            barriers.add(tick)
        elif p.phase in ("pre", "post"):
            key = (tick, p.scope, p.clock, p.phase)
            counts[key] += 1
            if p.line in refs and rev._direction(p.label.upper(), p.fields)[0] == "r":
                candidates.append((key, p))
    return {p.line: p for key, p in candidates if p.tick not in barriers and counts[key] == 1}


def _actual(p, name):
    if name != "accepted":
        value = p.get(name)
        if name not in coverage._GATES or value in (0, 1):
            return value
    elif p.gate == _SUPPORTED:
        return 1
    elif p.gate == _CONFLICT:
        bits = {coverage._canonical(k): v for k, v in coverage._read_gates(p).items()}
        # Do not settle contradictions inside the monitor on the author's behalf.
        if bits.get("fire") != 1 and not bits.get("valid") == bits.get("ready") == 1:
            return 0
    return None


def review(draft, samples):
    """Compare direct assignments against single, unambiguous read-side samples."""
    if not draft or not samples or not re.search(
            r"wg_r|rg_w|sync|gray|empty|valid|ready|消费|接纳|握手|出队|"
            r"\b(?:rp|pop|fire|consumed|accepted|dequeued)\b", draft, _FLAGS):
        return {}
    claims = list(_claims(draft))
    if not claims:
        return {}
    observed = _observations(samples, {claim[1] for claim in claims})
    checked = conflicts = 0
    issues = []
    for index, ref, phase, name, value in claims:
        p = observed.get(ref)
        if value is None or not p or phase and phase != p.phase:
            continue
        actual = _actual(p, name)
        if actual is None:
            continue
        checked += 1
        if value == actual:
            continue
        conflicts += 1
        if len(issues) < _LIMIT:
            issues.append(dict(kind="cdc_edge", field=name, phase=p.phase, line=index,
                               log_lines=[ref], claimed=str(value), actual=str(actual)))
    status = "consistent_on_checked_claims" if checked else "inconclusive"
    return dict(status="contradicted" if conflicts else status, partial=True,
                checked=checked, unchecked=len(claims) - checked, conflicts=conflicts,
                issues=issues, omitted_issues=conflicts - len(issues))
