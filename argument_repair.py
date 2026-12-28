"""Lossless, single-call recovery for selected MCP requests on unmapped logs."""

import json


# Bound validation work and the number of proposed calls even on a 1 MiB request.
_MAX_BATCHES = 16


def _review_module(name, args):
    """Accept just one misplaced module name without changing any evidence."""
    if name != "transaction_chain" or set(args) != {"answer_review"}:
        return args, False
    review = args["answer_review"]
    spec = review.get("assertion") if isinstance(review, dict) else None
    if not isinstance(spec, dict) or "module" not in spec:
        return args, False
    nested = dict(spec)
    module = nested.pop("module")
    if not isinstance(module, str):
        raise ValueError("Use a single RTL module name at answer_review.module.")
    if "module" in review and review["module"] != module:
        raise ValueError("Conflicting modules. Keep one name at answer_review.module.")
    return {"answer_review": dict(review, module=module, assertion=nested)}, True


def _batches(name, args):
    """Split only independent items. Never infer a missing primary line or coerce a type."""
    if name == "snippet" and "windows" not in args:
        also = args.get("also")
        context = args.get("context", 3)
        if "line" not in args or not isinstance(also, list) or not also or type(context) is not int:
            return None
        wide = context > 24
        if not wide and len(also) <= 5:
            return None
        size = 1 if wide else 6
        if len(also) + 1 > size * _MAX_BATCHES:
            raise ValueError(f"Split snippet into calls of {size} source line(s) each.")
        anchors = [args["line"], *also]
        common = {k: v for k, v in args.items() if k != "also"}
        batches = []
        for i in range(0, len(anchors), size):
            batch = dict(common, line=anchors[i])
            others = anchors[i + 1 : i + size]
            if others:
                batch["also"] = others
            batches.append(batch)
        reason = "One line per call preserves context > 24." if wide else "At most five also lines."
        return reason, len(anchors), size, batches

    if name == "transaction_chain" and set(args) == {"answer_review"}:
        review = args["answer_review"]
        values = review.get("values") if isinstance(review, dict) else None
        if not isinstance(values, list) or len(values) <= 8:
            return None
        if len(values) > 8 * _MAX_BATCHES:
            raise ValueError("Split answer_review.values into groups of at most eight claims.")
        # Do not echo the draft (up to 4096 characters) in every continuation.
        batches = [{"answer_review": dict(review, values=values[:8])}]
        batches.extend(
            {"answer_review": {"values": values[i : i + 8]}}
            for i in range(8, len(values), 8)
        )
        reason = (
            "First eight values and all other review fields submitted together. "
            "Next calls check remaining values only. No combined verdict."
        )
        return reason, len(values), 8, batches
    return None


def _fits(out, maximum):
    return len(json.dumps(out, ensure_ascii=False, separators=(",", ":")).encode()) <= maximum


def _raw_window(capture, args, maximum, *, can_scan):
    """Resolve an exact physical position in one bounded prefix without creating a ledger."""
    options = dict(args)
    line = options.pop("from_line")
    try:
        anchor = capture.locate((0, 1), line)
    except ValueError as exc:
        advice = (
            "Use transaction_trace and follow its next_call until the line is scanned."
            if can_scan else "Check the physical line or narrow the time range or terms in trace_events."
        )
        raise ValueError("No readable record at from_line in the first window. " + advice) from exc
    except OSError:
        out = dict(
            capture.summary(), status="stale", rows=[], matched=0, partial=True,
            truncated=False, time_unit="", warnings=["Capture changed. Reopen the service."],
        )
    else:
        out = capture.query(anchor=anchor, **options)
    if out["status"] == "stale":
        capture.focus_search = None
        out["freshness"] = {"status": "stale", "checked": 1}
        return out
    if not any(options.get(k) for k in ("terms", "start", "end")):
        if not out["rows"] or out["rows"][0]["line"] != line:
            raise ValueError("No readable record at from_line. Check the physical log line.")
    out.update(
        from_line=line,
        partial=True,
        freshness={"status": "verified", "checked": 1},
        argument_repair={
            "reason": "No transaction scan. Read a raw window only, starting at from_line.",
            "from_line": line,
        },
    )
    if not _fits(out, maximum):
        raise ValueError("Raw window exceeds the response budget. Reduce limit.")
    return out


def call(reader, name, args, invoke, validate, maximum):
    """Execute at most one tool and give the caller every unexecuted, validated batch."""
    if not isinstance(args, dict):
        return invoke(reader, name, args)
    if name == "trace_events" and "from_line" in args and not args.get("tail"):
        capture = reader.capture
        scan = getattr(capture, "transaction_scan", None)
        if scan is None and not getattr(capture, "store", None):
            validate(name, args, observed=True)
            selected = getattr(reader, "lean_tools", None)
            return _raw_window(
                capture, args, maximum, can_scan=selected is None or "transaction_trace" in selected
            )
    args, moved = _review_module(name, args)
    correction = "Used assertion.module as answer_review.module."
    plan = _batches(name, args)
    if plan is None:
        out = invoke(reader, name, args)
        if not moved or out.get("status") == "stale" or out.get("freshness", {}).get("status") == "stale":
            return out
        result = dict(out, argument_repair=dict(reason=correction, next_calls=[]))
        if not _fits(result, maximum):
            raise ValueError("Move assertion.module to answer_review.module to fit the response budget.")
        return result
    reason, total, size, batches = plan
    if moved:
        reason = correction + " " + reason
    try:
        for batch in batches:
            validate(name, batch, observed=True)
    except ValueError as exc:
        # A retry for a single invalid sub-batch would lose the rest of the request.
        raise ValueError(str(exc)) from exc
    rest = [{"name": name, "arguments": batch} for batch in batches[1:]]
    repair = dict(
        reason=reason, total=total, processed=size, remaining=total - size, next_calls=rest,
    )
    extra = dict(partial=True, argument_repair=repair, next_call=rest[0])
    error = "Evidence and follow-up calls exceed the response budget. Submit smaller batches."
    if not _fits(extra, maximum):
        raise ValueError(error)
    out = invoke(reader, name, batches[0])
    if out.get("status") == "stale" or out.get("freshness", {}).get("status") == "stale":
        return out
    if "next_call" in out or ("text" if name == "snippet" else "values") not in out:
        raise ValueError("First batch unavailable. Submit smaller batches separately.")
    result = dict(out, **extra)
    if not _fits(result, maximum):
        raise ValueError(error)
    return result
