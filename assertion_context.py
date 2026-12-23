"""Resolve only the explicitly selected module in a bounded, indexed RTL source."""

import hashlib
import os
from pathlib import Path

import assertion_concurrency
import assertion_declarations
import assertion_examples
import assertion_inputs
import assertion_semantics
import assertion_scope
from source_search import _check, _path_stat


def _source(reader, name, args):
    module = args["module"]
    rows = reader.db.execute(
        "SELECT s.* FROM fact f JOIN src s ON s.id=f.fid "
        "WHERE f.name=? AND f.kind='module' LIMIT 2", (module,)
    ).fetchall()
    if len(rows) != 1:
        return {"reason": "Need a unique indexed module definition."}
    return read_indexed(reader, rows[0])


def read_indexed(reader, row):
    """Verify file identity, length and the indexed digest where available."""
    path = Path(row["path"])
    if path.anchor or ".." in path.parts or row["size"] > assertion_declarations.MAX_SOURCE:
        return {"reason": "Need an indexed source file within 256 KiB."}
    source = reader.root / path
    before = _path_stat(source, reader.root)
    _check(before, row)
    with source.open("rb") as stream:
        _check(os.fstat(stream.fileno()), row, before)
        raw = stream.read(row["size"] + 1)
        _check(os.fstat(stream.fileno()), row, before)
    _check(_path_stat(source, reader.root), row, before)
    if len(raw) != row["size"] or (row["digest"] and hashlib.sha256(raw).hexdigest() != row["digest"]):
        raise ValueError("Stale source.")
    return {"file": row["path"], "text": raw.decode("utf-8-sig")}


def _resolve(reader, module):
    if not reader or not (hasattr(reader, "call") or hasattr(reader, "db")):
        return {"reason": "Source index unavailable."}
    params = {"module": module}
    try:
        if hasattr(reader, "call"):
            return reader.call("assertion_context", params, _source)
        return _source(reader, "assertion_context", params)
    except (ValueError, OSError):
        return {"reason": "Source unreadable or changed. Refresh the index."}


def prepare(reader, args):
    """Resolve once per review. Never carry declarations to a different request."""
    module = args.get("module", "")
    source = _resolve(reader, module) if module else {}
    code = source.get("text", "")
    scanned = assertion_declarations.scan(code, module) if code else ({}, {})
    return source, scanned


def inspect(reader, args, text, *, samples=(), prepared=None):
    module = args.get("module", "")
    source, scanned = prepare(reader, args) if prepared is None else prepared
    code = source.get("text", "")
    healthy = args.get("healthy")
    # Do not replay, complete inputs from, or seed idle probes with a trace
    # sampled on a different clock or edge.
    mismatch = healthy is not None and assertion_scope._clock(
        text, args.get("scope", {}), args.get("assertion", {}).get("line"), samples,
    ) == "mismatch"
    if mismatch:
        healthy = None
        args = {k: v for k, v in args.items() if k != "healthy"}
    sample, info = assertion_inputs.complete(
        text, healthy, code, module, assume_enabled=args.get("assume_enabled", False),
        scanned=scanned,
    )
    if module:
        info["module"] = module
        if code:
            info["file"] = source["file"]
        else:
            info["warnings"].append(source.get("reason", "Index unavailable. Retry when ready."))
    result = assertion_semantics.review(text, sample)
    if mismatch:
        result.update(status="unknown", healthy="unknown",
                      reason="The supplied trace does not match the assertion clock or edge.")
    if healthy is not None and sample is None:
        result["healthy"] = "unknown"
    if info["assumptions"] and sample:
        # An assumed deassertion is not part of the caller's supplied trace.
        result["conditional_healthy"] = result["healthy"]
        result.update(healthy="unknown", status="conditional")
    if info.get("unresolved_layout") or info["status"] == "unknown":
        examples = dict(status="unsupported", synthetic=True, tried=0, triggered=0, examples=[])
    else:
        examples = assertion_examples.review(text, sample if not info["assumptions"] else None,
                                             scanned, scope=args.get("scope"))
    scope = assertion_scope.review(text, args, samples=samples, scanned=scanned)
    expected_clock = bool({"clock", "edge"}.intersection(args.get("scope", {})))
    if (result["healthy"] != "unknown" and (not module or code)
            and not (scope.get("clock") == "implicit" and expected_clock)):
        effect = assertion_concurrency.effect(text, examples, scope)
        if effect:
            examples["effect"] = effect
    return dict(inputs=info, semantics=result, examples=examples, assertion_scope=scope)
