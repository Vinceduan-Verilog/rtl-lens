"""Read-only status-code and predicate evidence on bounded schema 7 index slices."""

import json
import re

from cycles import _Scope, _containing, _definitions, _leads
from fault_logic import describe
from lex_sv import IDENT, identifiers, tokenize
from source_search import _check, _path_stat


# Discovery uses names to choose a few groups. Only actual indexed driver facts
# supply branch conditions. An explicit query has no naming requirement.
_ALARM = re.compile(
    r"(?:^|_)(?:error|err|fault|alarm|exception|fail(?:ure)?|cause|syndrome|trap|"
    r"panic|reason|violation|status|code|diag|irq|abort|bad|overflow|underflow)(?:_|$)",
    re.I,
)
_CODE = re.compile(r"(?:^|_)(?:cause|code|reason|syndrome|kind|type|id)(?:_|$)", re.I)
_SYMPTOM = re.compile(
    r"error|err\b|fault|alarm|exception|fail|mismatch|wrong|unexpected|status|overflow|"
    r"underflow|interrupt|panic|trap|abort|violation|_code\b|异常|报错|出错|错误|失败|故障|置位|溢出|告警|中断",
    re.I,
)
_MAX_HINT = 2300


class _Drivers:
    """Keep optional inspection bounded even in a unit with millions of drivers."""

    def __init__(self, reader, definition):
        self.scope = _Scope(reader, definition, 16)
        self.cache = {}
        self.measure = False
        self.omitted = set()
        self.end_token = "end" + definition["kind"]

    def lookup(self, name):
        if name not in self.cache:
            # The index already has the rendered expression and controls. An
            # explicit cycle walk can recover the original operator and selects.
            self.cache[name] = self.scope._fetch(name)
        return self.cache[name]

    def constant(self, name):
        s = self.scope
        hits = s.reader.db.execute(
            "SELECT fid, first, last, detail FROM fact INDEXED BY ix_scope "
            "WHERE scope=? AND kind='localparam' AND name=? LIMIT 2",
            (s.module, name),
        ).fetchall()
        if len(hits) == 1:
            fid, line, end, value = hits[0]
            if fid == s.info["id"] and s.first <= line <= end <= s.last:
                conflict = s.reader.db.execute(
                    "SELECT 1 FROM fact INDEXED BY ix_scope WHERE scope=? "
                    "AND kind IN ('driver','port','parameter') AND name=? LIMIT 1",
                    (s.module, name),
                ).fetchone()
                if conflict:
                    self.omitted.add("shadowed_constant")
                    return None
                result = dict(line=line, value=value)
                if self.measure:
                    self._constant_width(name, line, result)
                return result

    def _constant_width(self, name, line, result):
        from fault_width import local_width

        parts = []
        for n in range(line, max(self.scope.first - 1, line - 8), -1):
            text = self.scope.source(n)
            if not text or (n != line and ";" in text):
                return
            parts.insert(0, text)
            if re.search(r"\blocalparam\b", text):
                source = "\n".join(parts)
                bits = local_width(name, source)
                if bits and 0 < bits <= 4096:
                    result["bits"] = bits
                elif tokenize(text)[0][:3] == ["localparam", name, "="]:
                    result["untyped"] = True
                return

    def _destination(self, name):
        from fault_width import port_width

        s = self.scope
        rows = s.reader.db.execute(
            "SELECT fid,first,target FROM fact INDEXED BY ix_scope "
            "WHERE scope=? AND kind='port' AND name=? LIMIT 2",
            (s.module, name),
        ).fetchall()
        if len(rows) == 1:
            fid, line, direction = rows[0]
            if fid == s.info["id"] and s.first <= line <= s.last and direction == "output":
                source = s.source(line)
                bits = port_width(name, source, line)
                if bits and tokenize(source)[0][-1:] == [name]:
                    # An unpacked dimension can start on the following line.
                    after = tokenize(s.source(line + 1))[0]
                    if not after or after[0] not in {",", ")"}:
                        return None
                if bits and 0 < bits <= 4096:
                    return dict(bits=bits, line=line)

    def describe(self, name, observed=None, limit=8):
        rows = self.lookup(name)
        self.omitted.clear()
        if rows and self.end_token not in tokenize(self.scope.source(self.scope.last))[0]:
            self.omitted.add("unit_end_unverified")
        destination = None
        if observed is not None and rows:
            from fault_width import whole_write

            self.measure = True
            destination = self._destination(name)
            rows = [
                dict(
                    row,
                    output_bits=destination and destination["bits"],
                    whole=whole_write(name, row, self.scope.source(row["line"])),
                )
                for row in rows
            ]
        result = describe(name, rows, self._support, self.constant, observed, limit)
        if destination:
            result["destination"] = destination
        if self.scope.partial:
            self.omitted.add("scope_sample")
        if self.omitted:
            result["partial"] = True
            result.setdefault("stops", []).extend(sorted(self.omitted))
        return result

    def _support(self, name):
        rows = self.lookup(name)
        if len(rows) == 1 and rows[0]["target"] == "assign":
            # Schema 7 keys writes by base name. Do not explain an arbitrary
            # bit of an input by a write to another bit or a struct member.
            row = rows[0]
            source = self.scope.source(row["line"])
            tokens = tokenize(source)[0]
            starts = [
                i
                for i, token in enumerate(tokens[:-1])
                if token == name
                and tokens[i + 1] == "="
                and (not i or tokens[i - 1] not in (".", "::"))
            ]
            if len(starts) != 1 or tokens.count(name) != 1:
                self.omitted.add("unverified_lhs")
                return []
        return rows

    def names(self, kind, size):
        s = self.scope
        rows = s.reader.db.execute(
            "SELECT name,target,fid,first FROM fact INDEXED BY ix_scope "
            "WHERE scope=? AND kind=? LIMIT ?",
            (s.module, kind, size),
        )
        for name, target, fid, line in rows:
            if kind == "port" and target != "output":
                continue
            if fid == s.info["id"] and s.first <= line <= s.last:
                yield name


def trace(reader, module, signal, observed=None, limit=8):
    if not all(IDENT.fullmatch(v) and len(v) < 256 for v in (module, signal)):
        raise ValueError("Use plain module and status signal names without selects or paths.")
    out = dict(module=module, signal=signal, routes=[], evidence=[], partial=True)
    defs = _definitions(reader, module)
    if len(defs) != 1:
        return dict(
            out,
            definitions=defs,
            status="ambiguous" if defs else "missing",
            next="Resolve duplicate definitions." if defs else "No definition found for " + module,
        )
    unit = defs[0]
    out["file"] = unit["file"]
    if unit["tier"] != "full":
        return dict(out, status="needs_full", next="Use index_focus on this module with tier=full.")
    drivers = _Drivers(reader, unit)
    try:
        _check(_path_stat(reader.root / unit["file"], reader.root), drivers.scope.info)
    except ValueError:
        return dict(out, status="stale", next="Refresh the index before tracing.")
    if observed is not None:
        out["observed"] = observed
    try:
        out.update(drivers.describe(signal, observed, limit))
    except (ValueError, OSError):
        return dict(out, status="stale", next="Refresh the index before tracing.")
    if not out["routes"] and drivers.lookup(signal):
        return dict(
            out,
            status="output_limit",
            partial=True,
            write_lines=[r["line"] for r in drivers.lookup(signal)],
            next="Inspect the indexed write lines with snippet. A route exceeded the budget.",
        )
    out["status"] = "found" if out["routes"] else "no_local_driver"
    out["next"] = (
        "Compare the first qualifying write, enables and any earlier clear or latched code. "
        "A shared flag does not distinguish branches. Verify the exact status sample and "
        "the first divergent data or control value separately."
        if out["routes"]
        else "Check the signal spelling and use signal for port connections."
    )
    return out


def _excerpt(reader, result, center):
    """Collect anchors only from complete visible lines in a relevant module."""
    units = {}
    if result.get("clipped_lines"):
        return units
    lookups = 0
    lines = result.get("text", "").split("\n")

    def distance(raw):
        n = raw.partition("  ")[0]
        return abs(int(n) - center) if n.isascii() and n.isdigit() and len(n) <= 9 else 10**10

    for raw in sorted(lines, key=distance):
        n, sep, code = raw.partition("  ")
        if not (sep and n.isascii() and n.isdigit() and len(n) <= 9):
            continue
        names = [name for name in identifiers(code) if _ALARM.search(name)]
        if not names:
            continue
        line = int(n)
        unit = _containing(reader, result["file"], line)
        lookups += 1
        if unit:
            units.setdefault(unit, {})[line] = names
        if lookups >= 20 or len(units) >= 3:
            break
    return units


def _candidates(drivers, seeds, explicit):
    # LIMIT before deduplication is essential for a single repeated name.
    ports = set(drivers.names("port", 192))
    sample = set(drivers.names("driver", 144))
    names = [n for n in ports | sample | seeds | explicit if len(n) < 256 and _ALARM.search(n)]
    return sorted(
        names,
        key=lambda n: (n not in explicit, not _CODE.search(n), n not in seeds, n not in ports, n),
    )[:6]


def _concise(data, name, module, file, anchors):
    if set(data.get("stops", ())) & {"guard_limit", "clipped_expression", "unit_end_unverified"}:
        return
    routes = data["routes"]
    # A reset and a single flag assertion alone do not explain competing causes.
    active = [
        r
        for r in routes
        if not re.fullmatch(r"(?:[0-9_]*'[bBoOhHdD]?)?[0_]+", r.get("literal", r["value"]))
    ]
    divergent = len({r["value"] for r in active}) >= 2
    disjunction = any(
        "||" in expr or " | " in expr
        for r in active
        for expr in [r["value"], *(v for _, v in r["guards"])]
    )
    if not divergent and not disjunction and len({str(r["guards"]) for r in active}) < 2:
        return
    evidence = data["evidence"]
    locations = {r["line"] for r in routes} | {r["line"] for r in evidence}
    locations.update(r["constant_line"] for r in routes if "constant_line" in r)
    if anchors and not locations.intersection(anchors):
        return
    # Preserve shared controls only once. Keep the original negated else
    # expressions on each branch. Do not infer whether any write occurred.
    common = []
    for group in zip(*(r["guards"] for r in active)):
        if not all(g == group[0] for g in group):
            break
        common.append(group[0])
    hint = dict(
        module=module,
        file=file,
        signal=name,
        branches=[],
        check="Static alternatives only. Compare the exact latched code or its branch guards "
        "at the first failure. A summary bit or successful transport cannot select one. "
        "Separate payload corruption from control errors. If unobserved, report the branch as unresolved. "
        "Do not equate internal commands with bus transactions without checking splits and partial execution.",
        next=dict(tool="fault_trace", module=module, signal=name),
        sampled=True,
    )
    if common:
        hint["shared_guards"] = common
    if data["partial"] or len(active) > 6:
        hint["partial"] = True
    shown = set()
    for r in active[:6]:
        item = {k: r[k] for k in ("line", "value", "literal", "constant_line") if k in r}
        if len(r["guards"]) > len(common):
            item["guards"] = r["guards"][len(common) :]
        hint["branches"].append(item)
        shown.add(r["line"])
        if "constant_line" in item:
            shown.add(item["constant_line"])
    if len(json.dumps(hint)) > _MAX_HINT - 160:
        return
    hint["predicates"] = []
    for row in evidence:
        hint["predicates"].append(row)
        if len(json.dumps(hint)) > _MAX_HINT - 160:
            hint["predicates"].pop()
            hint["partial"] = True
            break
        shown.add(row["line"])
    if anchors and not shown.intersection(anchors):
        return
    return hint, shown


def hint(reader, tool, args, result):
    """Suggest at most one bounded set of competing guards on symptom/line queries."""
    if tool == "snippet":
        groups = _excerpt(reader, result, args["line"])
    elif _SYMPTOM.search(args.get("symptom", "") + " " + args.get("terms", "")):
        groups = {module: {} for module in _leads(args, result)[:3]}
        if not groups:
            # A generic report may have no searchable words. Do not guess
            # a module when more than one could own the status.
            sole = reader.db.execute(
                "SELECT name FROM fact INDEXED BY ix_scope WHERE scope='' AND kind='module' LIMIT 2"
            ).fetchall()
            if len(sole) == 1:
                groups[sole[0][0]] = {}
    else:
        return
    explicit = set(identifiers(args.get("terms", "") + " " + args.get("symptom", "")))
    explicit = {name for name in explicit if _ALARM.search(name)}
    for module, anchors in groups.items():
        defs = _definitions(reader, module)
        if len(defs) != 1 or defs[0]["tier"] != "full":
            continue
        file = defs[0]["file"]
        if args.get("file") and file != args["file"]:
            continue
        seeds = {name for names in anchors.values() for name in names}
        seeds.update(
            s["signal"]
            for s in result.get("signals", [])
            if s.get("module") == module and s.get("signal")
        )
        drivers = _Drivers(reader, defs[0])
        inspected = 0
        focus = set(anchors.get(args.get("line"), [])) or explicit
        for name in _candidates(drivers, seeds, focus):
            rows = drivers.lookup(name)
            if not rows or (
                len(rows) == 1 and "|" not in rows[0]["detail"] and not rows[0]["controls"]
            ):
                continue
            data = drivers.describe(name)
            match = _concise(data, name, module, file, anchors)
            if match:
                item, lines = match
                if anchors:
                    visible = {
                        int(p)
                        for p, sep, _ in (r.partition("  ") for r in result["text"].splitlines())
                        if sep and p.isascii() and p.isdigit() and len(p) <= 9
                    }
                    if lines - visible:
                        item["outside_excerpt"] = sorted(lines - visible)
                return item
            inspected += 1
            if inspected >= 3:
                break
