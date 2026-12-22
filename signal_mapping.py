"""Find possible monitor labels used as local SVA names. Never rewrite RTL or samples."""

from itertools import islice
import json
import re
import sqlite3

import assertion_candidates
import assertion_context
import assertion_declarations
import assertion_scope
import assertion_syntax
import consumption_review
import lex_sv
import rtl_scan
from sample_check import _number
from source_search import _check, _path_stat


_ID = re.compile(r"[a-zA-Z_][a-zA-Z_0-9]{0,63}")
_PATH = re.compile(r"[a-zA-Z_]\w*(?:\[\d+\])*(?:\.(?:[a-zA-Z_]\w*|\d+)(?:\[\d+\])*)*", re.A)
_META = {
    "clock", "scope", "phase", "sample", "event", "edge", "line", "time", "timestamp",
    "ns", "ps", "fs", "us", "ms", "s", "ticks", "cycle", "stage",
}
_WORDS = {"input": ("i", "in"), "output": ("o", "out")}
_LIMIT = 3
_MAX_BYTES = 2304


def _operands(draft, args):
    """Only sample dependencies of recommended assertions, never labels or action blocks."""
    explicit = args.get("assertion", {}).get("property_text")
    parts = [(None, explicit, "")] if explicit else []
    if draft and "|" in draft:
        parts.extend(islice((x for x in assertion_candidates._extract(draft) if not x[2]), 8))
    names = {}
    for line, text, _ in parts:
        try:
            disable, trigger, _, check = assertion_syntax.parse(text)
        except (ValueError, RecursionError):
            continue
        declared = assertion_scope._CLOCK.search(text)
        clock = declared[2] if declared else ""
        for node in (trigger, check, disable):
            for signal in assertion_scope._names(node):
                _, clocks = names.setdefault(signal, (line, []))
                if clock and clock not in clocks:
                    clocks.append(clock)
    return names


def _labels(samples, operands):
    """Use the caller's trusted rows. Group each log key by exact scope and clock."""
    records, observed = {}, {}
    for i, row in enumerate(islice(samples, 513)):
        if i == 512:
            return {}, {}
        line = row.get("line")
        if type(line) is not int or line < 1 or any(
            row.get(k) for k in ("weak_time_field", "clipped", "truncated", "unterminated")
        ):
            continue
        try:
            event, columns = consumption_review._columns(row.get("text"))
        except (ValueError, RecursionError):
            continue
        if not event or consumption_review._REPORT.search(event) or consumption_review._assertion(event, columns):
            continue
        scope, clock = columns.get("scope", ""), columns.get("clock", "")
        if any(not isinstance(x, str) or len(x) > 192 or (x and not _PATH.fullmatch(x))
               for x in (scope, clock)):
            continue
        pair = (scope, clock)
        observed.setdefault(pair, set()).update(columns)
        for name in columns:
            if (name in _META or not _ID.fullmatch(name)
                    or (operands is not None and name not in operands)):
                continue
            value = _number(columns[name])
            if value is None:
                continue
            group = records.setdefault(name, {})
            if len(records) > 256:
                return {}, {}
            first, maximum = group.get(pair, (line, value))
            group[pair] = first, max(value, maximum)
    return records, observed


def _site(reader, scope, requested):
    """A unique instance leaf is a static clue, not elaborated hierarchy."""
    if not scope:
        return (requested, None) if requested else None
    path = [x.split("[")[0] for x in scope.split(".")]
    leaf = path[-1]
    if not _ID.fullmatch(leaf):
        return None
    # Use the immediate parent only if that component is itself resolvable.
    # In particular, "other.u" cannot use the sole "u" under a different top.
    parent = None
    if len(path) > 1 and _ID.fullmatch(path[-2]):
        owners = reader.db.execute(
            "SELECT f.kind,f.name,f.target,s.path,s.size,s.mtime FROM fact f "
            "JOIN src s ON s.id=f.fid WHERE f.kind IN ('module','instance') AND f.name=? LIMIT 2",
            (path[-2],),
        ).fetchall()
        if len(owners) > 1:
            return None
        if owners:
            owner = owners[0]
            _check(_path_stat(reader.root / owner["path"], reader.root), owner)
            parent = owner["target"] if owner["kind"] == "instance" else owner["name"]
    where, args = ("AND f.scope=?", (leaf, parent)) if parent else ("", (leaf,))
    sites = reader.db.execute(
        "SELECT f.id,f.target,f.first,s.path,s.size,s.mtime FROM fact f "
        "JOIN src s ON s.id=f.fid WHERE f.kind='instance' AND f.name=? " + where + " LIMIT 2",
        args,
    ).fetchall()
    unit = reader.db.execute(
        "SELECT 1 FROM fact WHERE kind='module' AND name=? LIMIT 1", (leaf,)
    ).fetchone()
    if unit and not sites and not parent:
        return leaf, None
    if len(sites) != 1 or unit or not _ID.fullmatch(sites[0]["target"]):
        return None
    item = sites[0]
    _check(_path_stat(reader.root / item["path"], reader.root), item)
    return item["target"], item


def _ports(reader, module):
    # _source requires a unique module and rechecks the indexed file on both
    # sides of a bounded read. No fallback to global string search.
    source = assertion_context._source(reader, "signal_mapping", {"module": module})
    if not source.get("text") or len(source["file"]) > 256:
        return None
    text = source["text"]
    tokens, lines = lex_sv.tokenize(text)
    starts = [i for i, t in enumerate(tokens[:-1]) if t == "module" and tokens[i + 1] == module]
    if len(starts) != 1:
        return None
    start = starts[0]
    stop = tokens.index("endmodule", start)
    used = set(tokens[start:stop])
    # Scan the entire body for a conflicting local name, but for ANSI ports
    # a second pass over large procedural blocks is unnecessary.
    header = tokens.index(";", start)
    if header < stop and any(t in _WORDS for t in tokens[start:header]):
        tokens = tokens[start:header + 1] + ["endmodule"]
        lines = lines[start:header + 1] + [lines[stop]]
        text = " ".join(tokens)
    found, arrays = assertion_declarations.scan(text, module)
    if not found:
        return None
    ports = {}
    for kind, scope, name, direction, _, first, last in rtl_scan.extract(tokens, lines, structure=True):
        if (kind == "port" and scope == module and name in found and name not in arrays
                and found[name][2] is None and direction in _WORDS):
            ports[name] = (direction, lines[first], found[name][0])
    return source["file"], used, ports


def _bindings(reader, instance):
    if instance is None:
        return {}
    links = reader.db.execute(
        "SELECT target,detail,first FROM fact WHERE kind='bind' AND owner=? LIMIT 129",
        (instance["id"],),
    ).fetchall()
    if len(links) > 128:
        return None
    values = {r["target"]: (r["detail"], r["first"]) for r in links}
    return values if len(values) == len(links) else None


def _match(unit, bindings, field, value, observed):
    file, used, ports = unit
    if field in used:
        # Even an unparsed local declaration or macro argument is a reason
        # to abstain. A suffix must not override an existing exact name.
        return []
    # Probe a finite set of keys even for generated headers with many ports.
    names = {port for port, (net, _) in bindings.items() if net == field}
    for words in _WORDS.values():
        for word in words:
            names.update((word + "_" + field, field + "_" + word))
    candidates = []
    for name in sorted(names.intersection(ports)):
        if name in observed:
            # A monitor with both spellings could be reporting two signals.
            continue
        direction, line, width = ports[name]
        expr, link_line = bindings.get(name, ("", None))
        direct = expr == field
        if not direct and not any(name in (word + "_" + field, field + "_" + word)
                                  for word in _WORDS[direction]):
            continue
        if value.bit_length() > width:
            continue
        if not direct and link_line is not None:
            nets = set(lex_sv.identifiers(expr))
            if not nets or field in nets:
                # A tied-off input or transformed label isn't a direct alias.
                continue
        candidate = dict(signal=name, file=file, line=line, width=width, direction=direction,
                         confidence="named_connection" if direct else "spelling_only")
        if direct:
            candidate["connection_line"] = link_line
        candidates.append(candidate)
    return candidates


def _lookup(reader, tool, args):
    requested = args["module"]
    sites, units, links = {}, {}, {}
    choices, gaps = [], []
    labels = args["labels"]
    for field in args["operands"] if args["operands"] is not None else labels:
        groups = labels.get(field)
        if not groups:
            continue
        matches = []
        for (scope, clock), (line, value) in groups.items():
            if scope not in sites and len(sites) < 8:
                sites[scope] = _site(reader, scope, requested)
            site = sites.get(scope)
            if site and requested and site[0] != requested:
                continue
            matches.append((scope, clock, line, value, site))
        if len(matches) != 1:
            if matches:
                gaps.append({"field": field, "reason": "Multiple scopes or clocks."})
            continue
        scope, clock, line, value, site = matches[0]
        if not site:
            continue
        module, instance = site
        if module not in units and len(units) < _LIMIT:
            units[module] = _ports(reader, module)
        if scope not in links:
            links[scope] = _bindings(reader, instance)
        unit = units.get(module)
        if not unit or links[scope] is None:
            continue
        draft_line, clocks = args["operands"][field] if args["operands"] else (None, [])
        # Allow an exact clock forwarding port, but never assume similar names
        # or two different clocks describe a single observation.
        if len(clocks) > 1 or (clock and clocks and clocks[0] != clock
                               and links[scope].get(clocks[0], ("",))[0] != clock):
            continue
        candidates = _match(unit, links[scope], field, value, args["observed"][scope, clock])
        if not candidates:
            continue
        item = dict(field=field, module=module, scope=scope, sample_line=line)
        if clock:
            item["sample_clock"] = clock
        if draft_line:
            item["draft_line"] = draft_line
        if len(candidates) > 1:
            gaps.append(dict(item, reason="Multiple possible ports."))
            continue
        if instance is not None:
            if len(instance["path"]) > 256:
                continue
            item.update(instance_file=instance["path"], instance_line=instance["first"])
        choices.append(dict(item, **candidates[0]))
        if len(choices) >= _LIMIT:
            break
    if not choices and (not gaps or args["operands"] is None):
        return {}
    out = dict(status="review_required" if choices else "ambiguous", partial=True, items=[],
               meaning="Static port hints only. Check monitor expression, instance, clock and binding. No substitution.")
    for item in (choices + gaps)[:_LIMIT]:
        out["items"].append(item)
        if len(json.dumps(out, ensure_ascii=False).encode("utf8")) > _MAX_BYTES:
            out["items"].pop()
            break
    return out if out["items"] else {}


def _run(project, samples, module, operands):
    if not project or not isinstance(module, str) or (module and not _ID.fullmatch(module)):
        return {}
    labels, observed = _labels(samples, operands)
    if not labels:
        return {}
    args = dict(labels=labels, observed=observed, operands=operands, module=module)
    try:
        if hasattr(project, "call"):
            result = project.call("signal_mapping", args, _lookup)
        elif hasattr(project, "db"):
            result = _lookup(project, "signal_mapping", args)
        else:
            return {}
    except (OSError, ValueError, RecursionError, sqlite3.Error):
        return {}
    return result if result and "items" in result else {}


def review(project, draft, samples, args=None):
    """Check literal SVA input names against labels on trusted sampled rows."""
    args = args or {}
    operands = _operands(draft, args)
    return _run(project, samples, args.get("module", ""), operands) if operands else {}


def trace(project, samples, module=""):
    """Suggest a few candidate mappings before a property has been written."""
    return _run(project, samples, module, None)


def hint(report):
    """Only identifiers and coordinates may enter a Stop suggestion."""
    for item in (report or {}).get("items", []):
        if item.get("signal"):
            message = (f"日志 L{item['sample_line']} 的 {item['field']} 可能只是监视器标签。"
                       f"在 {item['module']} 第 {item['line']} 行核对候选 {item['signal']} "
                       "及实际采样连接，勿直接替换。")
            if len(message) <= 120:
                return message
            return f"核对日志 L{item['sample_line']} 的监视器标签与 RTL 端口 {item['signal']}，勿直接替换。"
    return ""
