"""Coordinate sample and index checks, keeping uncertainty separate from conflicts."""

import cdc_identity
import early_state
import index_claims
import observation_gaps
import reverse_transaction


def sample_checks(result, draft, samples):
    if not samples:
        return
    # Use one per-request window. A global cache could mix captures or epochs.
    window = reverse_transaction._window(samples) if len(samples) <= 512 else None
    for name, engine in (("cdc_identity", cdc_identity), ("early_state", early_state)):
        report = engine.review(samples, draft, window_index=window)
        if report:
            result[name] = report
    observation_gaps.attach_earlier(result, samples)


def indexed(result, reader, draft, samples, module=""):
    if not draft or reader is None:
        return
    report = index_claims.review(reader, draft, samples, module)
    record(result, report)


def record(result, report):
    if not report:
        return
    result["index_claims"] = report
    if "checks" not in result:  # MCP collects section verdicts in final_review.
        return
    count = report.get("conflicts", 0)
    result["checks"]["index_claims"] = dict(
        checked=report.get("checked", 0), unchecked=report.get("unchecked", 0), conflicts=count)
    if count:
        result["status"] = "contradicted"
        result["conflicts"] += count
        result["issues"].extend(dict(issue, check="index_claims")
                                for issue in report.get("issues", [])[:16-len(result["issues"])])
        result["omitted_issues"] = result["conflicts"] - len(result["issues"])


def guidance(result, *, soft=True):
    """Only local, bounded templates. Never quote a free-form claim."""
    parts = []
    index = result.get("index_claims", {})
    if index and (soft or index.get("conflicts")):
        parts.append(index_claims.hint(index))
    if not soft or result.get("window", {}).get("limited") or result.get("unclosed_fence"):
        return [s for s in parts if s]
    identity = result.get("cdc_identity", {})
    if identity.get("status") == "candidate":
        parts.append(cdc_identity.hint(identity))
    start = result.get("early_state", {})
    if start:
        parts.append(early_state.hint(start))
    return [s for s in parts if s]


def earlier_gap(result):
    """A single earlier equal value is too weak to justify a new turn."""
    report = result.get("early_state", {})
    missing = report.get("missing_lines", [])
    return any(item.get("line") in missing and item.get("later_line") and (
        item.get("kind") == "blocked_change" or item.get("start_line") and item.get("post_line")
    ) for item in report.get("items", []))
