"""Cross-check the actual draft against the supplied primary property and log claims."""

import re

import assertion_candidates
import assertion_context
import answer_consistency
import assertion_syntax
import assertion_timing
import draft_bits
import draft_numbers

_OPERATOR = re.compile(r"\|[-=]>")


def _candidate(draft):
    return assertion_candidates.primary(draft)


def _binding(explicit, candidate):
    """A different antecedent cannot inherit the other property's replay."""
    if not candidate or not explicit:
        return "supplied" if explicit else "draft"
    if explicit.strip() == candidate.strip():
        return "same_text"
    try:
        a, b = (assertion_syntax.parse(text) for text in (explicit, candidate))
    except ValueError:
        return "unverified"
    clock = re.compile(r"@\s*\(\s*(posedge|negedge)\s+(\w+)\s*\)")
    if a != b or clock.findall(explicit) != clock.findall(candidate):
        return "different_text"
    return "same_expression"


def check(args, out, samples, rows, unit, *, project=None):
    """Run bounded checks independently. No inference of a healthy state from a bad log."""
    timing = args.get("assertion")
    draft = args.get("draft", "")
    explicit = (timing or {}).get("property_text")
    candidate = _candidate(draft)
    text = explicit or candidate
    prepared = assertion_context.prepare(project, args) if text else None
    candidates = assertion_candidates.review(
        draft, args, project=project, samples=samples, prepared=prepared,
    )
    if candidates:
        out["candidates"] = candidates
    binding = _binding(explicit, candidate)
    alternatives = candidates.get("total", 0) - candidates.get("excluded", 0)
    if (not candidate and _OPERATOR.search(draft)) or alternatives > 1:
        binding = "unverified"
    if timing:
        if candidate and not explicit:
            timing = dict(timing, property_text=candidate)
        out["assertion"] = assertion_timing.derive(samples, timing, unit, context=rows)
        report = out["assertion"]
        if (report["status"] == "unknown" and "period_check" not in report and
                timing.get("period") and timing.get("property_text")):
            # Even if the SVA is outside our grammar, the monitor clock grid
            # can falsify an asserted period. Never transfer an evaluation time.
            grid = {k: v for k, v in timing.items() if k != "property_text"}
            check = assertion_timing.derive(samples, grid, unit, context=rows).get("period_check")
            if check and check["status"] == "conflict":
                report["period_check"] = dict(check, scope="Monitor clock only. SVA clock unverified.")
    if text:
        out.update(assertion_context.inspect(
            project, args, text, samples=samples, prepared=prepared,
        ))
        out["semantics"]["binding"] = binding
    elif "healthy" in args or "scope" in args or _OPERATOR.search(draft):
        out["semantics"] = {
            "status": "unknown", "healthy": "unknown",
            "reason": "Pass one primary implication in assertion.property_text.",
        }
    if draft or args.get("fields"):
        bits = draft_bits.review(draft, args.get("fields"))
        if bits["checked"] or bits["unchecked"]:
            out["bits"] = bits
    if draft:
        consistency = answer_consistency.check(draft, samples)
        if consistency["checked"] or consistency["unchecked"]:
            out["consistency"] = consistency
        stats = draft_numbers.review(
            draft, out.get("assertion") if binding not in ("different_text", "unverified") else None
        )
        if stats["checked"] or stats["unchecked"]:
            out["prose"] = stats


def summarize(args, out):
    """Keep actionable caveats even when optional evidence details are reduced."""
    issues = []
    if out.get("registers", {}).get("fields", {}).get("unchecked"):
        issues.append("Verify base, offset and low/high words in the read decoder or checker. "
                      "Equal read values cannot identify a field.")
    if out.get("segments", {}).get("precompute", {}).get("missing"):
        issues.append("Check segments.precompute for earlier calculations, load gates and fences.")
    if out.get("handoffs", {}).get("check_lines"):
        issues.append("Separate internal acceptance from bus handshakes. Check the assertion's own interface.")
    witness = out.get("witness", {})
    if witness.get("unchecked") or witness.get("conflicts"):
        issues.append("Inspect witness. Distinguish trigger, evaluation and actual failure on sampled edges.")
    sem = out.get("semantics", {})
    if sem.get("binding") in ("different_text", "unverified"):
        issues.append("Draft differs from or cannot be linked to property_text. Recheck the actual SVA.")
    candidates = out.get("candidates", {})
    if candidates.get("unchecked"):
        issues.append("Review unsupported or omitted candidates separately. Submit one simple SVA at a time.")
    if candidates.get("conflicts"):
        issues.append("Check each failing candidate against the caller's legal sample.")
    if candidates.get("total", 0) > 1 and candidates.get("risks"):
        issues.append("Check all alternatives, including inline assertions. Verify synthetic assumptions.")
    if out.get("cdc_edges", {}).get("conflicts"):
        issues.append("Check cdc_edges against sampled values before and after each clock edge.")
    if out.get("readback", {}).get("status") == "contradicted":
        issues.append("Inspect the accepted APB read. Distinguish observed read data from write data.")
    if sem.get("healthy") == "violated":
        issues.append("The proposed assertion rejects the supplied legal sample. Verify legality and revise.")
    elif sem.get("healthy") in ("disabled", "vacuous"):
        issues.append("The healthy attempt did not exercise the check. Provide a legal trigger.")
    elif sem.get("healthy") == "unknown":
        issues.append("Healthy result unknown. Check widths, sampled fields and disable conditions.")
    elif sem.get("healthy") == "not_supplied":
        issues.append("Try a legal trigger in healthy.pre and, for |=>, healthy.next.")
    if sem.get("warnings"):
        issues.extend(sem["warnings"][:2])
    if out.get("examples", {}).get("scenario") == "concurrent_nonmember" or any(
            item.get("scenario") == "concurrent_nonmember" for item in candidates.get("items", [])):
        issues.append("Check whether another owner may legally complete concurrently. "
                      "Test the protected state update, not unconditional membership.")
    if out.get("revision", {}).get("status") == "inspect":
        issues.append("Review revised claims and any missing primary property or log references.")
    if out.get("registers", {}).get("status") == "inconclusive":
        issues.append("Inspect register source, module and address units. The mapping is unverified.")
    if out.get("examples", {}).get("status") == "candidate":
        issues.append("Replay the synthetic candidate only if its assumptions are legal. "
                      "It is not a measured false alarm.")
    if out.get("inputs", {}).get("warnings"):
        issues.append("Check inputs.warnings before relying on inferred values.")
    timing = out.get("assertion", {})
    if timing and not sem:
        issues.append("No primary property supplied. Send assertion.property_text for semantic checks.")
    if timing.get("status") == "unknown":
        issues.append("Evaluation time unverified. Check reset and clock period before stating a time.")
    if timing.get("period_check", {}).get("status") == "conflict":
        issues.append("Stated period conflicts with the logged monitor clock. Inspect period_check.")
    if out.get("coverage", {}).get("status") in ("partial", "gaps"):
        issues.append("Use coverage to restore missing stages or explicitly mark them unobserved.")
    if out.get("segments", {}).get("missing"):
        issues.append("Read segments.missing and verify downstream handoffs even after finding the bug.")
    if out.get("segments", {}).get("visibility", {}).get("gaps"):
        issues.append("Inspect segments.visibility. Cite the visible bus word, blocking gate "
                      "and separate accepted read. Check the transaction identity.")
    if out.get("first", {}).get("earlier"):
        issues.append("Check first.earlier before claiming first use or first observable mismatch.")
    if out.get("assertion_scope", {}).get("status") == "risk":
        issues.append("Inspect assertion_scope. Separate the first violation from the target transaction.")
    conflicts = [k for k in ("assertion", "numbers", "table", "consumption", "prose", "bits",
                              "consistency", "first", "registers", "revision", "readback", "witness")
                 if out.get(k, {}).get("status") == "contradicted"]
    if any(v["status"] == "contradicted" for v in out.get("values", [])):
        conflicts.append("values")
    if sem.get("status") == "counterexample":
        conflicts.append("semantics")
    if candidates.get("conflicts"):
        conflicts.append("candidates")
    if out.get("cdc_edges", {}).get("conflicts"):
        conflicts.append("cdc_edges")
    out["status"] = "contradicted" if conflicts else "review_required"
    if not args.get("draft") and args.get("assertion"):
        issues.append("Only parameters checked. Submit the table and conclusion in draft.")
    if issues or conflicts:
        out["submission"] = {
            "status": "revise" if conflicts else "review",
            "conflicts": conflicts, "actions": issues,
        }
