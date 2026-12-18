"""Audit one selected ledger chain without re-reading or interpreting raw capture text."""

from difflib import get_close_matches

from evidence import _instant, on_final_edge
from sample_check import _number

MAX_CLAIMS = 16
_ROLES = ("previous", "current", "released", "remaining")
_KEY = ("slot", "stream", "id", "accept_line")
_REQUEST_FIELDS = _KEY + ("accept_time", "addr")
_EVENTS = (
    "previous_return",
    "previous_retire",
    "release",
    "pick",
    "replay",
    "return",
    "retire",
    "consume",
    "transform",
    "report",
)
_FLAGS = ("same_as_previous_return", "replay_before_return")
_ALIASES = {"accept_line": "current_accept_line", "accept_time": "current_accept_time"}
_CLOCK_EVENTS = (
    "source_pre",
    "source_post",
    "capture_pre",
    "capture_post",
    "write_pre",
    "write_post",
    "sync1",
    "sync2",
    "visible",
    "read_pre",
    "update_post",
    "poll_busy",
    "poll_done",
    "poll_error",
)
_MILESTONES = {
    "first_pick_time": ("first_pick_risk", "time"),
    "first_handoff_time": ("first_pick_risk", "new_accept"),
    "first_overlap_time": ("first_overlap", "time"),
    "first_overlap_retire_time": ("first_overlap", "old_retire"),
    "prior_release_time": ("prior_release", "time"),
}
_PAYLOADS = ("previous_return", "replay", "return", "consume", "transform")
CLAIM_FIELDS = frozenset(
    [role + "_" + name for role in _ROLES for name in _REQUEST_FIELDS]
    + [event + "_" + name for event in _EVENTS for name in ("line", "time")]
    + list(_FLAGS)
    + list(_ALIASES)
    + list(_MILESTONES)
    + [role + "_data" for role in _PAYLOADS]
    + [phase + "_time" for phase in _CLOCK_EVENTS]
    + ["poll_busy_data", "poll_done_data", "poll_error_data"]
    + ["physical_writer_accept_line"]
)


def _normalized(name, value):
    if name in _FLAGS:
        return value if type(value) is bool else None
    if name.endswith("_line"):
        return value if type(value) is int and 0 < value < (1 << 53) else None
    if type(value) is int:
        if not 0 <= value < (1 << 256):
            return None
    elif type(value) is not str or len(value) > 80:
        return None
    if name.endswith("_time"):
        return _instant(str(value))
    return _number(value)


def validate_claims(claims):
    if claims is None:
        return
    if type(claims) is not dict or len(claims) > MAX_CLAIMS:
        raise ValueError("Supply an object with at most 16 claims")
    for name, value in claims.items():
        if name not in CLAIM_FIELDS:
            hint = "Use current_accept_line, previous_accept_line or consume_time."
            if isinstance(name, str) and len(name) <= 64 and name.isascii() and name.isidentifier():
                close = get_close_matches(name, CLAIM_FIELDS, n=1, cutoff=0.75)
                if close:
                    hint = "Did you mean " + close[0] + "?"
                raise ValueError(f"Unknown transaction claim '{name}'. {hint}")
            raise ValueError("Unknown transaction claim. " + hint)
        if name in _ALIASES and _ALIASES[name] in claims:
            raise ValueError(f"Duplicate transaction claim. Use only {_ALIASES[name]}.")
        if _normalized(name, value) is None:
            raise ValueError("Invalid value for " + name)


def _request(owner):
    if not owner:
        return {}
    accept = owner.get("accept", owner)
    fields = {k: owner[k] for k in ("slot", "stream", "id", "addr") if k in owner}
    fields.update({"accept_" + k: accept[k] for k in ("line", "time") if k in accept})
    return fields if all(fields.get(k) is not None for k in _KEY) else {}


def _same(a, b):
    if a and b:
        return all(a[k] == b[k] for k in _KEY)
    return None


def _links(requests, events):
    previous = requests.get("previous")
    current = requests.get("current")
    replay = events.get("replay", {})
    paired = events.get("return", {})
    prior = events.get("previous_return", {})

    def matched(point):
        if (
            point.get("beat") is not None
            and point["beat"] == replay.get("beat")
            and "data" in point
            and "data" in replay
        ):
            return point["data"] == replay["data"]
        return None

    links = {
        "same_as_previous_return": _same(requests.get("remaining"), previous),
        "released_is_previous": _same(requests.get("released"), previous),
        "replay_before_return": None,
        "matches_previous": None,
        "matches_return": None,
        "consume_on_retire_edge": None,
    }
    if current and replay.get("beat") is not None and replay["beat"] == paired.get("beat"):
        links["replay_before_return"] = _instant(replay["time"]) < _instant(paired["time"])
        links["matches_return"] = matched(paired)
    if (
        current
        and previous
        and previous["slot"] == current["slot"]
        and replay
        and prior
        and _instant(prior["time"]) < _instant(replay["time"])
    ):
        links["matches_previous"] = matched(prior)
    if "consume" in events and "retire" in events:
        links["consume_on_retire_edge"] = _instant(events["consume"]["time"]) == _instant(
            events["retire"]["time"]
        )
    return links


def _facts(requests, events, selected):
    facts = {}
    tail = selected.get("scan", {}).get("confidence", {}).get("unterminated")
    lifecycle = selected.get("ownership_lifecycle", {})
    for name, (stage, field) in _MILESTONES.items():
        value = lifecycle.get(stage, {}).get(field)
        if not on_final_edge(tail, None, value):
            facts[name] = value
    clock = selected.get("clock_crossing", {})
    if clock.get("status") == "complete" and clock.get("anchored"):
        for phase in _CLOCK_EVENTS:
            sample = clock["events"].get(phase, {})
            facts[phase + "_time"] = sample.get("time")
            if phase.startswith("poll_"):
                facts[phase + "_data"] = sample.get("data")
    for group in (requests, events):
        for role, fields in group.items():
            for field, value in fields.items():
                facts[role + "_" + field] = value
    return facts


def unchecked_times(selected, audit):
    """Reuse exactly the names, aliases and evidence available to the claim checker."""
    facts = _facts(audit["requests"], audit["events"], selected)
    proposed = {_ALIASES.get(k, k) for k in audit["claims"]}
    return [
        k
        for k, v in facts.items()
        if k.endswith("_time") and k in CLAIM_FIELDS and v is not None and k not in proposed
    ]


def _verdicts(claims, requests, events, links, selected):
    facts = _facts(requests, events, selected)
    facts.update({name: links[name] for name in _FLAGS})
    results = {}
    for name, expected in claims.items():
        observed = facts.get(_ALIASES.get(name, name))
        status = "unknown"
        if observed is not None:
            equal = _normalized(name, expected) == _normalized(name, observed)
            status = "supported" if equal else "contradicted"
        results[name] = {"status": status, "expected": expected, "observed": observed}
        if name in _ALIASES:
            results[name]["field"] = _ALIASES[name]
    return results


def proof(chain: dict, claims=None) -> dict:
    """Project the selected chain only. Missing facts stay unknown even for negative claims."""
    validate_claims(claims)
    selected = chain if chain.get("status") == "found" else {}
    points = {p["action"]: p for p in selected.get("timeline", ()) if not p.get("provisional")}
    release = selected.get("release_context", {})
    requests = {
        "previous": _request(points.get("previous_accept")),
        "current": _request(selected.get("transaction")),
    }
    drop = points.get("retire_with_survivor", {})
    if drop and drop.get("releases", 1) == 1:
        requests["released"] = _request(release.get("released"))
        if release.get("survivors") == 1:
            requests["remaining"] = _request(release.get("remaining"))
    tail = selected.get("scan", {}).get("confidence", {}).get("unterminated")
    requests = {
        k: v
        for k, v in requests.items()
        if v and not on_final_edge(tail, v["accept_line"], v.get("accept_time"))
    }

    events = {}
    for role in _EVENTS:
        point = drop if role == "release" else points.get(role)
        if not point or (role == "consume" and not selected.get("consume_observed")):
            continue
        fields = ("line", "time", "beat", "last", "data", "busy", "key", "addr", "releases")
        event = {k: point[k] for k in fields if k in point}
        if role in ("consume", "transform", "report"):
            event.update({k: point[k] for k in ("slot", "stream", "id") if k in point})
        else:
            owner = "previous" if role.startswith("previous_") else "current"
            if role == "release":
                owner = "released"
            if owner in requests:
                event["request"] = owner
        if role == "release" and "survivors" in release:
            event["survivors"] = release["survivors"]
        if role == "release" and point.get("releases", 1) > 1:
            # The ledger keeps one representative row for a shared release edge.
            event["example_line"] = event.pop("line")
        if role in ("transform", "report"):
            event["scope"] = "correlation_only"
        events[role] = event

    links = _links(requests, events)
    unproven = [
        "Equal data cannot identify the physical RAM writer or prove write enables and byte lanes.",
        "Transform and report are correlations only. RTL causality and pipeline latency require independent checks.",
    ]
    if "consume" not in events:
        unproven.append("Consumption is unconfirmed. Retirement alone cannot establish a transfer.")
    if "remaining" not in requests or "released" not in requests:
        unproven.append("Missing unique release or survivor identity.")
    if links["matches_previous"] is None:
        unproven.append("No comparable earlier same-slot beat established.")
    if links["replay_before_return"] is None:
        unproven.append("Replay order relative to its paired return is unknown.")
    return {
        "requests": requests,
        "events": events,
        "links": links,
        "unproven": unproven,
        "claims": _verdicts(claims or {}, requests, events, links, selected),
    }
