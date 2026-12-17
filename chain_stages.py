"""Conservative downstream correlations on a single ordered sampled capture."""

import re
from itertools import groupby

from evidence import _instant
from sample_check import _number
from transaction_trace import _LABEL, _MAX_INTEGER, _NAME, _decode

_REQUIRED = {"consume": {"slot", "stream", "data"}, "transform": {"data"}, "report": set()}
_COMMON = {"if", "slot", "stream", "id", "addr", "key", "data"}
_BARRIERS = ("reset", "flush")


def parse_map(text):
    """Literal columns only. Only the stream may be a decimal constant."""
    if not isinstance(text, str) or len(text) > 4096 or "\0" in text:
        raise ValueError("Supply at most 4096 characters of stage rules")
    rules = {}
    for line in text.splitlines():
        for rule in line.partition("#")[0].split(";"):
            parts = rule.split()
            if not parts:
                continue
            if len(parts) < 2 or parts[1].lower() not in _REQUIRED:
                raise ValueError("Expected labels and consume, transform or report")
            role = parts[1].lower()
            fields = {}
            for assignment in parts[2:]:
                key, _, name = assignment.partition("=")
                if key not in _COMMON or key in fields:
                    raise ValueError("Invalid or duplicate stage column")
                if key == "stream" and re.fullmatch("[0-9]{1,16}", name):
                    name = int(name)
                    if name > _MAX_INTEGER:
                        raise ValueError("Stream out of range")
                elif not re.fullmatch(_NAME, name):
                    raise ValueError("Expected a stage field name")
                if name in fields.values():
                    raise ValueError("Use separate columns for stage fields")
                fields[key] = name
            if _REQUIRED[role] - fields.keys():
                raise ValueError("Missing required fields for " + role)
            if role == "report" and not {"key", "addr"}.intersection(fields):
                raise ValueError("Report requires a key or address")
            for label in parts[0].split(","):
                if (
                    not _LABEL.fullmatch(label)
                    or label.lower() in _BARRIERS
                    or label in rules
                    or len(rules) >= 32
                ):
                    raise ValueError("Use at most 32 distinct, non-reserved stage labels")
                rules[label] = role, fields
    if not any(role == "consume" for role, _ in rules.values()):
        raise ValueError("Missing consume rule")
    return rules


def _read(stages, row):
    text = row["text"]
    if len(text) > 8192:
        raise ValueError("Oversized sample")
    is_json = text.lstrip().startswith("{")
    labels = stages
    if not is_json:
        barriers = [word for word in text.split() if word.lower() in _BARRIERS]
        if barriers:
            labels = set(stages).union(barriers)
    return _decode(text, is_json, labels)


def relevant(stages, row):
    """Keep malformed samples so the linker cannot silently cross a gap."""
    if row.get("barrier"):
        return True
    try:
        label, _ = _read(stages, row)
    except (ValueError, AttributeError, RecursionError):
        return True
    return label in stages or (label or "").lower() in _BARRIERS


def _events(stages, rows, start, stream):
    for row in rows:
        tick = None
        try:
            tick = _instant(row["time"])
            if tick is not None and tick < start:
                continue
            if row.get("barrier"):
                if tick is None or row["barrier"] != "flush":
                    yield tick, "reset" if tick is not None else "missing time", {}, row
                    return
                # A mapped flush may also carry the error report on this very row.
                yield tick, "flush", {}, row
            label, fields = _read(stages, row)
        except (ValueError, AttributeError, RecursionError):
            yield tick, "malformed sample", {}, row
            return
        if (label or "").lower() in _BARRIERS:
            yield tick, label.lower() if tick is not None else "missing time", {}, row
            continue
        if label not in stages:
            continue
        role, columns = stages[label]
        values = {
            k: name if isinstance(name, int) else _number(fields.get(name))
            for k, name in columns.items()
        }
        enable = values.pop("if", 1)
        if enable == 0 or values.get("stream") not in (None, stream):
            continue
        if tick is None:
            yield tick, "missing time", {}, row
            return
        if enable != 1:
            values["if"] = None
        point = {
            "role": role,
            "label": label,
            "time": row["time"],
            "line": row["line"],
            "raw": row["text"][:360],
        }
        for key, value in values.items():
            if value is not None:
                point[key] = hex(value) if key in ("addr", "data") else value
        yield tick, role, values, point


def link(stages, candidate, rows):
    """Require an unbroken sequence of unique samples. No causal inference."""
    result = {"stages": [], "gaps": [], "consume_observed": False}

    def stop(reason, point=None):
        if point:
            reason += " (line {}, time {})".format(point["line"], point["time"])
        result["gaps"].append(reason)
        return result

    replay = candidate.get("replay") or {}
    retire = candidate.get("retire") or {}
    start = _instant(retire.get("time", ""))
    if start is None or _number(replay.get("last")) != 1:
        return stop("Need retirement and a final replay beat")
    when = _instant(replay.get("time", ""))
    if when is None or when > start:
        return stop("Replay must be observed by retirement")
    known = {k: _number(candidate.get(k)) for k in ("stream", "slot", "id", "addr")}
    known["data"] = _number(replay.get("data"))
    if any(known[k] is None for k in ("stream", "slot", "data")):
        return stop("Need known stream, slot and replay data")

    roles = {role for role, _ in stages.values()}
    pending = [role for role in _REQUIRED if role in roles]
    events = _events(stages, rows, when, known["stream"])
    for tick, group in groupby(events, key=lambda event: event[0]):
        edge = {}
        flush = None
        for _, role, values, point in group:
            if role == "flush":
                flush = point
                continue
            if role not in _REQUIRED:
                return stop("Stopped at " + role, point)
            if tick < start:
                continue
            edge.setdefault(role, [])
            if len(edge[role]) < 2:
                edge[role].append((values, point))
        if flush and (tick < start or pending[0] != "report"):
            return stop("Stopped at flush", flush)
        if tick < start:
            continue
        if not result["consume_observed"] and tick != start:
            return stop("Missing consume on retirement edge")
        for role in _REQUIRED:
            if role not in edge:
                continue
            items = edge[role]
            values, point = items[0]
            if role != pending[0]:
                return stop("Unexpected " + role + " before " + pending[0], point)
            if len(items) > 1:
                return stop("Ambiguous " + role, items[1][1])
            for key, value in values.items():
                if value is None:
                    return stop("Unknown " + role + " " + key, point)
                if key == "key" and role != "report" and key not in known:
                    known[key] = value
                if known.get(key) != value:
                    return stop("Unverified or conflicting " + role + " " + key, point)
            if role == "consume":
                point["evidence"] = "Retirement edge, stream, slot and replay data match"
                result["consume_observed"] = True
            elif role == "transform":
                point["evidence"] = "Input value matches consumed data; correlation only"
            else:
                matched = [k for k in ("key", "addr") if k in values]
                point["evidence"] = "Matching " + " and ".join(matched) + "; correlation only"
            result["stages"].append(point)
            pending.pop(0)
            if not pending:
                return result
        if flush:
            return stop("Stopped at flush", flush)
    return stop("Missing " + pending[0] + " in supplied window")
