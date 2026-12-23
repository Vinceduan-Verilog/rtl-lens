"""Bounded, explicit pre-submission review of an agent's proposed evidence."""
import hashlib
import json
import re

import assertion_semantics
import assertion_witness
import edge_handoffs
import assertion_scope
import assertion_timing
import capture_review
import causal_segments
import chain_coverage
import chain_followup
import draft_bits
import final_review
import first_anomaly
import register_review
import review_digest
import review_edits
import review_focus
import review_checks
import verification_plan
from channel_review import CHANNEL_PATTERN
from evidence import on_final_edge
from sample_check import _number

_LIMIT = 9007199254740991
_LINE = {"type": "integer", "minimum": 1, "maximum": _LIMIT}
_LINES = {"type": "array", "items": _LINE, "minItems": 1, "maxItems": 32, "uniqueItems": True}
_FIELD = r"[A-Za-z_][A-Za-z0-9_]{0,63}"
SCHEMA = {
    "type": "object",
    "description": (
        "Use alone. A draft can locate static checker guards and callers. Verify actual enablement. "
        "Paste only relevant evidence, arithmetic and failure time. "
        "Pass cited physical log lines and actual consume_lines separately. "
        "Bind claimed unsigned values to raw fields with values. This cannot read your final reply."
    ),
    "additionalProperties": False,
    "minProperties": 1,
    "properties": {
        "brief": {"type": "boolean", "description": "Summarize routine checks. Retain gaps and risks."},
        "edits": review_edits.SCHEMA,
        "verification_plan": verification_plan.SCHEMA,
        "previous_draft": {"type": "string", "minLength": 1, "maxLength": 4096,
                           "description": "First submission, for comparing the revised draft on the same log."},
        "register_module": {"type": "string", "pattern": "^" + _FIELD + "$",
                            "description": "Exact RTL module declaring register addresses in the draft. "
                                           "Use the address decoder even if the SVA targets a different module."},
        "draft": {"type": "string", "minLength": 1, "maxLength": 4096,
                  "description": "Actual draft. Cite physical L3 or Markdown 日志行 | 时刻(ps) | 事件 "
                                 "with channel, exact field=value and changes. Include the checker "
                                 "and claimed evaluation time. Do not just pass a list of lines."},
        "anchor": dict(_LINE, description="First abnormal physical sample or confirmed FIFO acceptance. "
                       "Inspect segments for omitted downstream events. Use reverse for the selected crossing."),
        "first": first_anomaly.SCHEMA,
        "channels": {
            "type": "array", "minItems": 1, "maxItems": 16, "uniqueItems": True,
            "description": "Verify named acceptances independently, including multiple on one line. "
                           "Use default for bare valid/ready, b for bvalid/bready or b_fire, "
                           "term for term_valid/term_ready, write_beat for write_beat_paired.",
            "items": {
                "type": "object", "additionalProperties": False, "required": ["line", "channel"],
                "properties": {"line": _LINE, "channel": {
                    "type": "string", "pattern": "^" + CHANNEL_PATTERN + "$"
                }},
            },
        },
        "assertion": assertion_timing.SCHEMA,
        "scope": assertion_scope.SCHEMA,
        "module": {"type": "string", "pattern": "^" + _FIELD + "$",
                   "description": "Exact RTL module containing the primary SVA. Use to complete "
                                  "sample widths, constants and array indices from one small indexed file."},
        "assume_enabled": {"type": "boolean", "description": "Try missing simple disable iff "
                           "inputs as inactive. Conditional result only. Prefer explicit samples."},
        "fields": draft_bits.FIELDS_SCHEMA,
        "healthy": assertion_semantics.HEALTHY_SCHEMA,
        "lines": dict(_LINES, description="Physical log lines cited in the explanation."),
        "consume_lines": dict(_LINES, description="Proposed acceptance edges, not post-state rows."),
        "values": {
            "type": "array", "minItems": 1, "maxItems": 8,
            "items": {
                "type": "object", "required": ["line", "field", "value"],
                "additionalProperties": False,
                "properties": {
                    "line": _LINE,
                    "field": {"type": "string", "pattern": "^" + _FIELD + "$"},
                    "value": {"type": ["string", "integer"], "minimum": 0, "maximum": _LIMIT,
                              "maxLength": 258, "description": "Use strings for wide values."},
                },
            },
        },
    },
}


def _line(x):
    return type(x) is int and 1 <= x <= _LIMIT


def validate(args):
    args, _ = review_edits.resolve(args)
    if not isinstance(args, dict) or not args or args.keys() - SCHEMA["properties"].keys():
        raise ValueError("Provide one or more answer_review properties.")
    if "brief" in args and (type(args["brief"]) is not bool or len(args) == 1):
        raise ValueError("Use boolean brief with a review request.")
    if "verification_plan" in args:
        verification_plan.validate(args["verification_plan"])
    if "anchor" in args and not _line(args["anchor"]):
        raise ValueError("Use a positive physical anchor line.")
    if "first" in args:
        first_anomaly.validate(args["first"], args.get("anchor"))
    if "register_module" in args:
        name = args["register_module"]
        if not isinstance(name, str) or not re.fullmatch(_FIELD, name) or "draft" not in args:
            raise ValueError("Use one exact register_module and a draft.")
    if "previous_draft" in args:
        prev = args["previous_draft"]
        if "draft" not in args or not isinstance(prev, str) or not prev.strip() or len(prev) > 4096:
            raise ValueError("Include a draft and 1..4096 characters of previous_draft.")
    if "assertion" in args:
        assertion_timing.validate(args["assertion"])
    if "scope" in args:
        assertion_scope.validate(args["scope"])
        if not args.get("assertion", {}).get("property_text") and "draft" not in args:
            raise ValueError("Supply a primary assertion for the transaction scope.")
    if "module" in args and (not isinstance(args["module"], str)
                             or not re.fullmatch(_FIELD, args["module"])):
        raise ValueError("Use one exact RTL module name.")
    if "assume_enabled" in args and (type(args["assume_enabled"]) is not bool
                                     or "healthy" not in args):
        raise ValueError("Use boolean assume_enabled with a healthy sample.")
    if "module" in args and not (args.get("assertion", {}).get("property_text") or args.get("draft")):
        raise ValueError("Supply a property for declaration lookup.")
    if "fields" in args:
        draft_bits.validate(args["fields"])
    if "healthy" in args:
        assertion_semantics.validate(args["healthy"])
        if not args.get("assertion", {}).get("property_text") and "draft" not in args:
            raise ValueError("Supply assertion.property_text or a draft with one SVA.")
    if "channels" in args:
        channels = args["channels"]
        if not isinstance(channels, list) or not 1 <= len(channels) <= 16:
            raise ValueError("Provide 1..16 channel selections.")
        seen = set()
        for item in channels:
            if (not isinstance(item, dict) or item.keys() != {"line", "channel"}
                    or not _line(item["line"]) or not isinstance(item["channel"], str)
                    or not re.fullmatch(CHANNEL_PATTERN, item["channel"])):
                raise ValueError("Use a physical line and channel prefix.")
            seen.add((item["line"], item["channel"].lower()))
        if len(seen) != len(channels):
            raise ValueError("Duplicate line and channel.")
    if "draft" in args:
        text = args["draft"]
        if type(text) is not str or not 1 <= len(text) <= 4096 or not text.strip():
            raise ValueError("Provide 1..4096 characters from the answer draft.")
    for key in ("lines", "consume_lines"):
        if key in args:
            lines = args[key]
            if (not isinstance(lines, list) or not 1 <= len(lines) <= 32
                    or not all(map(_line, lines)) or len(set(lines)) != len(lines)):
                raise ValueError(f"{key} must be 1..32 distinct positive physical line numbers.")
    if len(args.get("consume_lines", [])) + len(args.get("channels", [])) > 32:
        raise ValueError("At most 32 combined consumption claims.")
    if "values" in args:
        values = args["values"]
        if not isinstance(values, list) or not 1 <= len(values) <= 8:
            raise ValueError("Provide 1..8 sampled values.")
        for claim in values:
            if not isinstance(claim, dict) or claim.keys() != {"line", "field", "value"}:
                raise ValueError("Each value requires only line, field and value.")
            key, value = claim["field"], claim["value"]
            if (not _line(claim["line"]) or not isinstance(key, str)
                    or not re.fullmatch(_FIELD, key)
                    or not ((type(value) is str and len(value) <= 258)
                            or (type(value) is int and 0 <= value <= _LIMIT))
                    or _number(value) is None):
                raise ValueError("Use a physical line, field name and a known unsigned value.")


def _values(records, claims):
    from consumption_review import _columns
    from numeric_evidence import numeric_diff

    answers = []
    for claim in claims:
        key = claim["field"]
        row = records.get(claim["line"])
        item = {"line": claim["line"], "field": key, "status": "unknown"}
        answers.append(item)
        if not row or row.get("weak_time_field") or row.get("unterminated"):
            continue
        try:
            _, fields = _columns(row["text"])
            observed = _number(fields.get(key))
        except (ValueError, RecursionError):
            continue
        if observed is None:
            continue
        diff = numeric_diff(claim["value"], fields[key])
        if diff:
            item.update(status="contradicted", numeric_diff=diff)
        else:
            item["status"] = "matched"
    return answers


def _read(capture, focus=()):
    window = capture_review.Window()
    # For self_check, select a contiguous slice around the actual cited rows.
    # Never splice distant records into a seemingly continuous CDC history.
    left = 0
    if focus:
        span = max(focus) - min(focus) + 1
        left = max(1, min(focus) - (512 - span) // 2)

    def visit(row):
        if not focus or (row["line"] is not None and left <= row["line"] < left + 512):
            window.visit(row)
        else:
            window.exclude(row)

    page = capture.query(tail=True, limit=1, visit=visit)
    if page["status"] == "stale" or not capture.fresh():
        return None
    raw = capture_review.eligible(capture)
    packet = window.packet(page) if raw else {}
    # Explicit row checks cannot trust a synthetic line number from a byte-only tail.
    rows = [r for r in window.trusted_rows() if r.get("line") is not None]
    tail = page.get("confidence", {}).get("unterminated")
    if tail and tail.get("possible_time"):
        rows = [dict(r, unterminated=True) if on_final_edge(tail, r["line"], r.get("time"))
                else r for r in rows]
    return packet, rows, page


def _evidence(data, lines, claims, result=None):
    from causal_gaps import audit
    from consumption_review import check

    packet, rows, page = data
    out = {}
    gaps = audit(packet, lines, result)
    if gaps:
        out["chain"] = gaps
    if claims:
        if page.get("partial") or page.get("time_unit") == "mixed":
            out["consumption"] = {"status": "inconclusive", "partial": True,
                                  "reason": "Resolve incomplete scans or mixed time units first."}
        else:
            out["consumption"] = check(rows, claims)
    return out


def _bounded(out, maximum):
    """Drop optional detail first, preserving every contrary status and exact field diff."""
    def fits():
        return len(json.dumps(out, ensure_ascii=False, separators=(",", ":")).encode()) <= maximum - 128

    if fits():
        return out
    out["reduced"] = []
    if "followup" in out:
        plan = out["followup"]
        out["reduced"].append("followup")
        for item in plan["items"]:
            item.pop("controls", None)
        while plan["items"] and not fits():
            plan["items"].pop()
            plan["omitted"] += 1
        if fits():
            return out
    if "final_checks" in out:
        checks = out["final_checks"]
        sites = checks.get("sites", [])
        checks["sites"] = [
            {k: site[k] for k in ("file", "line", "condition_line", "scope") if k in site}
            for site in sites[:1]
        ]
        checks["omitted"] = checks.get("omitted", 0) + max(0, len(sites) - 1)
        out["reduced"].append("final_checks")
        if fits():
            return out
    if "signal_mapping" in out:
        mapping = out["signal_mapping"]
        mapping["items"] = mapping["items"][:1]
        out["reduced"].append("signal_mapping")
        if fits():
            return out
    for key in ("early_state", "cdc_identity", "index_claims", "examples", "coverage", "prose", "bits", "inputs", "segments", "consistency",
                "assertion_scope", "chain", "registers", "revision", "candidates", "cdc_edges", "readback", "handoffs", "witness",
                "numbers", "table", "reverse", "consumption", "semantics", "assertion", "first",
                "verification_plan", "revision_delta", "assertion_edge", "field_ownership", "revision_integrity"):
        if key not in out:
            continue
        part = out[key]
        out[key] = {name: part[name] for name in (
            "status", "checked", "unchecked", "matched", "partial", "counts", "comparison",
            "offset_cycles", "evaluation_time", "conditional_failure_time", "claimed_time_matches",
            "observation_gaps", "index_check", "binding", "period_check", "first_sampled", "period_arithmetic", "reason", "operator_matches", "unresolved", "healthy",
            "omitted_issues", "omitted", "unit", "trigger_time", "risks", "conflicts", "recommendation", "excluded",
            "check_lines", "corrections", "missing_pre_times", "omitted_pre_times", "changed_test",
            "conditional_healthy", "synthetic", "tried", "triggered", "total",
            "missing", "anchor", "gate", "clock", "reset", "visibility", "earlier", "groups",
            "scenario", "expansion", "introduced", "retained", "no_longer_reported", "lost_primary",
            "missing_checker_count", "packed_unresolved", "missing_lines", "write", "consume", "limited",
        ) if name in part}
        if key == "candidates":
            risks = review_digest.candidate_risks(part)
            if risks:
                out[key]["items"] = risks
        out["reduced"].append(key)
        if fits():
            return out
    # Unreachable with current input bounds. Never let transport truncation imply success.
    return {"status": out["status"], "partial": True, "reduced": list(out),
            "scope": "Resubmit smaller independent claims for details."}


def trusted(data):
    """Use the same evidence boundary for live reviews and final answer files."""
    _, rows, page = data
    if page["partial"] or page["time_unit"] == "mixed":
        return {}
    tail = page.get("confidence", {}).get("unterminated")
    return {
        row["line"]: row for row in rows
        if row.get("time") and not row.get("weak_time_field")
        and not row.get("unterminated") and not row.get("clipped")
        and not on_final_edge(tail, row["line"], row["time"])
    }


def attach_checks(out, project, draft, rows):
    """Keep source candidates separate from observations and numeric verdicts."""
    if not project or not draft:
        return
    from failure_sites import for_draft

    checks = for_draft(project, draft, rows)
    if checks:
        out["final_checks"] = checks


def review(capture, args, maximum=14500, *, project=None):
    from answer_numbers import check

    args, receipt = review_edits.resolve(args)
    validate(args)
    data = _read(capture)
    if data is None:
        return {"status": "stale", "partial": True, "warnings": ["Reopen the capture."]}
    _, rows, page = data
    refs = args.get("lines", [])
    consume = args.get("consume_lines", [])
    values = args.get("values", [])
    claims = [{"line": n, "role": "consume"} for n in consume]
    claims.extend(dict(item, role="consume") for item in args.get("channels", []))
    anchor = args.get("anchor")
    timing = args.get("assertion")
    cited = sorted(set(refs) | {x["line"] for x in claims + values}
                   | ({anchor} if anchor else set()) | ({timing["line"]} if timing else set()))
    out = _evidence(data, cited, claims)
    if receipt:
        out["edit_receipt"] = receipt
    tail = page.get("confidence", {}).get("unterminated")
    reliable = not page["partial"] and page["time_unit"] != "mixed"
    live = trusted(data)
    draft_refs = chain_coverage.references(args.get("draft", ""))
    out["unverified_lines"] = sorted((set(cited) | set(draft_refs)) - live.keys())
    samples = list(live.values())
    if "draft" in args:
        from table_review import check as review_table

        out["draft_sha256"] = hashlib.sha256(args["draft"].encode("utf8")).hexdigest()
        import cdc_edges
        import revision_guard

        out["numbers"] = check(args["draft"])
        for name, inspect in (("cdc_edges", cdc_edges.review), ("readback", revision_guard.denials)):
            proof = inspect(args["draft"], samples)
            if proof:
                out[name] = proof
        if "|" in args["draft"]:
            table = review_table(args["draft"], samples)
            if table["tables"]:
                out["table"] = table
    selected = cited or draft_refs
    if anchor or (selected and data[0].get("sampled_cdc")):
        from reverse_transaction import trace

        unmapped = not (hasattr(capture, "chain_rules") or hasattr(capture, "event_rules"))
        reverse = trace(rows, selected, anchor=anchor) if reliable and unmapped else {}
        if anchor or reverse:
            out["reverse"] = reverse or {
                "status": "partial", "partial": True,
                "gaps": ["Need an unmapped log, reliable physical rows and a single time unit."],
            }
            # Never present the last observed crossing as if it belonged to the selected anchor.
            if "chain" in out:
                out["chain"]["selection"] = "Latest window hints only. Use reverse for the selected transaction."
    if values:
        out["values"] = _values(live, values)
    registers = register_review.for_drafts(
        project=project, module=args.get("register_module", args.get("module", "")), samples=samples
    )
    if "draft" in args:
        witness = assertion_witness.review(args["draft"], samples, page["time_unit"], args, rows)
        if witness:
            out["witness"] = witness
        handoffs = edge_handoffs.review(
            rows, samples, set(cited) | set(draft_refs), witness, chain_coverage._mentions(args["draft"])
        )
        if handoffs:
            out["handoffs"] = handoffs
        mapping = registers(args["draft"])
        if mapping:
            out["registers"] = mapping
    review_checks.attach(out, args.get("draft", ""), samples, page["time_unit"], rows, args,
                         args.get("previous_draft"))
    final_review.check(args, out, samples, rows, page["time_unit"], project=project)
    out["partial"] = True
    out["window"] = {"rows": len(rows), "time_unit": page["time_unit"],
                     "limited": bool(not reliable or page["matched"] > len(rows) or tail),
                     "provisional_tail": bool(tail)}
    if rows:
        out["window"].update(first=rows[0]["line"], last=rows[-1]["line"])
    if any(row.get("clipped") for row in rows):
        out["window"].update(limited=True, boundary="A sampled edge spans the review window.")
    if page.get("warnings"):
        out["window"]["warnings"] = [w[:160] for w in page["warnings"][:4]]
    if not reliable:
        reason = ("Incomplete scan or mixed time units. Physical-line claims are unverified. "
                  "Attach a bounded single-unit log and cite its new lines.")
        out["window"]["reason"] = reason
        if timing:
            out["assertion"]["reason"] = reason
        if "reverse" in out:
            out["reverse"]["gaps"] = [reason]
    elif set(cited).difference(r["line"] for r in rows):
        out["window"]["reason"] = "Some citations are outside the last 512 rows or missing."
    if reliable and not (hasattr(capture, "chain_rules") or hasattr(capture, "event_rules")):
        from answer_audit import _separate
        visible = "\n".join(_separate(args.get("draft", ""))[0])
        review_focus.sample_checks(out, visible, samples)
        first = first_anomaly.review(rows, samples, args, limited=out["window"]["limited"])
        if first:
            out["first"] = first
        route = causal_segments.review(rows, args, out, samples)
        if route:
            out["segments"] = route
    elif "first" in args:
        out["first"] = dict(status="unknown", partial=True, earlier=[],
                            reason="Use a reliable unmapped single-unit capture.")
    if reliable and "draft" in args:
        coverage = chain_coverage.review(rows, args, out)
        if coverage:
            out["coverage"] = coverage
            followup = chain_followup.plan(samples, args, out, raw=rows)
            if followup:
                out["followup"] = followup
    review_checks.ownership(out, args.get("draft", ""), samples, project,
                            args.get("register_module", args.get("module", "")))
    review_focus.indexed(out, project, args.get("draft", ""), samples,
                         args.get("register_module", args.get("module", "")))
    if "previous_draft" in args:
        from answer_audit import compare_drafts

        out["revision"] = compare_drafts(
            args["previous_draft"], args["draft"], samples, registers, page["time_unit"], rows, args,
            project, out.get("index_claims"),
        )
    if project and samples:
        import signal_mapping
        mapping = signal_mapping.review(project, args.get("draft", ""), samples, args)
        if not mapping and not args.get("draft") and not args.get("assertion") and selected:
            mapping = signal_mapping.trace(project, [live[n] for n in selected if n in live],
                                           args.get("module", ""))
        if mapping:
            out["signal_mapping"] = mapping
    attach_checks(out, project, args.get("draft"), rows if reliable else [])
    final_review.summarize(args, out)
    out["scope"] = (
        "Draft and supplied claims only. Line references are not proof. Check identity, "
        "time, pre-edge acceptance, next state and the first enabled checker. "
        "Correct conflicts and name unobserved steps. No automatic access to the final answer."
    )
    return _bounded(review_digest.shorten(out) if args.get("brief") else out, maximum)


def supplement(capture, steps, result, maximum):
    """Keep primary verdict and full issue counts. Never rescan a large log implicitly."""
    if (result["status"] == "stale" or not capture_review.eligible(capture)
            or capture.summary()["bytes"] > capture_review._AUTO_BYTES):
        return
    lines = [s["line"] for s in steps]
    if max(lines) - min(lines) >= 512:
        result["review_evidence_omitted"] = "Citations span more than 512 rows."
        return
    data = _read(capture, lines)
    if data is None:
        result.clear()
        result.update(status="stale", partial=True, timeline=[], warnings=["Reopen the capture."])
        return
    review_data = _evidence(data, lines, steps, result)
    candidate = dict(result, review_evidence=review_data)
    if review_data and len(json.dumps(candidate, ensure_ascii=False, separators=(",", ":")).encode()) < maximum - 120:
        result["review_evidence"] = review_data
