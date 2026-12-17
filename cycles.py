"""Query-local bounded cycle tracing and indexed mask comparisons on schema 7."""

import json
import re

from lex_sv import IDENT
from source_search import _check, _path_stat


# The index stores the RHS and guards, but not the assignment operator or
# the selectors on the LHS. Recover those from verified source pages only.
_PAGE = 128
_MAX_DRIVERS = 1024
_MAX_WRITES = 24
_MASK = re.compile(r"^\s*~\s*([A-Za-z_][A-Za-z0-9_$]*)\s*$")
_INDEXED = re.compile(r"\]\s*(?:<=|=(?!=))")
_FIELDS = "fid,first AS line,last AS end,name,target,detail,controls"


def _definitions(reader, name):
    return reader.facts("f.kind IN ('module','interface','program') AND f.name=?", [name], 2)


class _Scope:
    def __init__(self, reader, definition, pages):
        self.reader = reader
        self.module = definition["name"]
        self.file = definition["file"]
        self.first = definition["line"]
        self.last = definition.get("end", self.first)
        self.info = reader.db.execute("SELECT * FROM src WHERE path=?", (self.file,)).fetchone()
        self.remaining = pages
        self.pages = {}
        self.by_name = {}
        self.partial = False

    def source(self, line):
        page = (line - 1) // _PAGE
        if page not in self.pages:
            if not self.remaining:
                self.partial = True
                return ""
            start = page * _PAGE + 1
            end = min(start + _PAGE - 1, self.info["lines"])
            mid = (start + end + 1) // 2
            data = {}
            self.reader.snippet(self.file, mid, mid - start, _capture=data)
            self.pages[page] = {
                n: row[0].partition("  ")[2] for n, row in data.items() if not row[2]
            }
            self.remaining -= 1
        return self.pages[page].get(line, "")

    def _fetch(self, name=None):
        sql = "SELECT " + _FIELDS + " FROM fact INDEXED BY ix_scope WHERE scope=? AND kind='driver'"
        args = [self.module]
        budget = _MAX_DRIVERS
        if name is not None:
            sql += " AND name=?"
            args.append(name)
            budget = _MAX_WRITES
        rows = self.reader.db.execute(sql + " LIMIT ?", (*args, budget + 1)).fetchall()
        if len(rows) > budget:
            self.partial = True
            if name is None:
                return None
        result = []
        for item in rows[:budget]:
            if item["fid"] != self.info["id"] or not self.first <= item["line"] <= self.last:
                continue
            row = dict(item)
            row["controls"] = json.loads(row["controls"] or "[]")
            row["source"] = ""
            result.append(row)
        return result

    def hydrate(self, row):
        if row["end"] == row["line"] and not row["source"]:
            row["source"] = self.source(row["line"])
        if not row["source"]:
            self.partial = True
        return row

    def lookup(self, name):
        if name not in self.by_name:
            self.by_name[name] = [self.hydrate(r) for r in self._fetch(name)]
        return self.by_name[name]

    def compare(self, focus=(), seeds=()):
        """Fall back to indexed exact-name lookups for very large units."""
        from cycle_compare import analyze

        rows = self._fetch()
        complete = rows is not None
        if rows is None:
            rows = []
            keys = set()
            for name in list(dict.fromkeys(seeds))[:5]:
                rows.extend(self.lookup(name))
                keys.add(name)
            for row in list(rows):
                base = _MASK.fullmatch(row["detail"] or "")
                if base and base[1] not in keys and len(keys) < 12:
                    rows.extend(self.lookup(base[1]))
                    keys.add(base[1])
        pairs = {r["name"]: m[1] for r in rows if (m := _MASK.fullmatch(r["detail"] or ""))}
        if not pairs:
            return []
        controlled = {r["name"] for r in rows if r["controls"]}
        if not any(a in controlled and b in controlled for a, b in pairs.items()):
            return []
        # Decode a page at most once. Do not let remote source lines crowd
        # out the guard and bitmap writes when a unit is sparse.
        guard_names = set(pairs) | set(pairs.values())
        rows.sort(key=lambda row: (row["name"] not in guard_names, row["line"]))

        def ownership(item, base, comb, state):
            from invariants import propose

            propose(self, rows, item, base, comb, state)

        return analyze(
            [self.hydrate(r) for r in rows if r["detail"]],
            focus,
            allow_alias=complete,
            enrich=ownership if complete else None,
        )


def trace(reader, module, signal, depth=4, limit=12):
    """Explicit traces stay in one unambiguous definition, including selectors."""
    from cycle_walk import trace as walk

    if not all(IDENT.fullmatch(s) and len(s) < 256 for s in (module, signal)):
        raise ValueError("Supply plain module and signal base names, without selects or paths.")
    result = dict(module=module, signal=signal, steps=[], checks=[])
    defs = _definitions(reader, module)
    if len(defs) != 1:
        return dict(
            result,
            status="ambiguous" if defs else "missing",
            definitions=defs,
            next="Resolve duplicate definitions." if defs else "No definition found for " + module,
        )
    result["file"] = defs[0]["file"]
    if defs[0]["tier"] != "full":
        return dict(
            result, status="needs_full", next="Use index_focus on this module with tier=full."
        )
    scope = _Scope(reader, defs[0], 24)
    try:
        _check(_path_stat(reader.root / scope.file, reader.root), scope.info)
    except ValueError:
        return dict(result, status="stale", next="Refresh the index before tracing.")
    result.update(walk(signal, scope.lookup, depth, limit))
    points = [(s["line"], s["name"]) for s in result["steps"]]
    if points:
        checks = scope.compare(points, [signal] + [s["name"] for s in result["steps"]])
        result["checks"] = checks[:2]
        if len(checks) > 2:
            scope.partial = True
    partial = scope.partial or bool(set(result["stops"]) - {"no_local_driver"})
    result["coverage"] = dict(
        source_pages=len(scope.pages),
        partial=partial,
        scope="Single definition. Bounded driver and source sample.",
    )
    result["status"] = "found" if points else "no_local_driver"
    return result


def _containing(reader, file, line):
    # Use the existing partial outline index instead of scanning a giant file.
    rows = reader.db.execute(
        """SELECT name,kind,last FROM fact INDEXED BY ix_outline
           WHERE fid=(SELECT id FROM src WHERE path=? AND tier='full' AND lang='sv')
             AND kind IN ('module','interface','program','package','class','method','script_def','define')
             AND first<=? ORDER BY first DESC LIMIT 24""",
        (file, line),
    )
    for r in rows:
        if r["kind"] in ("module", "interface", "program") and r["last"] >= line:
            return r["name"]
    return None


def _windows(reader, result):
    # Only complete physical lines of the actual returned excerpt are anchors.
    groups = {}
    for raw in result.get("text", "").split("\n"):
        number, sep, code = raw.partition("  ")
        if not (sep and number.isdigit() and len(number) <= 9 and _INDEXED.search(code)):
            continue
        line = int(number)
        module = _containing(reader, result["file"], line)
        if module:
            groups.setdefault(module, {})[line] = code
        if len(groups) >= 3 or sum(map(len, groups.values())) >= 16:
            break
    return groups


def _peer(reader, module):
    """Sample a sibling with plain named connections in both directions."""
    db = reader.db
    source = _definitions(reader, module)
    if len(source) != 1 or source[0]["tier"] != "full":
        return None
    parents = db.execute(
        "SELECT id,scope,fid FROM fact WHERE kind='instance' AND target=? LIMIT 2",
        (module,),
    )
    for instance, parent, fid in parents:
        defs = _definitions(reader, parent)
        if len(defs) != 1 or defs[0]["tier"] != "full":
            continue
        info = db.execute("SELECT * FROM src WHERE id=?", (fid,)).fetchone()
        _check(_path_stat(reader.root / info["path"], reader.root), info)
        grouped = {}
        bindings = db.execute(
            "SELECT target,detail FROM fact WHERE kind='bind' AND owner=? LIMIT 48", (instance,)
        )
        for port, net in bindings:
            if not IDENT.fullmatch(net):
                continue
            others = db.execute(
                "SELECT site FROM wiring WHERE scope=? AND net=? LIMIT 8", (parent, net)
            )
            for (site,) in others:
                peer = db.execute(
                    "SELECT i.id,i.target,b.target,b.first FROM fact b JOIN fact i ON b.owner=i.id "
                    "WHERE b.id=? AND b.detail=? AND i.fid=? AND i.id!=? AND i.target!=?",
                    (site, net, fid, instance, module),
                ).fetchone()
                if not peer:
                    continue
                other, name, formal, line = peer

                def direction(scope, pin):
                    rows = db.execute(
                        "SELECT target FROM fact WHERE scope=? AND kind='port' AND name=? LIMIT 2",
                        (scope, pin),
                    ).fetchall()
                    return rows[0][0] if len(rows) == 1 else None

                here, there = direction(module, port), direction(name, formal)
                if {here, there} != {"input", "output"}:
                    continue
                pair = grouped.setdefault(other, {})
                pair[here] = (net, line)
                if len(pair) == 2 and pair["input"][0] != pair["output"][0]:
                    return name, dict(
                        file=info["path"],
                        parent=parent,
                        from_module=module,
                        input_net=pair["input"][0],
                        output_net=pair["output"][0],
                        lines=sorted({x[1] for x in pair.values()}),
                    )
    return None


def _focused_modules(modules, args, signals):
    """Prioritize specific module words for the smaller secondary hint budget."""
    from debug_start import STOP

    if len(modules) < 2:
        return modules
    words = re.findall(
        r"(?<![a-zA-Z0-9_$])[a-zA-Z][a-zA-Z0-9_$]*",
        args.get("symptom", "") + " " + args.get("terms", ""),
    )
    common = STOP | {
        "input",
        "output",
        "clock",
        "cycle",
        "path",
        "driver",
        "signal",
        "port",
        "assign",
        "reset",
        "valid",
        "ready",
        "after",
        "module",
        "high",
        "low",
        "unknown",
        "if",
        "as",
        "by",
        "do",
        "so",
        "up",
        "we",
        "he",
        "be",
        "ok",
        "rst",
        "clk",
        "data",
        "address",
        "status",
        "code",
        "fault",
        "bus",
        "logic",
        "core",
    }
    named = {word.lower() for word in words if len(word) > 1} - common

    def parts(name):
        name = re.sub(r"([a-z])([A-Z])", r"\1_\2", name)
        return set(re.split(r"[_$]", name.lower()))

    tokens = {m: parts(m) for m in modules}
    context = {m: set() for m in modules}
    for s in signals:
        module = s.get("module") or s.get("scope")
        if module not in context or s.get("tier") != "full":
            continue
        for identifier in IDENT.findall(s.get("detail", "") + " " + s.get("signal", "")):
            context[module].update(parts(identifier))
            context[module].add(identifier.lower())

    def unique_matches(fields):
        matches = set.union(*fields.values()) & named
        return {w for w in matches if sum(w in v for v in fields.values()) == 1}

    in_name = unique_matches(tokens)
    in_scope = unique_matches(context)
    return sorted(
        modules,
        key=lambda m: (
            m.lower() not in named,
            -len(tokens[m] & in_name),
            -len(context[m] & in_scope),
        ),
    )


def _leads(args, result):
    if args.get("module"):
        return [args["module"]]
    leads = dict.fromkeys(
        s.get("module") or s.get("scope")
        for s in result.get("signals", [])
        if s.get("tier") == "full"
    )
    names = [name for name in leads if name]
    return _focused_modules(names, args, result.get("signals", []))[:4]


def hint(reader, tool, args, result):
    """An optional cross-check must not replace the requested result."""
    if tool == "snippet":
        if result.get("clipped_lines"):
            return
        windows = _windows(reader, result)
        leads = windows
    else:
        windows = {}
        leads = _leads(args, result)
    peer = None
    if tool == "debug_start" and leads and not args.get("module") and not args.get("file"):
        peer = _peer(reader, leads[0])
        if peer and peer[0] not in leads:
            leads.append(peer[0])
        else:
            peer = None
    weak = None
    for module in leads:
        defs = _definitions(reader, module)
        if len(defs) != 1 or defs[0]["tier"] != "full":
            continue
        if args.get("file") and defs[0]["file"] != args["file"]:
            continue
        scope = _Scope(reader, defs[0], 12)
        visible = windows.get(module, {})
        seeds = [
            name for code in visible.values() for name in re.findall(r"([A-Za-z_]\w*)\s*\[", code)
        ]
        if tool == "debug_start":
            seeds = [
                lead["signal"]
                for lead in result.get("signals", [])
                if lead.get("module") == module and lead.get("signal")
            ]
        checks = scope.compare(visible, seeds)
        for check in checks:
            if visible and not any(
                n in visible and visible[n] == scope.source(n) for n in check["lines"]
            ):
                continue
            item = dict(
                check,
                module=module,
                file=scope.file,
                basis="Static candidate. Compare the index at capture with the one used at release. Verify active guards in waves.",
            )
            if peer and module == peer[0]:
                item["via_binding"] = peer[1]
            if visible:
                excerpt = {
                    int(n.split("  ", 1)[0])
                    for n in result["text"].split("\n")
                    if n.partition("  ")[0].isdigit() and "  " in n
                }
                missing = sorted(set(check["lines"]) - excerpt)
                if missing:
                    item["outside_excerpt"] = missing
            if item["kind"] == "mask_index_alias_check":
                item["basis"] = (
                    "Possible direct alias. Compare widths, signedness and active drivers "
                    "before inferring different indices."
                )
                weak = weak or item
                continue
            return item
    return weak
