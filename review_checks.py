"""Integrate bounded plan, timing and revision checks into both review paths."""

import assertion_edge
import assertion_compile
import assertion_preflight
import field_ownership
import revision_integrity
import revision_delta
import verification_plan
from table_review import _unsigned


ENGINES = {
    "compilation": assertion_compile,
    "assertion_preflight": assertion_preflight,
    "field_ownership": field_ownership,
    "revision_integrity": revision_integrity,
    "revision_delta": revision_delta,
    "assertion_edge": assertion_edge,
    "verification_plan": verification_plan,
}


def sample_key(item):
    """The same physical contradiction can be expressed in prose or a table."""
    if item.get("kind") not in ("field", "sample_value", "cdc_edge"):
        return None
    rows = item.get("log_lines") or ()
    claimed, actual = _unsigned(item.get("claimed")), _unsigned(item.get("actual"))
    if len(rows) != 1 or not item.get("field") or claimed is None or actual is None:
        return None
    return ("sample", rows[0], item["field"], claimed, actual)


def _duplicate(item, existing):
    key = sample_key(item)
    return key is not None and any(
        prior.get("line") == item.get("line") and key == sample_key(prior) for prior in existing
    )


def _store(out, name, report):
    if not report:
        return
    out[name] = report
    if "checks" not in out:
        return  # MCP combines the individual verdicts in final_review.
    issues = report.get("issues", [])
    count = report.get("conflicts", 0)
    if name == "revision_delta":
        unique = [x for x in issues if not _duplicate(x, out["issues"])]
        count -= len(issues) - len(unique)
        issues = unique
    out["checks"][name] = dict(checked=report.get("checked", count),
                               unchecked=report.get("unchecked", 0), conflicts=count)
    if count:
        out["status"] = "contradicted"
        out["conflicts"] += count
        out["issues"].extend(dict(x, check=name) for x in issues[:16-len(out["issues"])])
        out["omitted_issues"] = out["conflicts"] - len(out["issues"])


def ownership(out, text, samples, reader=None, module=""):
    _store(out, "field_ownership", field_ownership.review(
        text, samples, reader=reader, module=module))


def attach(out, text, samples, unit, rows, args=None, previous=None):
    params = args or {}
    _store(out, "verification_plan", verification_plan.review(text, params.get("verification_plan")))
    _store(out, "assertion_edge", assertion_edge.review(
        text, samples, unit, params, rows, witness=out.get("witness", {}), diagnose=True))
    if not text:
        return
    _store(out, "assertion_preflight", assertion_preflight.review(text))
    _store(out, "revision_integrity", revision_integrity.review(text, samples, previous))
    _store(out, "revision_delta", revision_delta.review(text, samples, previous))


def incomplete(out):
    return any(out.get(k, {}).get("limited") or out.get(k, {}).get("omitted")
               or out.get(k, {}).get("omitted_issues") or out.get(k, {}).get("omitted_missing")
               for k in ENGINES)


def tips(out, soft=True):
    for key, engine in ENGINES.items():
        if key == "assertion_preflight" and assertion_compile.hint(out.get("compilation", {})):
            continue  # Keep the separate preflight report. Lead with the real compiler error.
        section = out.get(key)
        if section and (soft or section.get("conflicts") or section.get("missing")
                        or key == "compilation" and section.get("status") == "failed"):
            text = engine.hint(section)
            if text:
                yield text
