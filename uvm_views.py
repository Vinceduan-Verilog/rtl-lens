"""Bounded, test-scoped UVM candidates. The index has no phase or guard execution history."""

from collections import deque
from functools import lru_cache
import json
import re


_ID = re.compile(r"[a-zA-Z_][a-zA-Z_0-9$]{0,254}")
_CREATE = re.compile(
    r'"([^"\\\x00-\x1f.]{1,100})",this|'
    r'\.name\("([^"\\\x00-\x1f.]{1,100})"\),\.parent\(this\)|'
    r'\.parent\(this\),\.name\("([^"\\\x00-\x1f.]{1,100})"\)'
)
_COMPONENT_BASES = {
    "uvm_component",
    "uvm_env",
    "uvm_agent",
    "uvm_monitor",
    "uvm_scoreboard",
    "uvm_driver",
    "uvm_sequencer",
    "uvm_sequencer_base",
    "uvm_subscriber",
}
_DEPTH = 8
_OVERRIDES = 16


def _size(value):
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))


def _lineage(reader, name, bases, declarations=None):
    """Class facts and call sites use short scope keys. Never combine colliding scopes."""
    chain = []
    while name not in bases:
        if not _ID.fullmatch(name) or len(chain) == _DEPTH or name in chain or name == "uvm_test":
            return [], "unknown"
        rows = reader.facts(
            "f.name=? AND f.kind IN ('class','module','package','interface','program')",
            [name],
            2,
        )
        if len(rows) > 1:
            return [], "ambiguous"
        if not rows or rows[0]["kind"] != "class":
            return [], "unknown" if chain else "not_found"
        row = rows[0]
        if declarations is not None:
            declarations.append({key: row[key] for key in ("name", "file", "line")})
        chain.append(name)
        name = row.get("target", "")
        # The scanner strips base qualifiers. Do not select an unrelated
        # package's short name if a qualified declaration is missing.
        header = row.get("detail", "")
        if len(header) >= 500 or header.endswith("..."):
            return [], "unknown"
        if re.search(r"\bextends\s+[\w$]+::", header) and not (
            name in bases and ("extends uvm_pkg::" + name) in header
        ):
            return [], "unknown"
    return chain, "candidates" if chain else "unknown"


def _type_reference(name, call):
    """Exclude computed type names and wrapper variables, even if they look like class names."""
    if not _ID.fullmatch(name):
        return False
    return bool(
        re.search(r"(?<![\w$.:])" + re.escape(name) + r"::(?:get_type\(\)|type_id::)", call)
        or f'"{name}"' in call
    )


def _overrides(reader, chain, out):
    # Keep registrations on the test and its own base classes only. Never look
    # up an override across all tests by the name of its original type.
    for scope in chain:
        rows = reader.facts("f.scope=? AND f.kind='override'", [scope], _OVERRIDES + 1)
        for row in rows:
            call = row.pop("detail", "")
            source = row.get("name", "")
            target = row.get("target", "")
            if not _type_reference(source, call):
                row["unknown_source"] = True
                form = "dynamic"
            elif not _type_reference(target, call):
                form = "dynamic"
            elif "set_inst_override" in call:
                form = "instance"
            else:
                form = "type"
            row["form"] = form
            if len(out["evidence"]) == _OVERRIDES or _size(out["evidence"] + [row]) > 4500:
                out["truncated"] = True
                return
            out["evidence"].append(row)


def _types(requested, registrations, incomplete):
    if not _ID.fullmatch(requested):
        return {"status": "unknown", "basis": "Complex or parameterized requested type"}
    candidates = [requested]
    uncertain = incomplete
    # A condition, late registration, conflicting replacement or absent call
    # to super may leave the original type in use. Always retain it.
    for name in candidates:
        for record in registrations:
            if record.get("unknown_source"):
                uncertain = True
            elif record["name"] == name:
                if record["form"] != "type":
                    uncertain = True
                elif record["target"] not in candidates:
                    candidates.append(record["target"])
    return {
        "status": "unknown" if uncertain else "candidates",
        "candidates": candidates,
        "basis": "Unresolved dynamic, instance or truncated registrations"
        if uncertain
        else "Requested type plus possible type overrides in test ancestry",
    }


def _create_sites(reader, chain, limit):
    for scope in chain:
        yield from reader.facts("f.scope=? AND f.kind='create'", [scope], limit + 1)


def view(reader, test, view, limit=15):
    """Follow literal component create sites. No source IO or global factory search."""
    if (
        view not in ("topology", "effective_type")
        or not isinstance(test, str)
        or not _ID.fullmatch(test)
    ):
        raise ValueError("Expected topology or effective_type and an unqualified test class name")
    if type(limit) is not int or not 1 <= limit <= 40:
        raise ValueError("Expected limit in 1..40")
    declarations = []
    classes, status = _lineage(reader, test, {"uvm_test"}, declarations)
    out = {
        "test": test,
        "view": view,
        "status": status,
        "items": [],
        "evidence": [],
        "definitions": declarations,
        "truncated": False,
        "boundary": "Static candidates only. Follow requested component types and literal names with parent=this. "
        "Only test and base-test registrations considered. Guards, phase order, super calls, "
        "instance matching and external overrides require runtime confirmation.",
    }
    while _size(declarations) > 2000:
        declarations.pop()
        out["truncated"] = True
    if not classes:
        out["basis"] = (
            "Need a unique indexed class chain to uvm_test within 8 classes. Check full detail."
        )
        return out
    out["test_classes"] = classes
    if view == "effective_type":
        _overrides(reader, classes, out)
    partial_overrides = out["truncated"]

    @lru_cache(maxsize=40)
    def components(name):
        return _lineage(reader, name, _COMPONENT_BASES)[0]

    queue = deque([(classes, "uvm_test_top", (test,))])
    cost = _size(out)
    while queue:
        chain, prefix, ancestors = queue.popleft()
        for site in _create_sites(reader, chain, limit):
            if len(out["items"]) >= limit:
                out["truncated"] = True
                return out
            target = site["target"]
            match = _CREATE.fullmatch(site.pop("detail", ""))
            child = components(target) if match else []
            if child:
                path = prefix + "." + match[match.lastindex]
                site["path_candidate"] = path
                if target in ancestors or len(ancestors) >= _DEPTH:
                    out["truncated"] = True
                else:
                    queue.append((child, path, ancestors + (target,)))
            if view == "effective_type":
                site.update(_types(target, out["evidence"], partial_overrides))
            elif child:
                site.update(
                    status="candidates", basis="Component type, literal name and parent=this"
                )
            else:
                site.update(
                    status="unknown",
                    basis="Unresolved component, name or parent. No child traversal.",
                )
            cost += _size(site) + 1
            if cost > 11000:
                out["truncated"] = True
                return out
            out["items"].append(site)
    return out
