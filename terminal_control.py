"""Bounded terminal-control leads from mapped columns and a tagged clock window."""

import json
import re
import sqlite3
from collections import Counter, defaultdict
from decimal import Decimal
from itertools import islice

from lex_sv import identifiers
from transaction_trace import _decode, _size, _translate

_IDLE = re.compile(r"idle|drain|quies|empty", re.IGNORECASE)
_DEBT = re.compile(r"owed|debt|outstand|in_?flight|pending", re.IGNORECASE)
_FAULT = re.compile(r"stop|fault|err|abort|halt|fail", re.IGNORECASE)
_VALID = re.compile(r"valid|vld", re.IGNORECASE)
_READY = re.compile(r"ready|rdy", re.IGNORECASE)


def _guard(row):
    return next((v for k, v in reversed(json.loads(row["controls"] or "[]")) if k == "if"), "")


def _family(name):
    return re.sub(r"_(?:i|o|in|out)$", "", _READY.sub("", _VALID.sub("", name.lower())))


def _origins(db, rules, timeline):
    """Use only columns of stages actually visited. Reject tied module names."""
    columns = set()
    for point in timeline:
        role, fields = rules.get(point.get("label"), (None, {}))
        if role in ("report", "transform") and role == point["action"]:
            columns.update(v for k, v in fields.items() if k in point and isinstance(v, str))
    hits = Counter()
    for column in sorted(columns)[:8]:
        found = list(
            db.execute(
                "SELECT scope FROM fact WHERE name=? AND kind IN ('driver','port') LIMIT 33",
                (column,),
            )
        )
        if len(found) <= 32:
            hits.update({r[0] for r in found})
    top = hits.most_common(2)
    if not top or (len(top) > 1 and top[0][1] == top[1][1]):
        return
    scope = top[0][0]
    yield scope, None, columns
    parents = list(
        db.execute("SELECT scope,id FROM fact WHERE kind='instance' AND target=? LIMIT 2", (scope,))
    )
    if len(parents) == 1:
        yield parents[0][0], parents[0][1], columns


class _Module:
    """One lexical module, with named bindings grouped by instance site."""

    def __init__(self, reader, scope):
        self.reader = reader
        self.drives = defaultdict(list)
        self.instances = {}
        self.binds = defaultdict(dict)
        definitions = list(
            reader.db.execute(
                "SELECT s.path,s.size,s.tier,f.fid FROM fact f JOIN src s ON f.fid=s.id "
                "WHERE f.kind='module' AND f.name=? LIMIT 2",
                (scope,),
            )
        )
        if len(definitions) != 1:
            raise ValueError("Ambiguous or missing definition")
        self.path, size, tier, fid = definitions[0]
        if tier != "full" or size > 1 << 20:
            raise ValueError("Source outside terminal search budget")
        # Reader.snippet enforces canonical paths and source metadata checks.
        reader.snippet(self.path, 1, 0)
        for i, row in enumerate(
            reader.db.execute(
                "SELECT id,fid,kind,name,target,detail,first,last,owner,controls FROM fact "
                "WHERE scope=? AND kind IN ('driver','instance','bind') LIMIT 769",
                (scope,),
            )
        ):
            if i == 768 or row["fid"] != fid:
                raise ValueError("Module too large or split across files")
            if row["kind"] == "driver":
                self.drives[row["name"]].append(row)
            elif row["kind"] == "instance":
                self.instances[row["id"]] = row["target"]
            elif identifiers(row["detail"]) == [row["detail"]]:
                bindings = self.binds[row["owner"]]
                net = row["detail"]
                bindings[net] = None if net in bindings else row

    def pair(self, valid, ready):
        sites = [(site, b) for site, b in self.binds.items() if b.get(valid) and b.get(ready)]
        if len(sites) == 1:
            site, binds = sites[0]
            return _Module(self.reader, self.instances[site]), binds[valid], binds[ready]
        return None

    def show(self, row):
        """Keep subscripts and assignment operators that are absent from base-name facts."""
        first, last = row["first"], row["last"]
        if not 0 <= last - first <= 5:
            return ""
        text = self.reader.snippet(self.path, first, last - first)
        if text["truncated"]:
            return ""
        parts = text["text"].splitlines()[first - text["start_line"] :]
        value = " ".join(line.partition("  ")[2].strip() for line in parts)
        if row["kind"] == "driver":
            guard = _guard(row)
            if guard and "if(" not in value.replace(" ", ""):
                value = "[guard: " + guard + "] " + value
        return value


def _offers(module):
    for valid, drivers in module.drives.items():
        if not _VALID.search(valid) or len(drivers) != 1:
            continue
        offer = drivers[0]
        deps = identifiers(offer["detail"])
        if not any(_IDLE.search(net) for net in deps):
            continue
        for net in dict.fromkeys(deps):
            for action in module.drives.get(net, []):
                guard = _guard(action)
                names = identifiers(guard)
                if valid in names and "&&" in guard and not re.search(r"[!~]|\|\|", guard):
                    for ready in names:
                        if _READY.search(ready) and _family(ready) == _family(valid):
                            yield offer, ready, action


def _drain(module, idle):
    local = module.drives.get(idle, [])
    if not local:
        sites = [(site, b[idle]) for site, b in module.binds.items() if b.get(idle)]
        if len(sites) != 1:
            return
        site, bind = sites[0]
        yield 2, module, bind
        module = _Module(module.reader, module.instances[site])
        local = module.drives.get(bind["target"], [])
    for row in local[:2]:
        yield 0, module, row
        for name in identifiers(row["detail"]):
            if _DEBT.search(name):
                for update in module.drives.get(name, [])[:6]:
                    if _guard(update) and not re.search(
                        r"rst|reset", _guard(update), re.IGNORECASE
                    ):
                        yield 2, module, update


def _route(module, valid, ready):
    pair = module.pair(valid, ready)
    if not pair:
        return
    ctrl, v, r = pair
    yield 1, module, v
    yield 1, module, r
    for rows in ctrl.drives.values():
        for row in rows:
            if v["target"] in identifiers(row["detail"]):
                yield 1, ctrl, row
    for row in ctrl.drives.get(r["target"], [])[:6]:
        yield (0 if identifiers(row["detail"]) else 2), ctrl, row
        for net in identifiers(_guard(row)):
            for cond in ctrl.drives.get(net, [])[:2]:
                yield 1, ctrl, cond
                for source in identifiers(cond["detail"]):
                    for choice in ctrl.drives.get(source, [])[:4]:
                        if choice["target"] == "always_comb" and _guard(choice):
                            yield 2, ctrl, choice
        for back in identifiers(row["detail"]):
            if not _READY.search(back):
                continue
            for send, rows in ctrl.drives.items():
                if not _VALID.search(send) or _family(back) != _family(send):
                    continue
                for drive in rows[:2]:
                    yield 0, ctrl, drive
                sink = ctrl.pair(send, back)
                if sink:
                    fifo, push, space = sink
                    yield 1, ctrl, push
                    yield 1, ctrl, space
                    for updates in fifo.drives.values():
                        for update in updates:
                            if {push["target"], space["target"]} <= set(
                                identifiers(_guard(update))
                            ):
                                yield 0, fifo, update
                    for driver in fifo.drives.get(space["target"], [])[:2]:
                        yield 2, fifo, driver
                return


def _trace(reader, rules, timeline):
    for scope, site, columns in _origins(reader.db, rules, timeline):
        module = _Module(reader, scope)
        offers = list(islice(_offers(module), 2))
        if len(offers) > 1:
            break
        if not offers:
            continue
        offer, ready, action = offers[0]
        origin = [b for b in module.binds.get(site, {}).values() if b]
        if site is not None and not any(b["target"] in columns for b in origin):
            continue
        hint = (
            f"If selected on WRITE, test {offer['name']} && {ready} and FIFO push on that edge. "
            "Verify instance, clock, enclosing guards and pre-NBA drain state."
        )
        return hint, _facts(module, origin, columns, offer, ready, action)
    return "", ()


def _facts(module, origin, columns, offer, ready, action):
    """Prioritize handshake gates before tracing supporting branches and bindings."""
    yield 0, module, offer
    yield 0, module, action
    deps = identifiers(offer["detail"])
    related = set(deps)
    for net in deps:
        for driver in module.drives.get(net, [])[:2]:
            related.update(identifiers(driver["detail"]))
    for bind in origin:
        if bind["target"] in columns:
            yield 3, module, bind
        if bind["detail"] in related:
            yield 2, module, bind
    prefix = _family(offer["name"])
    for name, rows in module.drives.items():
        for row in rows:
            guard = _guard(row)
            if (name in deps or (prefix and name.lower().startswith(prefix))) and (
                _FAULT.search(row["detail"]) or _FAULT.search(name)
            ):
                yield 1, module, row
            if _FAULT.search(guard) and action["name"] in identifiers(guard):
                yield 1, module, row
                for net in identifiers(row["detail"]):
                    for driver in module.drives.get(net, [])[:2]:
                        yield 2, module, driver
    for net in deps:
        if _IDLE.search(net):
            yield from _drain(module, net)
            break
    yield from _route(module, offer["name"], ready)


def _activity(capture, start, end):
    """Mapped traffic examples only. A response need not belong to this terminal source."""
    scan = getattr(capture, "transaction_scan", None)
    if not scan or not scan.stream.rules or end["line"] - start["line"] > 512:
        return []
    samples = []
    reached = False

    def visit(row):
        nonlocal reached
        if row["line"] >= end["line"]:
            reached = True
            return False
        if not row["time"] or not Decimal(start["time"]) <= Decimal(row["time"]) < Decimal(
            end["time"]
        ):
            return
        sample = {"time": row["time"], "line": row["line"]}
        rules = scan.stream.rules
        for event in _translate(row["text"], row["line"], False, rules, Counter()):
            kind = event["kind"]
            if kind == "reset" or kind in sample:
                return False
            if kind == "flush":
                sample["flush"] = True
            if kind in ("accept", "return"):
                # A default end-of-request flag is not a sampled bit.
                if kind == "return":
                    label, _ = _decode(row["text"], False, rules)
                    if any(k == kind and "last" not in fields for k, _, _, fields in rules[label]):
                        event.pop("last", None)
                sample[kind] = {k: v for k, v in event.items() if k in ("id", "slot", "last")}
        if len(sample) > 2:
            samples.append(sample)

    line = max(1, start["line"] - 16)
    pos = capture.locate(scan.anchor(line), line)
    chunk = capture.segment(*pos, visit, scan.unit)
    return samples[-4:] if reached and chunk["status"] != "stale" else []


def terminal_control(reader, result, budget=3000):
    """Advisory evidence only. Never promote a FIFO write to an observed terminal handshake."""
    capture = getattr(reader, "capture", None)
    rules = getattr(capture, "chain_rules", None)
    clock = result.get("clock_crossing", {})
    if not rules or not clock.get("anchored") or not getattr(reader, "db", None):
        return None
    events = clock.get("events", {})
    start = events.get("capture_post", {})
    end = events.get("write_pre", {})
    if (start.get("valid"), end.get("fault"), end.get("valid"), end.get("ready")) != (1, 1, 1, 1):
        return None
    if "ptr" not in events.get("write_post", {}) or not capture.fresh():
        return None
    sampled = {
        "capture_post": start,
        "write_pre": {
            k: v for k, v in end.items() if k in ("time", "line", "ch", "valid", "ready", "fault")
        },
    }
    out = {
        "status": "unresolved",
        "partial": True,
        "sampled": sampled,
        "gaps": [
            "WRITE alone does not sample terminal valid/ready, idle, grants or earlier backpressure."
        ],
    }
    try:
        hint, findings = _trace(reader, rules, result["timeline"])
        facts = sorted(islice(findings, 257), key=lambda x: x[0])
        if len(facts) > 256:
            raise ValueError("Too many control candidates")
        if facts:
            out.update(status="candidates", rtl={}, check=hint)
        if budget >= 2000:
            try:
                activity = _activity(capture, start, end)
                if activity and _size(activity) < budget // 4:
                    sampled["nearby_mapped_traffic_unattributed"] = activity
            except (ValueError, OSError):
                pass
        seen = set()
        for _, module, row in facts:
            line = str(row["first"])
            if (module.path, line) in seen:
                continue
            if len(seen) >= 32:
                out["truncated"] = True
                break
            seen.add((module.path, line))
            value = module.show(row)
            if not value or _size(out) + _size(module.path) + _size(value) + 38 > budget:
                out["truncated"] = True
                continue
            out["rtl"].setdefault(module.path, {})[line] = value
    except (ValueError, OSError, sqlite3.Error):
        out.pop("rtl", None)
    if not out.get("rtl"):
        out.pop("rtl", None)
        out.pop("check", None)
        out["status"] = "unresolved"
        out["gaps"].append(
            "No unique bounded path. Check source freshness, full index and bindings."
        )
    return out if capture.fresh() and _size(out) <= budget else None
