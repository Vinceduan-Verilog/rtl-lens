"""Bind an SVA to a bounded set of indexed SystemVerilog sources."""

import json
import re
import sqlite3
import sys

import assertion_compile
import assertion_context
import assertion_declarations

_MODULE = re.compile(r"[A-Za-z_][A-Za-z0-9_$]{0,255}")
_TARGET = re.compile(
    r"^[ \t]*(?:#{1,6}[ \t]+)?(?:断言模块|SVA module)[ \t:：=]+"
    r"(?P<quote>\x60?)(?P<name>[A-Za-z_][A-Za-z0-9_$]{0,255})(?P=quote)[ \t]*$",
    re.I | re.M | re.ASCII,
)
_MAX_FILES = 13
_MAX_MODULES = 32


def _collect(reader, name, args):
    """Only follow instance targets from the index. No directory traversal or include expansion."""
    todo = [args["module"]]
    seen, files = set(), {}
    remaining = assertion_declarations.MAX_SOURCE
    complete = True
    while todo:
        module = todo.pop()
        if module in seen:
            continue
        if len(seen) >= _MAX_MODULES:
            complete = False
            break
        seen.add(module)
        rows = reader.db.execute(
            "SELECT s.* FROM fact f JOIN src s ON s.id=f.fid "
            "WHERE f.name=? AND f.kind='module' LIMIT 2", (module,),
        ).fetchall()
        if len(rows) != 1:
            complete = False
            continue
        row = rows[0]
        path = row["path"]
        if path not in files:
            if not row["digest"] or len(files) >= _MAX_FILES or row["size"] > remaining:
                complete = False
                continue
            text = assertion_context.read_indexed(reader, row).get("text")
            if text is None:
                complete = False
                continue
            files[path] = text
            remaining -= row["size"]
        # Counting grouped sites keeps a million identical instances cheap.
        children = reader.db.execute(
            "SELECT child FROM repeat_sites WHERE parent=? AND fid=? LIMIT ?",
            (module, row["id"], _MAX_MODULES + 1),
        ).fetchall()
        if len(children) > _MAX_MODULES:
            complete = False
            break
        todo.extend(child[0] for child in children)
    if not files:
        return {}
    primary, *deps = files.values()
    return dict(text=primary, dependencies=deps, dependencies_complete=complete)


def _sources(reader, module):
    args = {"module": module}
    if hasattr(reader, "call"):
        return reader.call("assertion_compile", args, _collect)
    if hasattr(reader, "db"):
        return _collect(reader, "assertion_compile", args)
    return {}


def _labels(text):
    if not text:
        return set()
    from answer_audit import _separate

    visible = "\n".join(_separate(text)[0])
    return {hit["name"] for hit in _TARGET.finditer(visible)}


def _uncertain(report, reason):
    report.pop("binding_scope_only", None)
    report.pop("binding_scope_analyzed", None)
    report.pop("binding_scope_warnings", None)
    report.update(status="inconclusive", reason=reason, diagnostics=[])


def check(args, reader=None, prepared=None):
    """Keep compilation distinct from trace-based checks and simulator coverage."""
    explicit = (args.get("assertion") or {}).get("property_text") or args.get("property_text", "")
    if "assert" not in explicit and "assert" not in args.get("draft", ""):
        return {}
    module = args.get("module")
    labels = _labels(args.get("draft", ""))
    if len(labels) > 1 or (labels and module and module not in labels):
        return dict(status="inconclusive", mode="none", simulated=False, checked=0,
                    reason="Conflicting target modules. Use one exact module in the request and draft.")
    bundle = {}
    if module and _MODULE.fullmatch(module):
        try:
            bundle = _sources(reader, module)
            if prepared and bundle.get("text") != prepared[0].get("text"):
                bundle = {}  # Both analyses must see the same indexed source.
        except (OSError, sqlite3.Error, ValueError):
            bundle = {}
    result = assertion_compile.review(args, prepared=(bundle, None))
    if result and module:
        result["target"] = module
        if result.get("mode") in ("indexed", "mixed"):
            result["source_files"] = 1 + len(bundle.get("dependencies", ()))
            try:
                fresh = _sources(reader, module) == bundle
            except (OSError, sqlite3.Error, ValueError):
                fresh = False
            if not fresh:
                _uncertain(result, "Indexed source changed during compilation. Refresh and retry.")
        if result.get("mode") == "module":
            result["binding"] = "Self-contained module compiled independently of the requested target."
            if result["status"] == "passed":
                result["standalone_status"] = "passed"
                _uncertain(result, "Target not used. Submit a property fragment for indexed binding.")
        elif result.get("mode") == "mixed":
            result["binding"] = "Only indexed fragments use the target. Complete modules bind independently."
            if result["status"] == "passed":
                _uncertain(result, "Not all proposals used the indexed target.")
        elif result.get("mode") == "fragment":
            result["binding"] = "Indexed target unavailable. Check uniqueness, freshness and size."
    return result


def audit(text, database):
    """Only an explicit, unambiguous annotation selects a binding for a final answer."""
    if "assert" not in text:
        return {}
    params = {"draft": text}
    labels = _labels(text)
    if len(labels) == 1:
        params["module"] = labels.pop()
        if database:
            return _from_index(params, database)
    return check(params)


def _from_index(params, path):
    from navigate import Reader

    try:
        reader = Reader(path)
        try:
            reader.db.execute("PRAGMA busy_timeout=300")
            reader.db.execute("BEGIN")
            reader.check_ready()
            return check(params, reader)
        finally:
            reader.db.close()
    except (OSError, ValueError, sqlite3.Error, KeyError):
        return check(params)


def main(args):
    """Exit 0 for a compiler pass, 1 for a diagnosed failure, 2 for an unresolved result."""
    from answer_audit import _bound_file

    if ((args.db is None) != (args.module is None)
            or args.module is not None and (not args.db or not _MODULE.fullmatch(args.module))):
        raise ValueError("Use --db and --module together for an indexed check.")
    if args.source == "-":
        data = sys.stdin.buffer.read(16385)
        if len(data) > 16384:
            raise ValueError("Supply up to 16 KiB of UTF-8 SystemVerilog.")
        text = data.decode("utf-8-sig")
    else:
        text = _bound_file(args.source, 16384)
    params = {"property_text": text}
    if args.module:
        params["module"] = args.module
        result = _from_index(params, args.db)
    else:
        result = check(params)
    if not result:
        result = dict(status="inconclusive", simulated=False, reason="Provide a complete assert property.")
    print(json.dumps(result, ensure_ascii=True, separators=(",", ":")))
    return {"passed": 0, "failed": 1}.get(result["status"], 2)
