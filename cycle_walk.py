"""Bounded, same-module source walk for candidate register captures."""

from collections import deque
import json
import re

from lex_sv import IDENT, identifiers, tokenize


_EDGE = re.compile(r"(posedge|negedge)\s+([A-Za-z_][\w$]*)")
_RESET = re.compile(r"(?i)(?:^|_)(?:a?rst|a?reset)(?:_?[nb])?(?:$|_)")
_SKIP = {"default", "if", "else", "for", "int", "integer", "logic", "signed", "unsigned"}
_MAX_LOOKUPS = 48
_MAX_BYTES = 6500
_NOTE = (
    "Static candidates only. E0 is local to each clock path. "
    "NBA reads old data, indices and guards before (-), updates after (+). "
    "E-1 is the previous possible capture. Disabled writes can hold older values. "
    "Reset edges inferred by name are asynchronous candidates outside this count. "
    "Verify priorities, selectors and actual cycles in waves."
)


def _clock(events):
    """Recognize a simple clock, allowing ordinary named async reset pins."""
    if len(events) != 1:
        return None
    parts = re.split(r"\s*(?:,|\bor\b)\s*", events[0])
    edges = [_EDGE.fullmatch(part.strip()) for part in parts]
    if not all(edges):
        return None
    clocks = [m for m in edges if not _RESET.search(m[2])]
    if len(clocks) == 1:
        return " ".join(clocks[0].groups())
    return None


def _assignment(source, name, rhs):
    """Recover op and indexed lvalue only for an unambiguous source match."""
    if not source or len(source) > 4096 or not rhs or rhs.endswith("..."):
        return None, None
    tokens = tokenize(source)[0]
    expected = tokenize(rhs)[0]
    stack, pairs = [], {}
    for i, token in enumerate(tokens):
        if token == "[":
            stack.append(i)
        elif token == "]" and stack:
            pairs[stack.pop()] = i
    matches = []
    for start, word in enumerate(tokens):
        if word != name or (start and tokens[start - 1] in (".", "::")):
            continue
        end = start + 1
        while end < len(tokens):
            if tokens[end] == ".":
                end += 2
            elif end in pairs and pairs[end] > end + 1:
                end = pairs[end] + 1
            else:
                break
        if end >= len(tokens) or tokens[end] not in ("<=", "=", "+=", "-="):
            continue
        # A line break may hide more RHS tokens. A comma may belong to a
        # call containing a comparison. Require the statement terminator.
        stop = end + 1 + len(expected)
        if stop >= len(tokens) or tokens[stop] != ";" or tokens[end + 1 : stop] != expected:
            continue
        matches.append((" ".join(tokens[start:end]), tokens[end]))
    return matches[0] if len(matches) == 1 else (None, None)


def _terms(expr):
    # Ignore call names while preserving argument dependencies.
    expr = re.sub(r"\b[A-Za-z_][\w$]*\s*(?=\()", " ", expr)
    return [word for word in identifiers(expr) if word not in _SKIP]


def _iterators(controls):
    """Identify local counters from indexed loop headers without elaborating."""
    local = set()
    for kind, expr in controls:
        if kind == "for":
            init = expr.partition(";")[0]
            for part in init.split(","):
                lhs, sep, _ = part.partition("=")
                words = lhs.split()
                if sep and words and IDENT.fullmatch(words[-1]):
                    local.add(words[-1])
        elif kind == "foreach":
            match = re.search(r"\[([\w$,\s]+)\]\s*$", expr)
            if match:
                local.update(identifiers(match[1]))
    return local


def _reads(step, stops):
    """Separate address dependencies from the payload and enabling guards."""
    refs = {}
    local = _iterators(step["controls"])

    def add(role, words):
        for word in words:
            if word in local:
                continue
            if len(word) >= 256 or sum(map(len, refs.values())) >= _MAX_LOOKUPS:
                stops.add("reference_limit")
                return
            values = refs.setdefault(role, [])
            if word not in values:
                values.append(word)

    for expr, role in ((step["rhs"], "index"), (step.get("lhs", ""), "write_index")):
        level = 0
        data, indices = [], []
        for token in tokenize(expr)[0]:
            if token == "[":
                level += 1
            elif token == "]":
                level = max(0, level - 1)
            else:
                (indices if level else data).append(token)
        if role == "index":
            add("data", _terms(" ".join(data)))
        add(role, _terms(" ".join(indices)))
    if step.get("op") in ("+=", "-="):
        add("data", [step["name"]])
    for kind, expr in step["controls"]:
        # Loop headers can describe generate-time constants. Preserve the
        # entire header in controls without treating it as a sampled enable.
        if kind not in ("event", "for", "foreach"):
            add("gate", _terms(expr))
    return refs


def _timing(step, domain, lag):
    """Return the downstream sample context to pass to this driver's inputs."""
    events = [v for k, v in step["controls"] if k == "event"]
    target, op = step["target"], step.get("op")
    if events or target == "always_ff":
        edge = _clock(events)
        if edge:
            step["edge"] = edge
        if domain and edge and domain != edge:
            step["boundary"] = "clock_change"
            lag = None
        if op != "<=" or step["rhs"].startswith(("#", "@")):
            step["timing"] = "blocking order" if op == "=" else "capture unknown"
            return edge, None
        if not edge or lag is None:
            step["timing"] = "NBA, edge unaligned"
            return edge, None
        tag = "E" + str(-lag)
        step["timing"] = "NBA " + tag + "- -> " + tag + "+"
        return edge, lag + 1
    if target in ("assign", "always_comb", "always") and op != "<=":
        tag = "settled" if lag == 0 else "unaligned"
        if lag:
            tag = "E" + str(1 - lag) + "-"
        step["timing"] = ("possible comb " if target == "always" else "comb ") + tag
        return domain, lag
    step["timing"] = "storage or timing unknown"
    return None, None


def trace(signal, lookup, depth=4, limit=12):
    """Walk driver rows breadth first. Depth counts arcs from the root."""
    steps, stops, cache, seen = [], set(), {}, set()
    queue = deque([(signal, {}, None, 0, None)])
    while queue:
        name, path, domain, lag, via = queue.popleft()
        key = name, domain, lag
        if key in seen:
            continue
        seen.add(key)
        if len(steps) >= limit:
            stops.add("limit")
            break
        if not IDENT.fullmatch(name) or len(name) >= 256:
            stops.add("unsupported_name")
            continue
        if name not in cache:
            if len(cache) >= _MAX_LOOKUPS:
                stops.add("lookup_limit")
                break
            cache[name] = lookup(name)
        if not cache[name] and not path:
            stops.add("no_local_driver")
        for row in cache[name]:
            if len(steps) >= limit:
                stops.add("limit")
                break
            rhs = row.get("detail", "")
            step = dict(
                name=name,
                line=row["line"],
                target=row["target"],
                rhs=rhs,
                controls=row.get("controls", []),
            )
            if row.get("file"):
                step["file"] = row["file"]
            if via:
                step["via"] = via
            lhs, op = _assignment(row.get("source", ""), name, rhs)
            if op:
                step["op"] = op
                if lhs != name:
                    step["lhs"] = lhs
            if rhs.endswith("...") or any(v.endswith("...") for _, v in step["controls"]):
                stops.add("clipped_expression")
            next_domain, next_lag = _timing(step, domain, lag)
            refs = step["reads"] = _reads(step, stops)
            ancestors = {**path, name: lag}
            for role, words in refs.items():
                for word in words:
                    if word in ancestors:
                        old = next_lag is not None and next_lag > ancestors[word]
                        step.setdefault("feedback", {})[word] = "old value" if old else "revisit"
                    elif len(path) >= depth:
                        stops.add("depth")
                    else:
                        via_ref = [name, step["line"], role]
                        queue.append((word, ancestors, next_domain, next_lag, via_ref))
            # ASCII JSON also bounds the UTF-8 wire size. Reserve space for
            # the note and stop reasons, even if a single source row is huge.
            if len(json.dumps(steps + [step])) > _MAX_BYTES - 650:
                stops.add("output_limit")
                if not steps:
                    steps.append(dict(name=name, line=row["line"], omitted="oversized driver"))
                queue.clear()
                break
            steps.append(step)
    result = dict(steps=steps, stops=sorted(stops), lookups=len(cache), note=_NOTE)
    while len(json.dumps(result)) > _MAX_BYTES:
        steps.pop()
        stops.add("output_limit")
        result["stops"] = sorted(stops)
    return result
