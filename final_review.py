"""Cross-check the actual draft against the supplied primary property and log claims."""

import re

import assertion_semantics
import assertion_syntax
import assertion_timing
import draft_numbers

_FENCE = re.compile(r"^```(?:systemverilog|verilog|sv|sva)?[ \t]*$", re.I)
_OPERATOR = re.compile(r"\|[-=]>")


def _candidate(draft):
    """Accept exactly one plain expression or one complete fenced property."""
    blocks = []
    pending = None
    for line in draft.splitlines():
        if pending is not None:
            if line.strip() == "```":
                text = "\n".join(pending).strip()
                if _OPERATOR.search(text):
                    blocks.append(text)
                pending = None
            else:
                pending.append(line)
        elif _FENCE.fullmatch(line.strip()):
            pending = []
    if pending is not None or len(blocks) > 1:
        return None
    text = blocks[0] if blocks else draft.strip()
    if len(text) > 1024 or len(_OPERATOR.findall(text)) != 1:
        return None
    if not blocks:
        try:
            assertion_syntax.parse(text)
        except ValueError:
            return None
    return text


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


def check(args, out, samples, rows, unit):
    """Run bounded checks independently. No inference of a healthy state from a bad log."""
    timing = args.get("assertion")
    draft = args.get("draft", "")
    explicit = (timing or {}).get("property_text")
    candidate = _candidate(draft)
    text = explicit or candidate
    binding = _binding(explicit, candidate)
    if not candidate and _OPERATOR.search(draft):
        binding = "unverified"
    if timing:
        if candidate and not explicit:
            timing = dict(timing, property_text=candidate)
        out["assertion"] = assertion_timing.derive(samples, timing, unit, context=rows)
    if text:
        result = assertion_semantics.review(text, args.get("healthy"))
        result["binding"] = binding
        out["semantics"] = result
    elif "healthy" in args or _OPERATOR.search(draft):
        out["semantics"] = {
            "status": "unknown", "healthy": "unknown",
            "reason": "Pass one primary implication in assertion.property_text.",
        }
    if draft:
        stats = draft_numbers.review(
            draft, out.get("assertion") if binding not in ("different_text", "unverified") else None
        )
        if stats["checked"] or stats["unchecked"]:
            out["prose"] = stats


def summarize(args, out):
    """Keep actionable caveats even when optional evidence details are reduced."""
    issues = []
    sem = out.get("semantics", {})
    if sem.get("binding") in ("different_text", "unverified"):
        issues.append("Draft differs from or cannot be linked to property_text. Recheck the actual SVA.")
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
    timing = out.get("assertion", {})
    if timing and not sem:
        issues.append("No primary property supplied. Send assertion.property_text for semantic checks.")
    if timing.get("status") == "unknown":
        issues.append("Evaluation time unverified. Check reset and clock period before stating a time.")
    if out.get("coverage", {}).get("status") in ("partial", "gaps"):
        issues.append("Use coverage to restore missing stages or explicitly mark them unobserved.")
    conflicts = [k for k in ("assertion", "numbers", "table", "consumption", "prose")
                 if out.get(k, {}).get("status") == "contradicted"]
    if any(v["status"] == "contradicted" for v in out.get("values", [])):
        conflicts.append("values")
    if sem.get("status") == "counterexample":
        conflicts.append("semantics")
    out["status"] = "contradicted" if conflicts else "review_required"
    if not args.get("draft") and args.get("assertion"):
        issues.append("Only parameters checked. Submit the table and conclusion in draft.")
    if issues or conflicts:
        out["submission"] = {
            "status": "revise" if conflicts else "review",
            "conflicts": conflicts, "actions": issues,
        }
