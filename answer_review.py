"""Bounded, explicit pre-submission review of an agent's proposed evidence."""
import json
import re

import capture_review
from evidence import on_final_edge
from sample_check import _number

_LIMIT = 9007199254740991
_LINE = {"type": "integer", "minimum": 1, "maximum": _LIMIT}
_LINES = {"type": "array", "items": _LINE, "minItems": 1, "maxItems": 32, "uniqueItems": True}
_FIELD = r"[A-Za-z_][A-Za-z0-9_]{0,63}"
SCHEMA = {
    "type": "object",
    "description": (
        "Use alone before submitting. Paste short factual sentences from the draft. "
        "Pass cited physical log lines and actual consume_lines separately. "
        "Bind claimed unsigned values to raw fields with values. This cannot read your final reply."
    ),
    "additionalProperties": False,
    "minProperties": 1,
    "properties": {
        "draft": {"type": "string", "minLength": 1, "maxLength": 4096},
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
    if not isinstance(args, dict) or not args or args.keys() - SCHEMA["properties"].keys():
        raise ValueError("Use answer_review with draft, lines, consume_lines or values.")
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


def _read(capture):
    window = capture_review.Window()
    page = capture.query(tail=True, limit=1, visit=window.visit)
    if page["status"] == "stale" or not capture.fresh():
        return None
    raw = capture_review.eligible(capture)
    packet = window.packet(page) if raw else {}
    # Explicit row checks cannot trust a synthetic line number from a byte-only tail.
    rows = [r for r in window.rows if r.get("line") is not None]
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


def review(capture, args):
    from answer_numbers import check

    validate(args)
    data = _read(capture)
    if data is None:
        return {"status": "stale", "partial": True, "warnings": ["Reopen the capture."]}
    _, rows, page = data
    refs = args.get("lines", [])
    consume = args.get("consume_lines", [])
    values = args.get("values", [])
    cited = sorted(set(refs) | set(consume) | {x["line"] for x in values})
    claims = [{"line": n, "role": "consume"} for n in consume]
    out = _evidence(data, cited, claims)
    tail = page.get("confidence", {}).get("unterminated")
    reliable = not page["partial"] and page["time_unit"] != "mixed"
    live = {
        row["line"]: row for row in rows
        if reliable and row.get("time") and not row.get("weak_time_field")
        and not row.get("unterminated")
        and not on_final_edge(tail, row["line"], row["time"])
    }
    out["unverified_lines"] = [n for n in cited if n not in live]
    if "draft" in args:
        out["numbers"] = check(args["draft"])
    if values:
        out["values"] = _values(live, values)
    conflicts = (out.get("numbers", {}).get("status") == "contradicted"
                 or out.get("consumption", {}).get("status") == "contradicted"
                 or any(x["status"] == "contradicted" for x in out.get("values", [])))
    out["status"] = "contradicted" if conflicts else "review_required"
    out["partial"] = True
    out["window"] = {"rows": len(rows), "time_unit": page["time_unit"],
                     "limited": bool(not reliable or page["matched"] > len(rows) or tail),
                     "provisional_tail": bool(tail)}
    out["scope"] = (
        "Draft and supplied claims only. Line references are not proof. Check identity, "
        "time, pre-edge acceptance, next state and the first enabled checker. "
        "Correct conflicts and name unobserved steps. No automatic access to the final answer."
    )
    return out


def supplement(capture, steps, result, maximum):
    """Keep primary verdict and full issue counts. Never rescan a large log implicitly."""
    if (result["status"] == "stale" or not capture_review.eligible(capture)
            or capture.summary()["bytes"] > capture_review._AUTO_BYTES):
        return
    data = _read(capture)
    if data is None:
        result.clear()
        result.update(status="stale", partial=True, timeline=[], warnings=["Reopen the capture."])
        return
    review_data = _evidence(data, [s["line"] for s in steps], steps, result)
    candidate = dict(result, review_evidence=review_data)
    if review_data and len(json.dumps(candidate, ensure_ascii=False, separators=(",", ":")).encode()) < maximum - 120:
        result["review_evidence"] = review_data
