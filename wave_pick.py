"""Choose small, repeatable groups from one wave_plan. No waveform I/O."""

import re

from fsdb_reader import valid_leaf
from lex_sv import identifiers, tokenize
from wave_plan import _PAIR, _pair
from wave_recovery import DEFAULT_EDGE


_EDGES = ("posedge", "negedge")
_WORDS = re.compile(r"[A-Za-z0-9_$.]+(?:\[[^\]]*\])*")


def _sampling(plan, limit, clock, edge, accept, notes):
    names, target = plan["signals"], plan["signal"]
    sample = plan.get("sampling", {})
    if ("ambiguous_clock" in plan.get("stops", ()) or sample.get("clock") not in names
            or sample.get("edge") not in _EDGES):
        sample = {}
    if edge is not None and edge not in _EDGES:
        raise ValueError("Use posedge or negedge.")
    if clock is not None:
        if clock not in names:
            raise ValueError("Use an exact clock from wave_plan.signals.")
        if edge is None:
            edge = DEFAULT_EDGE
            notes.append("Explicit clock without edge uses the wave_read default posedge.")
    elif sample and limit > 1:
        clock = sample["clock"]
        edge = edge or sample["edge"]
    elif edge is not None or accept is not None:
        raise ValueError("Include a planned clock and allow room for it with edge or accept.")
    else:
        notes.append("No sampling clock selected. Inspect changes only.")
    if sample and (clock, edge) != (sample["clock"], sample["edge"]):
        if clock:
            notes.append("Requested sampling differs from the RTL hint. Verify the edge.")
        sample = {}
    if accept is not None:
        if (not isinstance(accept, list) or not accept
                or any(n not in names or n == clock for n in accept)
                or len(accept) != len(set(accept))):
            raise ValueError("Use distinct exact planned names other than the clock for accept.")
        notes.append("Explicit accept requires all conditions high before the edge. Check widths.")
    required = list(dict.fromkeys([target] + ([clock] if clock else []) + (accept or [])))
    if len(required) > limit:
        raise ValueError("Signal limit cannot keep target, clock and explicit accept together.")
    hint = sample.get("accept", [])
    if (accept or not isinstance(hint, list) or len(hint) > 2
            or any(n not in names or n == clock for n in hint) or len(hint) != len(set(hint))):
        hint = []
    return required, clock, edge, list(hint)


def _pairs(plan, hint):
    """Keep observed conjunctions together, even inside parallel alternatives."""
    pairs = {}
    by_prefix = {}
    for name in plan["signals"]:
        match = _PAIR.fullmatch(name)
        if match and "handshake" in plan.get("roles", {}).get(name, ()):
            by_prefix.setdefault(match[1], []).append(name)
    for members in by_prefix.values():
        if len(members) == 2 and _pair(" && ".join(members)):
            for net in members:
                pairs[net] = tuple(members)
    for row in plan.get("evidence", ()):
        guards = [v for k, v in row.get("controls", ()) if k in ("if", "else")]
        for expr in [row.get("rhs", ""), *guards]:
            words = tokenize(expr)[0]
            for i in range(1, len(words) - 1):
                if words[i] == "&&" and (pair := _pair(" ".join(words[i - 1:i + 2]))):
                    for net in pair:
                        pairs[net] = tuple(pair)
    if len(hint) == 2:
        for net in hint:
            pairs[net] = tuple(hint)
    return pairs


def _inputs(plan):
    """Distinguish the target's own inputs from optional upstream explanations."""
    base = plan["signal"].partition("[")[0]
    local, gates, aliases, indexes, costly = set(), set(), set(), set(), set()
    drivers = False
    for row in plan.get("evidence", ()):
        name = row.get("name")
        rhs = row.get("rhs", "")
        guards = [v for k, v in row.get("controls", ()) if k not in ("event", "for", "foreach")]
        refs = set(identifiers(rhs))
        enables = {n for expr in guards for n in identifiers(expr)}
        if name == base and row.get("kind", "driver") == "driver":
            drivers = True
            local.update(refs | enables)
            gates.update(enables)
            aliases.add(rhs.strip())
            indexes.update(set(identifiers(row.get("lhs", ""))) - {base})
        # Complexity is a source heuristic, never a physical ID count.
        if (not row.get("edge") and row.get("target") in ("assign", "always_comb", "always")
                and (len(refs | enables) >= 4 or len(tokenize(rhs)[0]) > 12
                     or rhs.endswith("..."))):
            costly.add(name)
    if not drivers:
        local.update(plan["signals"])
    for ref in plan.get("indexed", ()):
        if ref["base"] == base or ref["base"] in local:
            indexes.add(ref["index"])
        if ref["access"] == "read":
            costly.add(ref["base"])
    return local, gates, aliases, indexes, costly


def _rank(plan, required, hint, terms):
    local, gates, aliases, indexes, costly = _inputs(plan)
    pairs = _pairs(plan, hint)
    roles = plan.get("roles", {})
    mentioned = set(_WORDS.findall(terms))
    base = plan["signal"].partition("[")[0]

    def priority(n):
        role = roles.get(n, ())
        if n in mentioned:
            return 0
        if n in hint:
            return 1
        if n in indexes or (n in local and set(role).intersection(("write_index", "index"))):
            return 2
        if "reset" in role:
            return 7 if n in local else 8
        if n in gates or (n in local and "gate" in role):
            return 3
        if n in aliases or "consumer" in role:
            return 4
        if n in local and (n in pairs or "handshake" in role):
            return 5
        if n in local and "data" in role:
            return 6
        return 8

    candidates = []
    available = {
        n for n in plan["signals"] if n.partition("[")[0] != base
        and not set(roles.get(n, ())).intersection(("clock", "event"))
    } - set(required)
    for position, name in enumerate(plan["signals"]):
        if name not in available:
            continue
        group = [n for n in pairs.get(name, (name,)) if n not in required]
        # A clipped plan can contain just one side of a known pair.
        if not available.issuperset(group):
            continue
        available.difference_update(group)
        rank = min(map(priority, group))
        defer = rank == 8 or bool(costly.intersection(group) and rank != 0)
        candidates.append((defer, rank, position, group))
    return sorted(candidates)


def choose(plan, limit=8, *, clock=None, edge=None, accept=None, terms=""):
    """Reserve explicit pins first. Never infer one-bit predicates from RTL spelling."""
    if type(limit) is not int or not 1 <= limit <= 16:
        raise ValueError("Use a signal limit in 1..16.")
    if (plan.get("status", "found") != "found"
            or plan.get("freshness", {}).get("status", "verified") != "verified"
            or not isinstance(plan.get("signals"), list)
            or plan.get("signal") not in plan["signals"]
            or not all(map(valid_leaf, plan["signals"]))):
        raise ValueError("Use a fresh wave_plan with its exact target in signals.")
    if not isinstance(terms, str):
        raise ValueError("Use text for terms.")
    if "max_signals" in plan:
        cap = plan["max_signals"]
        if type(cap) is not int or not 1 <= cap <= 16:
            raise ValueError("Invalid wave_plan signal cap.")
        limit = min(limit, cap)
    notes = []
    required, clock, edge, hint = _sampling(plan, limit, clock, edge, accept, notes)
    selected = required.copy()
    extras = []
    room = min(3, limit - len(required))
    for defer, _, _, group in _rank(plan, required, hint, terms):
        if not defer and len(group) <= room:
            selected.extend(group)
            room -= len(group)
        elif len(required) + len(group) <= limit:
            extras.append(group)
    # First try the smallest read. Keep unrelated optional inputs on separate retries.
    alternates = [required] if required != selected else []
    alternates.extend(required + group for group in sorted(extras, key=len, reverse=True))
    if hint and set(hint).issubset(selected):
        notes.append("RTL accept hint only. Verify one-bit widths and active-high guards first.")
    else:
        hint = []
    if plan.get("stops"):
        notes.append("Partial source plan. Check stops and competing writes.")
    return dict(select=selected, clock=clock, edge=edge, accept=list(accept or []),
                accept_hint=hint, alternates=alternates[:3], notes=notes)
