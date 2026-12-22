"""Bound requests for another model turn. This hook cannot kill a remote turn."""

import time

import final_review


def validate(seconds, close_loop):
    if seconds is not None and (not close_loop or type(seconds) is not int
                                or not 0 <= seconds <= 86400):
        raise ValueError("Use --review-seconds 0..86400 with --claude-stop --close-loop.")


def _decisive(result):
    if (result.get("conflicts") or result.get("mapping_hint")
            or result.get("primary", {}).get("concurrency") or final_review._concurrent(result)):
        return True
    gaps = result.get("segments", {}).get("visibility", {}).get("gaps", [])
    return any(g.get("code") in ("conflicting_wait", "conflicting_accept") for g in gaps)


def decide(result, *, retry, remaining, seconds, started, hook):
    """Use actual local elapsed time. Never authorize a third submission."""
    validate(seconds, True)
    if seconds is None or not retry:
        return hook(result, retry, True, remaining=remaining)
    left = seconds - max(0.0, time.monotonic() - started)
    if left < 15 or (left < 60 and not _decisive(result)):
        warning = hook(result, False, True, remaining=remaining)
        if warning or final_review.feedback(result, remaining=remaining):
            warning["systemMessage"] = (
                warning.get("systemMessage", "") + " 复核时间有限，未请求重写。保留首稿，人工核实疑点。"
            ).strip()
        return warning
    # Zero calls and a short window are different. A short window can still
    # justify closing a concrete gap using evidence already in the transcript.
    response = hook(result, True, True, remaining=remaining)
    if response.get("decision") != "block":
        return response
    short = left < 150
    prefix = "复核剩余约 " + str(int(left)) + " 秒。"
    if short or remaining == 0:
        prefix += "只用已读证据，不再调用工具。"
        response["reason"] = response["reason"].replace(final_review.SPARE_CALL, "")
    else:
        prefix += "补查失败也计入次数，切勿重复复核。"
    response["reason"] = (
        prefix + "请合并重复叙述，保持原有证据行及断言，勿复述复核过程。"
        + response["reason"]
    )
    return response
