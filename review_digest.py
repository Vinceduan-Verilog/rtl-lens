"""Optional concise review. Never infer a pass from omitted evidence."""


def candidate_risks(section):
    """Keep per-property findings even if the full candidates section is too big."""
    items = []
    for item in section.get("items", ()):
        if item.get("excluded"):
            continue
        if (item.get("index_check") or item.get("live_delta_gate")
                or item.get("synthetic") or item.get("status") == "risk"
                or item.get("healthy") == "violated"):
            keys = ("line", "status", "index_check", "synthetic", "scenario", "healthy",
                    "gate", "clock", "live_delta_gate")
            items.append({k: item[k] for k in keys if k in item})
    return items


# Lengthy descriptions of routine checks and the decoded log are already
# available to the caller. Keep the evidence behind gaps and all adverse checks.
_ROUTINE = frozenset((
    "numbers", "prose", "table", "bits", "consistency", "consumption", "cdc_edges",
    "readback", "witness", "field_ownership", "index_claims", "revision_delta",
    "revision_integrity",
))
_SCOPE = _ROUTINE | {
    "candidates", "assertion", "examples", "semantics", "segments", "followup",
}
_COUNTS = ("status", "partial", "checked", "matched", "unchecked", "conflicts",
           "omitted", "omitted_issues")


def _routine(name, section):
    if name not in _ROUTINE or section.get("status") in ("risk", "contradicted"):
        return False
    if any(section.get(k) for k in ("conflicts", "omitted", "omitted_issues")):
        return False
    return all(k in _COUNTS or k == "scope" or (k in ("items", "issues") and v == [])
               for k, v in section.items())


def shorten(report):
    """Allocate a new top level. Retain first-failure evidence and limitations."""
    out = {}
    counts = {}
    for name, section in report.items():
        if not isinstance(section, dict):
            out[name] = section
            continue
        if _routine(name, section):
            counts[name] = {k: section[k] for k in _COUNTS if k in section}
            continue
        if name in _SCOPE and isinstance(section.get("scope"), str):
            section = {k: v for k, v in section.items() if k != "scope"}
        if name == "chain" and "reverse" in report:
            # This is the generic latest crossing, not the anchor-specific trace.
            section = {k: section[k] for k in ("status", "partial", "selection", "first_cdc_gap")
                       if k in section}
        if name == "final_checks" and section.get("sites"):
            sites = section["sites"]
            compact = [
                {k: site[k] for k in ("file", "line", "condition_line", "scope", "task_line") if k in site}
                for site in sites[:3]
            ]
            # Retain where a default mattered, without duplicating source excerpts.
            defaults = [{k: c[k] for k in ("file", "line", "defaulted") if k in c}
                        for c in sites[0].get("callers", ()) if c.get("defaulted")]
            if defaults:
                compact[0]["callers"] = defaults[:2]
            section = dict(section, sites=compact, omitted=section.get("omitted", 0) + max(0, len(sites) - 3))
        if name == "candidates" and "items" in section:
            section = dict(section, items=[
                {k: v for k, v in item.items() if k != "sha256"} for item in section["items"]
            ])
        out[name] = section
    if counts:
        out["summaries"] = counts
    out["view"] = "brief"
    out["scope"] = (
        "Partial draft checks. Counts only for routine claims. Static sites, timing and nearby "
        "rows are leads. Verify owner, clock, reset and checker enable. One legal two-state "
        "attempt assumed. Synthetic inputs need validation. No observed SVA report or proof."
    )
    return out
