"""Look for precomputed words before an output changes in a sampled pipeline.

The input has already passed the physical-line, timestamp and reset barriers
of causal_segments. These are independent observations, never an inferred NBA
or proof that two registers are connected.
"""
import re
from collections import Counter
from functools import lru_cache

import channel_review
import first_anomaly as onset
from consumption_review import _SUPPORTED, _gates

_NEXT = re.compile(r"(?:next|nxt|lookahead|precalc|predicted)_(.+)|(.+)_(?:next|nxt|d)")
_CTRL = re.compile(r"(?:\w+_)?(?:load|init|preload|capture|fence|commit|advance|launch)(?:_en)?")
_INPUT = re.compile(r"(?:\w+_)?(?:delta_bit|step|stride|pitch|index|frame_bytes)")
_PORT = re.compile(r"(?:overlap|valid|ready|addr|bytes|fire)")
_CURRENT = re.compile(r"(?:out|output|current|curr|active)_(.+)|(.+)_(?:out|current|q)")
_RESERVED = onset._TIME | onset._TASK | {"valid", "ready", "fire"}
_OWNER = {"txn", "transaction", "txn_id", "transaction_id", "req_id", "job_id", "task_id",
          "token", "tag"}
_LEVEL_FIELDS = _OWNER | {"active", "advance", "fire", "payload", "data"}
_NOTE = ("Pre-edge observations only. Check combinational inputs, init/load enables, "
         "overlap and fence rules in RTL. Equal words on later samples do not prove "
         "propagation, adjacent cycles or acceptance.")


@lru_cache(maxsize=512)
def _stem(name):
    match = _NEXT.fullmatch(name.lower())
    if match:
        return match[1] or match[2]
    return ""


def _batches(probes, scope):
    """Do not span a task, owner, sampling-edge or explicit cycle gap."""
    counts = Counter(p.tick for p in probes if p.scope == scope and p.phase == "pre")
    batch = []
    key = None
    last_cycle = None
    for p in probes:
        if not p.scope and onset._task_marker(p):
            if batch:
                yield batch
            batch = []
            continue
        if p.scope != scope:
            continue
        owner, start, end = onset._context(p, "", {})
        identity = (p.clock, onset._polarity(p), owner)
        cycle = p.get("cycle")
        pre = p.phase == "pre"
        safe = owner is not None and (not pre or (
            counts[p.tick] == 1 and ("cycle" not in p.fields or cycle is not None)
        ))
        skip = pre and (cycle, last_cycle) != (None, None) and (
            cycle is None or last_cycle is None or cycle != last_cycle + 1
        )
        if batch and (not safe or start or key != identity or skip):
            yield batch
            batch = []
        if pre and safe:
            batch.append(p)
            key, last_cycle = identity, cycle
        if batch and end:
            yield batch
            batch = []
    if batch:
        yield batch


def _links(before, after):
    """Look for one changed, similarly named register per lookahead word."""
    leads = {}
    for name in before.fields:
        stem = _stem(name)
        if stem and len(name) <= 64:
            val = before.get(name)
            if val is not None and val > 1:
                leads.setdefault(val, []).append((name, stem))
    if not leads:
        return
    found = {}
    for name in before.fields.keys() & after.fields.keys():
        if (len(name) > 64 or _stem(name) or onset._IDENTITY.fullmatch(name)
                or name.lower() in _RESERVED
                or _CTRL.fullmatch(name.lower())):
            continue
        val = after.get(name)
        if val not in leads or len(leads[val]) != 1:
            continue
        src, stem = leads[val][0]
        lower = name.lower()
        if not (lower == stem or lower.endswith("_" + stem) or lower.startswith(stem + "_")):
            continue
        prev = before.get(name)
        if prev is not None and prev != val:
            found.setdefault(src, []).append((name, val, prev))
    for src, matches in sorted(found.items()):
        if len(matches) == 1:
            yield src, *matches[0]


def _accept(p):
    if not p.fields.keys() & {"valid", "ready", "fire"}:
        return False
    bits = channel_review.groups(p.fields).get("default", {})
    return _gates(bits)[0] == _SUPPORTED


def _same_control(before, after):
    """Only consecutive idle samples from the same validated pre-edge batch."""
    cycle = before.get("cycle")
    if (cycle is None or after.get("cycle") != cycle + 1 or after.line != before.line + 1
            or after.tick <= before.tick or before.fields.keys() != after.fields.keys()):
        return False
    # Unknown controls, other channels and discrete actions must remain actionable.
    keys = before.fields.keys()
    signals = keys - {before.unit, "cycle", "event", "scope", "clock", "sample", "phase", "edge"}
    if (before.label.lower() not in {"@fields", "obs", "pipe", "pipeline", "control", "state"}
            or ("edge" in keys and not onset._polarity(before))
            or not signals <= _LEVEL_FIELDS or len(signals & _OWNER) != 1
            or any(before.get(k) is None for k in signals)
            or before.get("active") != 1 or before.get("advance") != 1 or before.get("fire") != 0):
        return False
    return all(before.fields[k] == after.fields[k] for k in keys - {before.unit, "cycle"})


def _detail(p, info, destinations):
    """Keep the active word at transfers even on crowded monitors."""
    fields = info["fields"]
    names = [key for key in p.fields if len(key) <= 64]
    group = _INPUT if {"start", "lookahead"} & set(info["roles"]) else _PORT
    extra = [key for key in names if _CURRENT.fullmatch(key.lower())]
    if "control" in info["roles"] and "transfer" not in info["roles"]:
        extra.extend(reversed(destinations))
    extra.extend(key for key in names if group.fullmatch(key.lower()))
    extra.extend(destinations)
    for key in extra:
        if len(fields) >= 8:
            break
        if key not in fields:
            value = p.get(key)
            if value is not None:
                fields[key] = hex(value)


def _sums(links, probes):
    """Exact unsigned identities on one sample only, without guessing slices."""
    for first in links:
        line, increment = first["later"]
        for other in links:
            n, word = other["source"]
            _, base = other["later"]
            if n != line or increment in (base, word):
                continue
            p = probes[line]
            if p.get(base) + p.get(increment) == p.get(word):
                yield dict(line=line, terms=[base, increment], sum=word)


def _route(batch, targets, seen):
    # Prefer updates visible before the first transfer. Also handle pipelines
    # running while the previous item transfers. No cycle count is implied.
    pairs = {}
    controls = {}
    accepted = [i for i, p in enumerate(batch) if _accept(p)]
    selected = [i for i in accepted if batch[i].line in targets]
    last = selected[-1] if selected else len(batch) - 1
    for i, p in enumerate(batch):
        if i > last:
            break
        if i:
            for src, dst, value, prior in _links(batch[i - 1], p):
                # A repeatedly advanced output may reach the selected word
                # only after several intermediate transfers.
                reaches = _CURRENT.fullmatch(dst.lower()) and batch[last].get(dst) == value
                if not accepted or i <= accepted[0] or (src, dst) not in pairs or reaches:
                    pairs[src, dst] = i, value, prior
        for name in p.fields:
            if (len(name) <= 64 and not _stem(name) and _CTRL.fullmatch(name.lower())
                    and p.get(name) == 1):
                controls.setdefault(name, []).append(i)
    if not pairs:
        return {}
    steps = {}

    def add(i, role, values):
        p = batch[i]
        info = steps.setdefault(i, dict(p.at(), roles=[], fields={}))
        if role not in info["roles"]:
            info["roles"].append(role)
        info["fields"].update(values)

    links = []
    for (src, dst), (i, value, prior) in list(pairs.items())[:3]:
        add(i - 1, "lookahead", {src: hex(value), dst: hex(prior)})
        add(i, "later_state", {dst: hex(value)})
        links.append(dict(source=[batch[i - 1].line, src], later=[batch[i].line, dst]))
    if onset._context(batch[0], "", {})[1]:
        add(0, "start", {})
    omitted = len(pairs) - len(links)
    for name in sorted(controls, key=lambda k: (len(controls[k]), k)):
        indices = controls[name]
        for i in sorted({indices[0], indices[-1]}):
            if (len(steps) < 9 or i in steps) and len(steps.get(i, {}).get("fields", {})) < 6:
                add(i, "control", {name: 1})
            else:
                omitted += 1
    # A fence can itself coincide with an internal transfer.
    shown = (set(steps) & set(accepted)) | set(accepted[:1] + (selected or accepted)[-1:])
    for i in sorted(shown):
        add(i, "transfer", {k: batch[i].get(k) for k in ("valid", "ready", "fire")
                            if k in batch[i].fields})
    destinations = [link["later"][1] for link in links]
    for i, info in steps.items():
        if (info["roles"] == ["control"] and steps.get(i - 1, {}).get("roles") == ["control"]
                and _same_control(batch[i - 1], batch[i])):
            info["same_fields_as"] = batch[i - 1].line
        _detail(batch[i], info, destinations)
    ordered = [steps[i] for i in sorted(steps)]
    lines = [step["line"] for step in ordered]
    sums = list(_sums(links, {batch[i].line: batch[i] for i in steps}))
    return dict(status="inspect", partial=True, scope=batch[0].scope, clock=batch[0].clock,
                lines=lines, missing=[n for n in lines if n not in seen], steps=ordered,
                matches=links, unsigned_equalities=sums, omitted=omitted, note=_NOTE)


def review(probes, anchor, targets, seen):
    cited = {p.scope for p in probes if p.phase == "pre" and p.line in targets}
    scopes = {p.scope for p in probes if p.phase == "pre" and p.scope in cited
              and any(_stem(k) for k in p.fields)}
    if not scopes or len(scopes) > 4:
        return {}
    routes = []
    for scope in sorted(scopes):
        for batch in _batches(probes, scope):
            if len(batch) < 2 or not any(p.line in targets for p in batch):
                continue
            route = _route(batch, targets, seen)
            if route:
                if any(p.line == anchor for p in batch):
                    return route
                routes.append(route)
    return routes[0] if len(routes) == 1 else {}
