"""Bounded source candidates, with an optional caller-supplied waveform instance."""

import json
import re

import freshness
from cycle_walk import _RESET, _assignment, _clock, _reads
from cycles import _definitions, _Scope
from fsdb_reader import valid_leaf, valid_scope
from lex_sv import IDENT, identifiers, tokenize
from navigate import _LITERAL

_PRIORITY = (
    "handshake",
    "clock",
    "reset",
    "event",
    "consumer",
    "gate",
    "case_label",
    "write_index",
    "index",
    "data",
)
_MAX_BYTES = 9600
_MAX_NAMES = 64
_MAX_WRITES = 8
_FOCUS_WRITES = 256
_BUS_RESET = re.compile(r"(?i)\b[a-z](?:rst|reset)(?:_?[nb])?\b")
_FIRE = re.compile(r"(?i)(?:^|_)(?:fire|received)(?:_[io])?$")
_PAIR = re.compile(r"(?i)(.*?)(valid|ready)(?:_[io])?$")


def validate_plan(module, signal, scope, line=None, limit=12):
    if not isinstance(module, str) or len(module) >= 256 or not IDENT.fullmatch(module):
        raise ValueError("Use a plain module name.")
    if not valid_leaf(signal):
        raise ValueError(
            "Use one exact local name, optionally indexed or ranged, up to 128 characters."
        )
    if scope is not None and not valid_scope(scope):
        raise ValueError(
            "Use a dot-separated instance scope such as tb.dut.g[1].u, up to 384 characters."
        )
    if line is not None and (type(line) is not int or not 1 <= line <= 2**53 - 1):
        raise ValueError("Use a positive source line at the assignment.")
    if type(limit) is not int or not 1 <= limit <= 16:
        raise ValueError("Use a signal limit in 1..16.")


def _source(unit, row, stops):
    start = row["line"]
    end = row.get("end", start)
    lines = [unit.source(n) for n in range(start, min(end + 1, start + 6))]
    if end - start >= 6 or not all(lines):
        stops.add("incomplete_source")
        return ""
    return "\n".join(lines)


def _local(expr, stops):
    # A qualified name could refer to a different instance. Drop that term
    # instead of turning either the instance or its member into a local net.
    if expr.endswith("..."):
        stops.add("clipped_expression")
        return ""
    if "." not in expr:
        return expr
    tokens = tokenize(expr)[0]
    for i, token in enumerate(tokens):
        if token != ".":
            continue
        stops.add("qualified_reference")
        j = i - 1
        depth = 0
        while j >= 0 and (tokens[j] == "]" or depth):
            depth += (tokens[j] == "]") - (tokens[j] == "[")
            j -= 1
        if j >= 0 and IDENT.fullmatch(tokens[j]):
            tokens[j] = "0"
    return " ".join(tokens)


def _reset(name):
    return _RESET.search(name) or _BUS_RESET.fullmatch(name)


def _reset_guard(expr):
    test = re.fullmatch(r"[!(~\s]*([A-Za-z_][\w$]*)[)\s]*", expr)
    return test[1] if test and _reset(test[1]) else None


def _edge(events, controls):
    # Permit bus-prefixed reset pins only when the branch tests the same
    # identifier. Never select a clock by position in a sensitivity list.
    resets = {_reset_guard(v) for k, v in controls if k in ("if", "else")}
    events = [
        _BUS_RESET.sub(lambda m: "rst_n" if m[0] in resets else m[0], expr) for expr in events
    ]
    edge = _clock(events)
    if edge and not _reset(edge.split()[1]):
        return edge


def _pair(expr):
    words = tokenize(expr)[0]
    if len(words) != 3 or words[1] != "&&":
        return None
    a, b = (_PAIR.fullmatch(n) for n in words[::2])
    if a and b and a[1] == b[1] and a[2].lower() != b[2].lower():
        return words[::2]


def _accept(steps):
    """Only one positive guard on every non-reset write can suggest acceptance."""
    found = set()
    for item in steps:
        controls = [(k, v) for k, v in item["controls"] if k != "event"]
        if controls and controls[0][0] == "if" and _reset_guard(controls[0][1]):
            continue
        tests = [(k, v) for k, v in controls if not (k == "else" and _reset_guard(v))]
        if len(tests) != 1 or tests[0][0] != "if":
            return None
        expr = tests[0][1]
        if IDENT.fullmatch(expr) and _FIRE.search(expr):
            found.add((expr,))
        elif pair := _pair(expr):
            found.add(tuple(pair))
        else:
            return None
    if len(found) == 1:
        return list(found.pop())


def _analyze(unit, row, stops):
    name = row["name"]
    rhs = row.get("detail", "")
    controls = row.get("controls", [])
    source = _source(unit, row, stops)
    step = dict(
        kind="driver",
        name=name,
        line=row["line"],
        target=row["target"],
        rhs=rhs,
        controls=controls,
    )
    if "end" in row:
        step["end"] = row["end"]
    if source:
        step["source"] = source.strip()
    lhs, op = _assignment(source, name, rhs)
    if op:
        step.update(lhs=lhs, op=op)
    else:
        stops.add("unresolved_lhs")
    if _LITERAL.fullmatch(rhs):
        step["literal_rhs"] = True

    cleaned = [(k, _local(expr, stops)) for k, expr in controls]
    refs = _reads(
        dict(step, controls=cleaned, rhs=_local(rhs, stops), lhs=_local(lhs or "", stops)), stops
    )
    # Module-local enum members are not always indexed. Case labels can also
    # be dynamic (e.g. case (1'b1)), so keep labels backed by local nets.
    labels = set()
    for kind, expr in cleaned:
        if kind in ("case", "casez", "casex", "randcase"):
            selector, _, label = expr.rpartition(" : ")
            labels.update(set(identifiers(label)) - set(identifiers(selector)))
    if labels:
        gates = refs.get("gate", ())
        refs["case_label"] = [n for n in gates if n in labels]
        refs["gate"] = [n for n in gates if n not in labels]
    events = [expr for k, expr in cleaned if k == "event"]
    edge = _edge(events, cleaned)
    if edge:
        step["edge"] = edge
    for expr in events:
        for net in identifiers(expr):
            if net in {"posedge", "negedge", "or", "iff", "edge"}:
                continue
            role = "clock" if edge and net == edge.split()[1] else "event"
            refs.setdefault("reset" if _reset(net) else role, []).append(net)
    for net in refs.get("gate", ()):
        if _reset(net):
            refs.setdefault("reset", []).append(net)
    return step, refs


def _non_signals(unit, names):
    if not names:
        return set()
    # A fixed number of indexed probes per name, even with repeated instances.
    sql = (
        "WITH wanted(net) AS (VALUES " + ",".join("(?)" for _ in names) + ") "
        "SELECT net, EXISTS (SELECT 1 FROM fact INDEXED BY ix_scope "
        "WHERE scope=? AND name=wanted.net AND kind IN "
        "('parameter','localparam','enum_member','typedef','instance','generate')), "
        "EXISTS (SELECT 1 FROM fact INDEXED BY ix_scope WHERE scope=? AND name=wanted.net "
        "AND kind IN ('driver','port')) OR EXISTS (SELECT 1 FROM wiring w "
        "WHERE w.scope=? AND w.net=wanted.net) FROM wanted"
    )
    rows = unit.reader.db.execute(sql, (*names, unit.module, unit.module, unit.module))
    return {
        name
        for name, exclude, local in rows
        if exclude or (names[name] == ["case_label"] and not local)
    }


def _add(unit, analyses, out, limit, stops):
    refs = []
    for item, reads in analyses:
        if "gate" in out["roles"].get(item["name"], ()) and item["target"] == "assign":
            pair = _pair(item["rhs"])
            if pair:
                reads["handshake"] = pair
        out["evidence"].append(item)
        refs.append(reads)
    candidates = {}
    for role in _PRIORITY:
        for reads in refs:
            for name in reads.get(role, ()):
                if not valid_leaf(name) or not IDENT.fullmatch(name):
                    stops.add("unsupported_name")
                elif name not in candidates and len(candidates) >= _MAX_NAMES:
                    stops.add("reference_limit")
                else:
                    roles = candidates.setdefault(name, [])
                    if role not in roles:
                        roles.append(role)
    skip = _non_signals(unit, candidates)
    for name, roles in candidates.items():
        if name in skip:
            continue
        if name not in out["roles"]:
            if len(out["signals"]) >= limit:
                stops.add("signal_limit")
                continue
            out["signals"].append(name)
            out["roles"][name] = []
        prior = out["roles"][name]
        if "case_label" in roles:
            roles.remove("case_label")
            if "gate" not in roles:
                roles.append("gate")
        prior.extend(role for role in roles if role not in prior)


def _in_unit(unit, row):
    return row["file"] == unit.file and unit.first <= row["line"] <= unit.last


def _timed(row):
    return row["target"] == "always_ff" or any(k == "event" for k, _ in row.get("controls", []))


def _other_domain_select(unit, rows, name, edge, stops):
    # The index omits assignment selectors. Check the other domains before
    # recommending an edge. Unavailable source cannot rule out a second user.
    remaining = 1024
    for row in rows:
        controls = row["controls"]
        if _edge([v for k, v in controls if k == "event"], controls) == edge:
            continue
        remaining -= row["end"] - row["line"] + 1
        if remaining < 0:
            stops.add("consumer_scan_limit")
            return True
        lines = [unit.source(n) for n in range(row["line"], row["end"] + 1)]
        if not all(lines):
            stops.add("consumer_incomplete")
            return True
        if any(name in line and name in tokenize(line)[0] for line in lines):
            lhs, _ = _assignment("\n".join(lines), row["name"], row["detail"])
            if not lhs:
                stops.add("consumer_incomplete")
                return True
            if name in identifiers(_local(lhs, set())):
                stops.add("ambiguous_clock")
                return True
    return False


def _consumers(unit, name, stops):
    # Schema 7 has no reverse index on RHS terms. Use the existing capped
    # local driver inventory. A prefix cannot establish a unique clock.
    inventory = unit._fetch()
    if inventory is None:
        stops.add("consumer_scan_limit")
        return []
    timed = [r for r in inventory if r["target"] in ("always", "always_ff") and _timed(r)]
    hits = []
    remaining_lines = 24
    for row in timed:
        # A clipped suffix could hide a second domain. Eliminate unrelated
        # long assignments only when the complete source excludes the name.
        controls = [v for k, v in row["controls"] if k != "event"]
        if len(row["controls"]) >= 9 or any(v.endswith("...") for v in controls):
            stops.add("consumer_incomplete")
            return []
        rhs = row["detail"]
        if rhs.endswith("..."):
            remaining_lines -= row["end"] - row["line"] + 1
            if remaining_lines < 0 or any(
                not (text := unit.source(n)) or name in tokenize(text)[0]
                for n in range(row["line"], row["end"] + 1)
            ):
                stops.add("consumer_incomplete")
                return []
        exprs = [rhs, *controls]
        if not any(name in expr and name in identifiers(_local(expr, set())) for expr in exprs):
            continue
        if len(hits) >= _MAX_WRITES:
            stops.add("consumer_limit")
            return []
        hits.append(row)
    matches = []
    for row in hits:
        item, reads = _analyze(unit, row, stops)
        if "reference_limit" in stops:
            stops.add("consumer_incomplete")
            return []
        if any(name in reads.get(role, ()) for role in ("data", "index", "gate", "case_label")):
            item["kind"] = "consumer"
            matches.append((item, reads))
    edges = {item.get("edge") for item, _ in matches}
    if len(edges) == 1 and None not in edges:
        if _other_domain_select(unit, timed, name, edges.pop(), stops):
            return []
    # Prefer the direct register over a calculation or an enabled side effect.
    return sorted(
        matches,
        key=lambda hit: (hit[0]["rhs"] != name, name not in hit[1].get("data", ()), hit[0]["line"]),
    )


def _sampling(unit, name, focus, stops):
    if "driver_limit" in stops:
        return None
    candidates = focus
    if not any(_timed(item) for item, _ in focus):
        if not all(
            item["target"] in ("always_comb", "assign", "always") and item.get("op") == "="
            for item, _ in focus
        ):
            return None
        candidates = _consumers(unit, name, stops)
        if not candidates:
            return None
    steps = [item for item, _ in candidates]
    edges = {item.get("edge") for item in steps}
    if None in edges or len(edges) > 1:
        stops.add("ambiguous_clock")
        return None
    if any(
        item["target"] not in ("always", "always_ff")
        or item.get("op") != "<="
        or item["rhs"].startswith(("#", "@"))
        for item in steps
    ):
        stops.add("unsupported_capture")
        return None
    item, reads = candidates[0]
    if item["kind"] == "consumer":
        reads["consumer"] = [item["name"]]
        focus.append((item, reads))
    else:
        item = next((s for s in steps if not s.get("literal_rhs")), item)
    edge, clock = item["edge"].split()
    sampling = dict(
        clock=clock, edge=edge, via=item["kind"], signal=item["name"], line=item["line"]
    )
    accept = _accept(steps)
    if accept:
        sampling["accept"] = accept
    return sampling


def _indexed(out):
    # A selector can also address a packed vector. It is not evidence that
    # separate words exist, or that any particular word was accessed.
    found = []
    for item in out["evidence"]:
        for key, access, role in (("lhs", "write", "write_index"), ("rhs", "read", "index")):
            words = tokenize(item.get(key, ""))[0]
            for i in range(len(words) - 3):
                base, left, index, right = words[i : i + 4]
                if left != "[" or right != "]" or (i and words[i - 1] in (".", "::")):
                    continue
                if base not in out["roles"] or role not in out["roles"].get(index, ()):
                    continue
                hint = dict(base=base, index=index, access=access, line=item["line"])
                if hint not in found:
                    found.append(hint)
                if len(found) == 4:
                    return found
    return found


def _undriven(unit, name, out, stops):
    reader = unit.reader
    rows = reader.facts(
        "f.scope=? AND f.name=? AND f.kind IN ('port','parameter','localparam','enum_member')",
        [unit.module, name],
        2,
    )
    rows = [row for row in rows if _in_unit(unit, row)]
    constant = len(rows) == 1 and rows[0]["kind"] != "port"
    if not constant:
        # Only the parent-side binding is evidence. Do not look up or rebase
        # child formals, infer their direction or guess a generated path.
        bindings = reader.facts(
            "f.id IN (SELECT site FROM wiring WHERE scope=? AND net=? LIMIT 3)",
            [unit.module, name],
            3,
        )
        rows.extend(row for row in bindings if _in_unit(unit, row))
    for row in rows:
        row["source"] = _source(unit, row, stops).strip()
    out.update(
        status="constant" if constant else "no_local_driver",
        evidence=rows,
        next="Choose a driven signal that uses this constant."
        if constant
        else "No local write found. Check signal for port direction and bindings. "
        "Confirm the driving instance and its scope before replanning.",
    )


def _collect(unit, out, line, limit, stops):
    name = out["signal"].partition("[")[0]
    if name != out["signal"]:
        stops.add("base_name_only")

    def drivers(net, cap):
        rows = unit.reader._drivers(unit.module, net, False, cap)
        if len(rows) > cap:
            stops.add("driver_limit")
        return [row for row in rows[:cap] if _in_unit(unit, row)]

    # Use the same exact-name query as signal. A line request can look past
    # the usual first few competing writes without scanning the entire module.
    rows = drivers(name, _FOCUS_WRITES if line else _MAX_WRITES)
    if not rows:
        _undriven(unit, name, out, stops)
        return
    out["driver_lines"] = list(dict.fromkeys(row["line"] for row in rows))[:_MAX_WRITES]
    if line:
        out["line"] = line
        rows = [r for r in rows if r["line"] <= line <= r.get("end", r["line"])]
        if not rows:
            out.update(
                status="line_not_found",
                next=f"No match in the first {_FOCUS_WRITES} indexed writes. "
                "Check driver_lines or snippet at the assignment.",
            )
            return
        if len(rows) > _MAX_WRITES:
            stops.add("driver_limit")
    out.update(status="found", signals=[out["signal"]], roles={out["signal"]: ["target"]})
    focus = [_analyze(unit, row, stops) for row in rows[:_MAX_WRITES]]
    # Omitted drivers may use another edge or a different acceptance condition.
    complete = "driver_limit" not in stops and "incomplete_source" not in stops
    sampling = _sampling(unit, name, focus, stops) if limit > 1 and complete else None
    _add(unit, focus, out, limit, stops)
    if sampling and sampling["clock"] in out["signals"]:
        if not set(sampling.get("accept", ())).issubset(out["signals"]):
            sampling.pop("accept")
        out["sampling"] = sampling
    # One additional local hop can expose the enable behind a named fire
    # signal or the actual register behind an output alias.
    if len(out["signals"]) < limit:
        seeds = [
            n
            for n in out["signals"][1:]
            if n != name
            and set(out["roles"][n]).intersection(("gate", "write_index", "index", "data"))
            and "reset" not in out["roles"][n]
            and "consumer" not in out["roles"][n]
        ]
        if len(seeds) > 4:
            stops.add("upstream_limit")
        upstream = []
        for seed in seeds[:4]:
            for row in drivers(seed, 2):
                item, reads = _analyze(unit, row, stops)
                upstream.append((item, reads))
        edges = {item.get("edge") for item, _ in upstream if _timed(item)}
        if sampling:
            edges.add(sampling["edge"] + " " + sampling["clock"])
        if len(edges) > 1 or (
            edges
            and stops.intersection(
                ("ambiguous_clock", "consumer_scan_limit", "consumer_limit", "consumer_incomplete")
            )
        ):
            stops.add("clock_boundary")
            keep = sampling["edge"] + " " + sampling["clock"] if sampling else None
            upstream = [
                (item, reads)
                for item, reads in upstream
                if not _timed(item) or (keep and item.get("edge") == keep)
            ]
        if upstream:
            _add(unit, upstream, out, limit, stops)
    indexed = _indexed(out)
    if indexed:
        out["indexed"] = indexed
    out["next"] = (
        "Confirm scope and active branches. Compare guards, selectors and RHS before the "
        "suspect edge with the target after update. Check competing writes, holds and reset. "
        "For combinational logic compare settled values."
    )
    if not line and len(out["driver_lines"]) > 1:
        out["next"] += " Set line to isolate one write."
    if "ambiguous_clock" in stops:
        out["next"] += " Check local readers and plan each clock domain separately."
    if indexed:
        out["next"] += " Check each pre-edge index before selecting a dumped word."
    if name != out["signal"]:
        out["next"] += (
            f" RTL lookup uses base {name}. If the exact indexed leaf is absent, "
            f"retry with signal={name} for a whole-vector dump."
        )


def _fit(out):
    while len(json.dumps(out)) > _MAX_BYTES:
        if "output_limit" not in out["stops"]:
            out["stops"].append("output_limit")
            out["coverage"]["partial"] = True
        excerpts = [row for row in out["evidence"][1:] if "source" in row]
        if excerpts:
            del excerpts[-1]["source"]
        elif "indexed" in out:
            del out["indexed"]
        elif len(out["evidence"]) > 1:
            removed = out["evidence"].pop()
            sample = out.get("sampling", {})
            if removed["line"] == sample.get("line") and removed["name"] == sample["signal"]:
                del out["sampling"]
        elif len(out["signals"]) > 1:
            net = out["signals"].pop()
            del out["roles"][net]
            sample = out.get("sampling", {})
            if net in (sample.get("clock"), sample.get("signal")):
                del out["sampling"]
            elif net in sample.get("accept", ()):
                del sample["accept"]
        elif out["evidence"] and "source" in out["evidence"][0]:
            del out["evidence"][0]["source"]
        else:
            return dict(
                status="output_limit",
                signals=[],
                evidence=[],
                basis="inferred",
                observed=False,
                coverage=dict(partial=True),
                stops=["output_limit"],
                next="Narrow the source query with signal and snippet.",
            )
    return out


def plan(reader, module, signal, scope=None, line=None, limit=12):
    """Plan a small local read. No waveform data or elaborated paths are consulted."""
    validate_plan(module, signal, scope, line, limit)
    out = dict(
        module=module,
        signal=signal,
        scope=scope,
        signals=[],
        evidence=[],
        roles={},
        basis="inferred",
        observed=False,
    )
    stops = set()
    defs = _definitions(reader, module)
    pages = 0
    if len(defs) != 1:
        out.update(
            status="ambiguous" if defs else "missing",
            definitions=defs,
            next="Resolve duplicate definitions." if defs else "Check module and index inputs.",
        )
    else:
        out.update(file=defs[0]["file"], definition_line=defs[0]["line"])
        if defs[0]["tier"] != "full":
            out.update(status="needs_full", next="Use index_focus with tier=full for this module.")
        else:
            unit = _Scope(reader, defs[0], 8)
            try:
                if freshness.changed(reader.root, unit.info):
                    raise ValueError("Stale source")
                _collect(unit, out, line, limit, stops)
            except (ValueError, OSError):
                stops.add("source_unavailable")
            pages = len(unit.pages)
            if unit.partial:
                stops.add("source_limit")
    out["freshness"] = freshness.evidence(reader, "wave_plan", {}, out, {})
    if "source_unavailable" in stops or out["freshness"]["status"] == "stale":
        out["freshness"]["status"] = "stale"
        out.pop("driver_lines", None)
        out.pop("sampling", None)
        out.pop("indexed", None)
        out.update(
            status="stale",
            evidence=[],
            signals=[],
            roles={},
            next="Refresh the source index before planning waveform reads.",
        )
    out["coverage"] = dict(
        partial=bool(stops) or out["status"] != "found",
        source_pages=pages,
        scope="One definition, local drivers, up to four inputs and one representative direct "
        "consumer (max 1024 drivers, 8 matches). Sampling and acceptance are candidates only. "
        "Instance scope is unverified. No elaboration or bit resolution.",
    )
    out["stops"] = sorted(stops)
    return _fit(out)
