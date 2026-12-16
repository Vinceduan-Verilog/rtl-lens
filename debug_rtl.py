"""Rank local source evidence. No elaboration, inferred runtime values or source reads."""

from collections import Counter, defaultdict
import json
import re
from debug_clues import fields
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
_SELECT = (
    "SELECT f.id,f.scope,f.kind,f.name,f.target,f.detail,f.first,f.controls,"
    "s.path,s.tier FROM fact AS f INDEXED BY {} CROSS JOIN src AS s ON s.id=f.fid "
)


def _sample(db, module, terms, file, topics):
    """Force bounded index slices. Never apply a rare file filter before LIMIT."""
    found = {}

    def fetch(index, where, args, count, order):
        sql = _SELECT.format(index) + "WHERE " + where + " ORDER BY " + order + " LIMIT ?"
        rows = db.execute(sql, (*args, count)).fetchall()
        for r in rows:
            if (
                r["scope"] == module
                and r["tier"] in ("map", "full")
                and (not file or r["path"] == file)
                and r["kind"] in ("port", "driver", "bind")
            ):
                found[r["id"]] = r
        return len(rows) == count

    # At most 224 edge samples, 208 name-prefix samples and 64 file samples.
    sliced = False
    for kind, n in (("port", 32), ("driver", 56), ("bind", 24)):
        where = "f.scope=? AND f.kind=?"
        if not fetch("ix_scope", where, (module, kind), n, "f.name ASC"):
            continue
        sliced = True
        fetch("ix_scope", where, (module, kind), n, "f.name DESC")
        if kind != "bind":
            for term in terms[:8]:
                for prefix in dict.fromkeys((term, term.upper())):
                    fetch(
                        "ix_scope",
                        where + " AND f.name>=? AND f.name<?",
                        (module, kind, prefix, prefix + "\uffff"),
                        10 if term in topics and kind == "driver" else 3,
                        "f.name ASC",
                    )
    if file and sliced:
        fid = db.execute("SELECT id FROM src WHERE path=?", (file,)).fetchone()
        if fid:
            for order in ("f.id ASC", "f.id DESC"):
                fetch("ix_file", "f.fid=?", (fid[0],), 32, order)
    return found.values()


def _names(text):
    return list(dict.fromkeys(n for n in identifiers(text) if n not in _SKIP))[:16]


def _short(text, limit=68):
    return text if len(text) <= limit else text[: limit - 3] + "..."


def candidates(reader, module, categories, terms, limit=8, file="", topics=()):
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
    rows = _sample(reader.db, module, hints, file, topics)
    ports = {(r["path"], r["name"]): r["target"] for r in rows if r["kind"] == "port"}
    links = defaultdict(dict)
    hits = {}

    def match(name):
        if name not in hits:
            words = re.sub(r"([a-z])([A-Z])", r"\1_\2", name).lower().split("_")
            hits[name] = next(
                (
                    w
                    for w in hints
                    if w == name.lower()
                    or w in words
                    or (len(w) >= 3 and any(part.endswith(w) for part in words))
                ),
                "",
            )
        return hits[name]

    # Connect local control and data dependencies, scoped to the same source
    # file. A repeated use at one sink should not dominate the ranking.
    drivers = {}
    for r in rows:
        if r["kind"] != "driver":
            continue
        guards = json.loads(r["controls"]) if r["controls"] else []
        test = " && ".join(value for kind, value in guards if kind != "event")
        event = " ".join(value for kind, value in guards if kind == "event")
        rhs, gates = _names(r["detail"]), _names(test)
        drivers[r["id"]] = (test, event, rhs, gates)
        for source in rhs + gates:
            if source != r["name"]:
                refs = links[r["path"], source]
                refs[r["name"]] = source in gates or refs.get(r["name"], False)

    best = {}
    for r in rows:
        path, name, kind = r["path"], r["name"], r["kind"]
        target, expr = r["target"], r["detail"]
        notes = []
        if kind == "bind":
            actual = _ACTUAL.fullmatch(expr)
            if not actual:
                continue
            name = actual[1]
            detail = "{}.{}({})".format(r["name"], target, expr)
            score = 3 + (10 if match(target) else 0)
            notes.append("instance port " + target)
        elif kind == "port":
            detail = target + " " + name
            score = 1
        else:
            test, event, rhs, gates = drivers[r["id"]]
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
        if not _ID.fullmatch(name) or (_CLOCK.fullmatch(name) and name.lower() not in explicit):
            continue
        key = (path, name)
        direction = ports.get(key, "")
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
        (out if groups[family] <= 2 else overflow).append(item)
    return (out + overflow)[: min(limit, 40)]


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
        return [
            r
            for r in reader.facts("f.scope=? AND f.kind='driver' AND f.name=?", [module, net], 8)
            if r["file"] == path
        ]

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
        )


def upstream_updates(reader, signals):
    """At most three distinct first-hop writers, separate from trace steps."""
    shown = {(s["file"], s["line"], s["signal"]) for s in signals}
    used = set()
    for lead in signals[:3]:
        if lead["kind"] != "driver" or lead["tier"] != "full":
            continue
        for update in _upstream(reader, lead):
            site = update["file"], update["line"], update["name"]
            role = (lead["module"], lead["signal"], update["role"])
            if role in used:
                continue
            if site in shown:
                update.pop("detail", None)
            shown.add(site)
            used.add(role)
            yield update
            if len(used) >= 3:
                return
