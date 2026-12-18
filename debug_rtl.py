"""Rank local source evidence. No elaboration, inferred runtime values or source reads."""

from collections import Counter, defaultdict
import json
import re
from debug_clues import fields
from debug_sample import sample as _sample
from debug_words import Keywords
from lex_sv import has_xz_literal, identifiers


_HINTS = {
    "register": "reg register status addr paddr rdata prdata count csr field",
    "stall": "ready valid stall full empty busy credit pause grant block rdy vld backpressure wait throttle",
    "data": "data payload mask strobe strb byte keep pack shift align parity din dout",
    "reset": "reset rst rstn resetn clear flush init srst arst por",
    "ordering": "order sequence seq tag rid bid id reorder slot head tail pointer ptr index outstanding",
    "config": "config cfg control ctrl enable mode csr register reg select sel en",
    "xprop": "unknown poison error parity uninit",
    "unknown": "",
}
_CLOCK = re.compile(r"(?:(?:i|m|s|bus|core|sys|axi)_?)?[ahp]?(?:clk|clock)(?:_[io]|_?\d+)?$", re.I)
_ID = re.compile(r"[A-Za-z_][A-Za-z_0-9$]*")
_ACTUAL = re.compile(r"([A-Za-z_][A-Za-z_0-9$]*)(?:\[[^]]+\])*")
_SKIP = {"if", "else", "case", "default", "or", "posedge", "negedge", "begin", "end"}


def _names(text):
    return list(dict.fromkeys(n for n in identifiers(text) if n not in _SKIP))[:16]


def _short(text, limit=68):
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _other_lines(lines, selected):
    other = sorted(lines - {selected})
    if len(other) > 5:
        return other[:2] + [other[len(other) // 2]] + other[-2:]
    return other


def candidates(
    reader,
    module,
    categories,
    terms,
    limit=8,
    file="",
    topics=(),
    *,
    intent=None,
    coverage=None,
    pins=(),
    connections=False,
    preview=None,
    replica=None,
):
    """Return sampled signal clues for a module, grouped by file and signal.

    Driver detail uses <- for the direction of the indexed expression. The
    index does not store the original blocking/nonblocking operator.
    """
    if not module or limit <= 0:
        return []
    explicit = [t.lower() for t in terms[:32] if t and _ID.fullmatch(t)]
    hints = list(
        dict.fromkeys(
            explicit + [w for category in categories for w in _HINTS.get(category, "").split()]
        )
    )
    rows = (
        preview
        if preview is not None
        else _sample(reader.db, module, hints, file, topics, coverage, pins=pins, replica=replica)
    )
    unique = _unique(reader, module)
    connections = connections and unique
    vocabulary = Keywords(hints)
    ports = {(r["path"], r["name"]): r["target"] for r in rows if r["kind"] == "port"}
    links = defaultdict(dict)
    hits = {}

    def match(name):
        if name not in hits:
            hits[name] = vocabulary.first(name, local=True)
        return hits[name]

    # Connect local control and data dependencies, scoped to the same source
    # file. A repeated use at one sink should not dominate the ranking.
    drivers = {}
    writes = defaultdict(set)
    peers = defaultdict(dict)
    for r in rows:
        if connections and r["kind"] == "bind" and _ID.fullmatch(r["detail"]):
            peers[r["path"], r["detail"]].setdefault(r["name"], r["first"])
        if r["kind"] != "driver":
            continue
        writes[r["path"], r["name"]].add(r["first"])
        guards = r["controls"] or []
        if isinstance(guards, str):
            guards = json.loads(guards)
        test = " && ".join(value for kind, value in guards if kind != "event")
        event = " ".join(value for kind, value in guards if kind == "event")
        rhs, gates = _names(r["detail"]), _names(test)
        drivers[r["id"]] = (test, event, rhs, gates, replica and replica.case(guards))
        for source in rhs + gates:
            if unique and source != r["name"]:
                refs = links[r["path"], source]
                refs[r["name"]] = source in gates or refs.get(r["name"], False)

    best = {}
    for r in rows:
        path, name, kind = r["path"], r["name"], r["kind"]
        target, expr = r["target"], r["detail"]
        notes = []
        operation = 0
        related_lines = []
        if kind == "bind":
            actual = _ACTUAL.fullmatch(expr)
            if not actual:
                continue
            name = actual[1]
            detail = "{}.{}({})".format(r["name"], target, expr)
            score = 3 + (10 if match(target) else 0)
            notes.append("instance port " + target)
            if connections and name == expr and len(peers[path, name]) >= 2:
                # Two textual bindings are evidence of a shared actual only.
                # Direction and elaborated connectivity require a separate trace.
                operation = 52 if match(name) or match(target) else 12
                score += operation
                notes.insert(0, "same net at multiple instances")
                related_lines = sorted(set(peers[path, name].values()) - {r["first"]})[:5]
        elif kind == "port":
            detail = target + " " + name
            score = 1
        else:
            test, event, rhs, gates, matched_case = drivers[r["id"]]
            detail = name + " <- " + _short(expr)
            notes.append(target or "assignment")
            score = 5
            if test:
                detail += " | guard " + _short(test)
                score += 3
            if event:
                detail += " | event " + _short(event)
                score += 2
            for refs, label, weight in ((gates, "guard uses ", 7), (rhs, "RHS uses ", 6)):
                relevant = next((v for v in refs if match(v)), None)
                if relevant:
                    score += weight
                    notes.append(label + relevant)
            if "reset" in categories and any(match(n) for n in _names(event)):
                score += 8 if rhs else 15
                notes.append("matching event")
            if "xprop" in categories and has_xz_literal(expr):
                score += 28
                notes.append("X/Z literal")
            if intent:
                operation, why = intent.rank(module, name, kind, expr, test, event)
                if operation:
                    notes.insert(0, why)
                    score += operation
            if matched_case:
                notes.insert(0, "case matches requested number")
                score += 36
                operation += 36
        if not _ID.fullmatch(name) or (_CLOCK.fullmatch(name) and name.lower() not in explicit):
            continue
        key = (path, name)
        if replica and replica.matches(name):
            notes.insert(0, "numbered name matches request")
            operation += 56
            score += 56
        direction = ports.get(key, "") if unique or kind == "port" else ""
        if direction:
            notes.append(direction + " port")
            score += 5 if direction in ("output", "inout") else 1
        hit = match(name)
        if hit:
            score += 15 if hit in explicit else 11
            notes.append("name matches " + hit)
        if topics:
            if fields(name).intersection(topics):
                score += 23
            elif kind == "driver" and fields(detail).intersection(topics):
                score += 9
        if name.lower() in explicit:
            score += 14
        if preview is not None:
            notes.insert(0, "declaration preview")
        if name in pins:
            notes.insert(0, "explicit name")
            score += 64
        if not unique:
            notes.insert(0, "unresolved or duplicate definition")
        refs = links.get(key)
        if refs:
            sink = max(
                refs, key=lambda v: (bool(match(v)), refs[v], ports.get((path, v)) == "output")
            )
            notes.append(("guards " if refs[sink] else "feeds ") + sink)
            score += (7 if refs[sink] else 4) + (7 if match(sink) else 0)
        if not hit and re.search(r"(?:^|_)(?:a?s?rst|reset)n?(?:_|$)", name, re.I):
            score -= 12
        if score > best.get(key, (-100,))[0]:
            best[key] = (
                score,
                dict(
                    file=path,
                    line=r["first"],
                    module=module,
                    signal=name,
                    reason=_short(", ".join(notes) or "local port", 140),
                    detail=_short(detail, 210),
                    kind=kind,
                    **({"_operation": operation} if operation else {}),
                    **({"other_binding_lines": related_lines} if related_lines else {}),
                ),
            )

    # Collapse numbered replicas when alternative names exist.
    groups, out, overflow = Counter(), [], []
    for _, item in sorted(
        best.values(),
        key=lambda pair: (-pair[0], pair[1]["file"], pair[1]["line"], pair[1]["signal"]),
    ):
        family = re.sub(r"\d+", "#", item["signal"])
        groups[family] += 1
        (out if groups[family] <= 2 or item["signal"] in pins else overflow).append(item)
    selected = (out + overflow)[: min(limit, 40)]
    # Alternative writes are deliberately sampled. Do not combine ambiguous
    # definitions (conditional variants may even share a source path).
    if unique and any(len(lines) > 1 for lines in writes.values()):
        for item in selected:
            if item["kind"] == "driver":
                lines = _other_lines(writes[item["file"], item["signal"]], item["line"])
                if lines:
                    item["other_write_lines"] = lines
    return selected


def _unique(reader, module):
    definitions = reader.db.execute(
        "SELECT fid FROM fact INDEXED BY ix_name WHERE name=? AND "
        "kind IN ('module','interface','program') LIMIT 2",
        (module,),
    ).fetchall()
    return len(definitions) == 1


def _rhs_roles(expr):
    """A shallow ternary split. Ignore index variables when choosing a data writer."""
    if "[" in expr:
        expr = re.sub(r"\[[^\[\]]*\]", " ", expr)
    condition, mark, branches = expr.partition("?")
    if mark and "?" not in branches and ":" in branches and not any(c in expr for c in '"{}'):
        parts = [("data_candidate", branches), ("selector_candidate", condition)]
    else:
        parts = [("rhs_candidate", expr)]
    return [(role, n) for role, text in parts for n in _names(text)][:6]


def _upstream(reader, lead):
    module, name, path = lead["module"], lead["signal"], lead["file"]
    defs = reader.facts("f.name=? AND f.kind IN ('module','interface','program')", [module], 2)
    if len(defs) != 1 or defs[0]["file"] != path:
        return

    def drivers(net):
        where = "f.scope=? AND f.kind='driver' AND f.name=?"
        rows = reader.facts(where + " ORDER BY f.id", [module, net], 8, numbered=True)
        if len(rows) == 8:
            rows.extend(
                reader.facts(
                    where + " AND f.id>? ORDER BY f.id DESC", [module, net, rows[-1]["seq"]], 4
                )
            )
        return [r for r in rows if r["file"] == path]

    origins = [r for r in drivers(name) if r["line"] == lead["line"]]
    if len(origins) != 1 or not any(k == "event" for k, _ in origins[0].get("controls", ())):
        return
    for role, ref in _rhs_roles(origins[0].get("detail", "")):
        if ref == name:
            continue
        writes = drivers(ref)
        if not writes:
            continue
        row = max(
            writes, key=lambda r: (bool(_names(r.get("detail", ""))), bool(r.get("controls")))
        )
        alternatives = _other_lines({w["line"] for w in writes}, row["line"])
        yield dict(
            kind="rhs_update",
            file=row["file"],
            line=row["line"],
            scope=module,
            name=ref,
            detail=_short(row.get("detail", ""), 136),
            used_by=name,
            role=role,
            used_at=lead["line"],
            basis="Sampled local writer. Verify guard, index and cycle.",
            **({"other_write_lines": alternatives} if alternatives else {}),
        )


def upstream_updates(reader, signals):
    """At most three distinct first-hop writers, separate from trace steps."""
    shown = {(s["file"], s["line"], s["signal"]) for s in signals}
    roles, seen = set(), set()
    deferred = []
    for lead in signals[:3]:
        if lead["kind"] != "driver" or lead["tier"] != "full":
            continue
        for update in _upstream(reader, lead):
            site = update["file"], update["line"], update["name"]
            role = (lead["module"], lead["signal"], update["role"])
            if (role, site) in seen:
                continue
            seen.add((role, site))
            if site in shown:
                update.pop("detail", None)
            shown.add(site)
            # Give each role a chance, then fill remaining slots with the
            # other operands (e.g. both data branches of a ternary).
            if role in roles:
                deferred.append(update)
                continue
            roles.add(role)
            yield update
            if len(roles) >= 3:
                return
    yield from deferred[: 3 - len(roles)]
