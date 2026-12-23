"""Bound requests for another model turn. This hook cannot kill a remote turn."""

import time

import final_review
import review_focus


def validate(seconds, close_loop):
    if seconds is not None and (not close_loop or type(seconds) is not int
                                or not 0 <= seconds <= 86400):
        raise ValueError("Use --review-seconds 0..86400 with --claude-stop --close-loop.")


def _decisive(result):
    compiler = result.get("compilation", {})
    if (result.get("conflicts") or result.get("mapping_hint")
            or (compiler.get("status") == "failed" and compiler.get("binding_scope_only") is not True)
            or result.get("assertion_preflight", {}).get("risks")
            or next(final_review._assertion_hints(result), None)
            or result.get("primary", {}).get("concurrency") or final_review._concurrent(result)):
        return True
    gaps = result.get("segments", {}).get("visibility", {}).get("gaps", [])
    return any(g.get("code") in ("conflicting_wait", "conflicting_accept") for g in gaps)


def _advisory_only(result, left):
    """Prefer a line-addressed warning over a long rewrite for sampled leads alone.

    The character allowance is a policy for soft hints, not an inference
    about model throughput. Preserve ungated and contradictory evidence.
    """
    if (left >= 150 or _decisive(result) or result.get("packed_hint")
            or result.get("edit_plan", {}).get("characters", 0) <= max(2400, 24 * left)
            or len(result.get("anchors", {}).get("lines", ())) < 4
            or not result.get("checker_anchors", {}).get("lines")
            or result.get("window", {}).get("limited") or result.get("unclosed_fence")
            or result.get("registers", {}).get("fields", {}).get("unchecked")
            or result.get("handoffs", {}).get("check_lines")
            or result.get("index_claims", {}).get("conflicts")
            or final_review._visibility(result) or review_focus.earlier_gap(result)):
        return ""
    segments = result.get("segments", {})
    pre = segments.get("precompute", {})
    missing = set(pre.get("missing", ()))
    if not missing or pre.get("omitted"):
        return ""
    steps = pre.get("steps", ())
    covered = {r for step in steps if step["line"] not in missing for r in step["roles"]}
    # Skipping a second turn is not the same as declaring the steps identical.
    # Keep the coordinates and ask the reader to verify the unapplied leads.
    if not {"start", "lookahead", "later_state", "transfer"} <= covered:
        return ""
    remaining = set(missing)
    for step in steps:
        if step["line"] in remaining:
            roles = set(step["roles"])
            if "control" not in roles or roles - {"control", "later_state"}:
                return ""
            remaining.remove(step["line"])
    if remaining:
        return ""
    for stage in segments.get("stages", ()):
        if stage.get("missing") and stage["stage"] not in ("precompute", "prior_control", "transfers"):
            return ""
        missing.update(stage.get("missing", ()))
    return final_review._locations(missing)


def _duplicate_controls(segments):
    """Allow only repeated, fully identical control-only snapshots to stay advisory."""
    pre = segments.get("precompute", {})
    missing = set(pre.get("missing", ()))
    if (not missing or pre.get("omitted")
            or any(stage.get("missing") and stage.get("stage") != "precompute"
                   for stage in segments.get("stages", ()))):
        return False
    steps = pre.get("steps", ())
    covered = [s for s in steps if s["line"] not in missing]
    if not {"start", "lookahead", "transfer"} <= {r for s in covered for r in s["roles"]}:
        return False
    # The displayed fields are a projection. Only the raw probe comparison
    # can certify that the previous physical row held the same idle level.
    shown = {s["line"]: s.get("fields") for s in covered if s["roles"] == ["control"]}
    return missing <= {s["line"] for s in steps if s["roles"] == ["control"]
                       and s.get("same_fields_as") == s["line"] - 1
                       and s.get("fields", {}).get("advance") == 1
                       and s["fields"] == shown.get(s["line"] - 1)}


def low_return(result):
    """Suppress a rewrite of a long answer for a standalone weak suggestion."""
    plan = result.get("edit_plan", {})
    if plan.get("characters", 0) < 1200 or _decisive(result):
        return False
    if (final_review._visibility(result) or review_focus.earlier_gap(result)
            or next(final_review._edge_hints(result), None)
            or result.get("index_claims", {}).get("conflicts")):
        return False
    gaps = list(final_review._gaps(result))
    if not gaps:
        return bool(result.get("packed_unresolved"))
    # A static location alone does not overturn a cited checker. Keep the warning.
    if not result.get("checker_anchors", {}).get("lines") or result.get("packed_hint"):
        return False
    count = len(gaps) - bool(final_review._checker(result))
    if not count:
        return True
    return (count == 1 and not result.get("handoffs", {}).get("check_lines")
            and not result.get("registers", {}).get("fields", {}).get("unchecked")
            and _duplicate_controls(result.get("segments", {})))


def decide(result, *, retry, remaining, seconds, started, hook):
    """Use actual local elapsed time. Never authorize a third submission."""
    validate(seconds, True)
    if seconds is None or not retry:
        return hook(result, retry, True, remaining=remaining)
    left = seconds - max(0.0, time.monotonic() - started)
    # If the exact check elaborated in an alternate generate scope, retain
    # the failed module-end result but price other findings independently.
    compiler = result.get("compilation", {})
    if (left < 150 and compiler.get("status") == "failed"
            and compiler.get("binding_scope_only") is True and not _decisive(result)
            and not final_review.feedback(dict(result, compilation={}), remaining=remaining)):
        warning = hook(result, False, True, remaining=remaining)
        warning["systemMessage"] = (
            warning.get("systemMessage", "") +
            " 模块末绑定失败。另一个生成作用域已静态通过，保留首稿并人工核实插入位置。"
        ).strip()
        return warning
    advisory = _advisory_only(result, left)
    if advisory:
        warning = hook(result, False, True, remaining=remaining)
        warning["systemMessage"] = (
            warning.get("systemMessage", "") + " 保留首稿，日志 " + advisory
            + " 的预计算与传输仍需核实。当前预算不为这些候选点重写长答卷。"
        ).strip()
        return warning
    if left < 150 and low_return(result):
        warning = hook(result, False, True, remaining=remaining)
        refs = final_review._locations(result.get("segments", {}).get("precompute", {}).get("missing", []))
        detail = " 核对日志 " + refs + " 的控制与归属。" if refs else ""
        warning["systemMessage"] = (warning.get("systemMessage", "") + detail +
                                    " 仅有待查提示，保留首稿，不请求整篇重写。").strip()
        return warning
    if left < 15 or (left < 60 and not _decisive(result)):
        warning = hook(result, False, True, remaining=remaining)
        if warning or final_review.feedback(result, remaining=remaining):
            warning["systemMessage"] = (
                warning.get("systemMessage", "") + " 复核时间有限，未请求重写。保留首稿，人工核实疑点。"
            ).strip()
        return warning
    # Zero calls and a short window are different. A short window can still
    # justify closing a concrete gap using evidence already in the transcript.
    short = left < 150
    # A view for this turn only. Keep the audit and the hook signature intact.
    if short:
        result = dict(result, _compact_turn=True,
                      _prefer_cited_checker=result.get("edit_plan", {}).get("characters", 0) >= 1200)
    response = hook(result, True, True, remaining=remaining)
    if response.get("decision") != "block":
        return response
    prefix = "复核剩余约 " + str(int(left)) + " 秒。"
    if short or remaining == 0:
        prefix += "只用已读证据，不再调用工具。"
        response["reason"] = response["reason"].replace(final_review.SPARE_CALL, "")
    else:
        prefix += "补查失败也计入次数，切勿重复复核。"
    response["reason"] = prefix + "不复述过程或重做推理。" + response["reason"]
    return response
