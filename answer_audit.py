"""Audit exact final text locally or from Claude Code's Stop event. No writes."""

import hashlib
import json
import re
import sys
import time
import review_time
from collections import Counter

import answer_consistency
import answer_numbers
import answer_review
import assertion_candidates
import assertion_witness
import edge_handoffs
import cdc_edges
import review_preserve
import revision_guard
import assertion_scope
import assertion_examples
import causal_segments
import chain_coverage
import draft_bits
import draft_numbers
import evidence
import final_review
import compile_review
import review_edits
import review_focus
import review_checks
import packed_recompute
import signal_mapping
import first_anomaly
import register_review
import table_review
import verification_plan

_MAX = 32768
_LIMIT = 4096
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_DECLARATION = re.compile(r"(?ms)^\s*property\s+([A-Za-z_]\w*)\s*;.*?\bendproperty\b")
_BINDING = re.compile(r"\bassert\s+property\s*\(\s*([A-Za-z_]\w*)\s*\)")
_EXAMPLE = re.compile(r"(?:不要写成|不应写成|不能这么写|不要用|不应使用|示例|举例|反例|错例|误写|假设|例如|example|hypothetical|incorrect|wrong)", re.I)


def _primary(body):
    code = re.sub(r"//[^\n]*|/\*.*?\*/", " ", body, flags=re.S)
    props = list(_DECLARATION.finditer(code))
    bindings = _BINDING.findall(code)
    count = len(re.findall(r"\bassert\s+property\b", code))
    if not props:
        return code.strip() if count <= 1 else ""
    if count == 0 and len(props) == 1:
        return props[0][0].strip()
    if count == 1 and len(bindings) == 1:
        matches = [m[0].strip() for m in props if m[1] == bindings[0]]
        if len(matches) == 1:
            return matches[0]
    return ""


def _separate(text):
    """Never read examples in code fences as prose, even across review chunks."""
    lines, properties, pending = [], [], []
    mark = None
    label = ""
    rejected = False
    example = False
    for n, line in enumerate(text.splitlines(), 1):
        if not mark and line.strip() and not _FENCE.match(line) and not line.lstrip().startswith(">"):
            label = line
        if mark:
            if line.strip().startswith(mark) and not line.strip().strip(mark[0]):
                body = "\n".join(pending)
                if start and not example and not rejected and ("|->" in body or "|=>" in body):
                    properties.append((start, _primary(body)))
                mark = None
                label = ""
            else:
                pending.append(line)
            lines.append("")
        elif (fence := _FENCE.match(line)):
            mark = fence[1]
            rejected = assertion_candidates._negative_header([label])
            start = n + 1 if fence[2].strip().lower() in ("", "sv", "sva", "systemverilog", "verilog") else None
            pending = []
            lines.append("")
        elif line.lstrip().startswith(">") or line.startswith(("    ", "\t")):
            lines.append("")
        elif _EXAMPLE.search(line) and (line.rstrip().endswith((":", "：")) or line.startswith("#")):
            example = True
            lines.append("")
        elif example and line.strip() and not line.startswith("#"):
            lines.append("")
        else:
            example = False
            lines.append(line)
    if not properties and not mark:
        # A single plain assertion is also accepted by the MCP draft checker.
        body = "\n".join(lines).strip()
        if (len(body) <= 1024 and re.match(r"(?:\w+\s*:\s*)?assert\s+property\b", body)
                and len(re.findall(r"\|[-=]>", body)) == 1):
            primary = _primary(body)
            if primary:
                properties.append((next(i for i, line in enumerate(lines, 1) if line.strip()), primary))
    return lines, properties, bool(mark)


def _chunks(lines, skipped):
    """Repeat table headers on continuation pages, preserving original line numbers."""
    rows, positions = [], []
    size = 0
    header = None
    for index, line in enumerate(lines, 1):
        if len(line) > _LIMIT:
            skipped.append(index)
            line = ""
        cells = table_review._cells(line)
        if not cells:
            header = None
        elif index > 1 and all(re.fullmatch(r":?-+:?", item) for _, item in cells):
            prev = lines[index - 2]
            if len(table_review._cells(prev)) == len(cells):
                header = (index - 1, index)
        if rows and size + len(line) > _LIMIT:
            yield "\n".join(rows), positions
            rows, positions = [], []
            size = 0
            if header:
                first, rule = header
                prefix = [lines[first - 1], lines[rule - 1]]
                length = sum(len(x) + 1 for x in prefix)
                if length - 1 > _LIMIT or (index != rule and length + len(line) > _LIMIT):
                    skipped.append(index)
                    continue
                rows, positions = prefix, [first, rule]
                size = length
                if index == rule:
                    continue
        rows.append(line)
        positions.append(index)
        size += len(line) + 1
    if rows:
        yield "\n".join(rows), positions


def _checks(part, samples):
    return {
        "numbers": answer_numbers.check(part),
        "bits": draft_bits.review(part),
        "arithmetic": draft_numbers.review(part),
        "table": table_review.check(part, samples),
        "consistency": answer_consistency.check(part, samples),
        "cdc_edges": cdc_edges.review(part, samples) or {"issues": []},
        "readback": revision_guard.denials(part, samples) or {"issues": []},
    }


def _check_text(text):
    if not isinstance(text, str) or not text.strip() or len(text) > _MAX:
        raise ValueError("Expected 1..32768 characters of final answer text.")


def _inspect(text, samples, check_registers, unit=None, rows=None, args=None, previous=None):
    _check_text(text)
    lines, properties, unclosed = _separate(text)
    claims, skipped, seen, table_refs = [], [], {}, set()
    totals = {}
    unresolved = []
    packed_hint = ""
    conflicts = 0
    for part, positions in _chunks(lines, skipped):
        if not part.strip():
            continue
        mentions = chain_coverage._mentions(part)
        for n, contexts in mentions.items():
            seen.setdefault(n, []).extend(contexts)
        for _, labels, cells in table_review._tables(part):
            if cells and len(labels) == len(cells):
                for title, (_, cell) in zip(labels, cells):
                    if table_review._LINE.fullmatch(title.replace(" ", "")):
                        table_refs.update(n for n in table_review._references(cell) or () if n in mentions)
        for kind, report in _checks(part, samples).items():
            if kind == "bits":
                unresolved.extend(positions[n-1] for n in report.get("packed_unresolved", [])
                                  if type(n) is int and 1 <= n <= len(positions))
                for item in report["issues"]:
                    packed_hint = packed_hint or packed_recompute.hint(item)
            counts = totals.setdefault(kind, dict(checked=0, unchecked=0, conflicts=0))
            for key in ("checked", "unchecked"):
                counts[key] += report.get(key, 0)
            found = len(report["issues"]) + report.get("omitted_issues", 0)
            conflicts += found
            counts["conflicts"] += found
            for issue in report["issues"]:
                if len(claims) >= 16:
                    break
                n = issue.get("line")
                index = positions[n-1] if type(n) is int and 0 < n <= len(positions) else None
                claims.append(dict(issue, check=kind, line=index))
    witness = assertion_witness.review(text, samples, unit, args=args, context=rows)
    if witness:
        found = witness["conflicts"]
        totals["witness"] = dict(checked=witness["checked"], unchecked=witness["unchecked"],
                                 conflicts=found)
        conflicts += found
        for issue in witness["issues"][:16-len(claims)]:
            claims.append(dict(issue, check="witness"))
    registers = check_registers("\n".join(lines))
    if registers:
        found = len(registers["issues"]) + registers.get("omitted_issues", 0)
        totals["registers"] = dict(checked=registers["checked"], unchecked=registers["unchecked"],
                                   conflicts=found)
        conflicts += found
        for issue in registers["issues"][:16-len(claims)]:
            claims.append(dict(issue, check="registers"))
    result = dict(status="contradicted" if conflicts else "review_required",
                  draft_sha256=hashlib.sha256(text.encode("utf8")).hexdigest(),
                  checks=totals, conflicts=conflicts, issues=claims, omitted_issues=conflicts-len(claims),
                  partial=True, skipped_lines=skipped[:16], unclosed_fence=unclosed,
                  scope="Explicit numeric claims and candidate stages only. No proof of correctness. "
                        "Counts may overlap. Check the exact final text again after edits.")
    if witness:
        result["witness"] = witness
    if registers:
        result["registers"] = registers
    candidates = assertion_candidates.review(text)
    if candidates:
        result["candidates"] = candidates
    if properties:
        start, primary = properties[0]
        result["primary"] = dict(line=start, blocks=len(properties),
                                 assertion_scope=assertion_scope.review(primary, {}) if 0 < len(primary) <= 1024
                                 else {"status": "unknown"})
        if 0 < len(primary) <= 1024:
            probe = assertion_examples.review(primary)
            if probe.get("scenario") == "concurrent_nonmember":
                result["primary"]["concurrency"] = probe
    if unresolved:
        result["packed_unresolved"] = unresolved[:8]
        refs = "、".join("L" + str(n) for n in unresolved[:3])
        packed_hint = packed_hint or f"答卷 {refs} 的打包预测缺少完整位宽，逐段核算或标注未核实。"
    if packed_hint:
        result["packed_hint"] = packed_hint
    review_checks.attach(result, text, samples, unit, rows, args, previous)
    review_preserve.anchor(result, lines)
    return result, lines, seen, table_refs


def _identity(issue, candidates=None):
    """Ignore Markdown layout, but never merge distinct observed rows or bad values."""
    sample = review_checks.sample_key(issue)
    if sample is not None:
        return sample
    body = {k: v for k, v in issue.items() if k not in ("line", "column")}
    if candidates and body.get("candidate_line") in candidates:
        body["candidate"] = candidates[body.pop("candidate_line")]
    if body.get("kind") == "register_address":
        return ("register", body["name"], register_review._address(body["claimed"]), body["actual"])
    if "quote" in body:
        body["quote"] = " ".join(body["quote"].split())
    return json.dumps(body, sort_keys=True)


def _candidates(report, text):
    # Candidate positions are useful for navigation but change on an unrelated edit.
    if not any("candidate_line" in issue for issue in report["issues"]):
        return {}
    return {line: " ".join(body.split())
            for line, body, reason in assertion_candidates._extract(text) if not reason}


def _difference(old, new, samples, previous, text):
    before, _, prior, _ = old
    after, _, current, _ = new
    prior_blocks, blocks = _candidates(before, previous), _candidates(after, text)
    remaining = Counter(_identity(issue, prior_blocks) for issue in before["issues"])
    additions = []
    for issue in after["issues"]:
        key = _identity(issue, blocks)
        if remaining[key]:
            remaining[key] -= 1
        else:
            additions.append(issue)
    lost = sorted(prior.keys() - current.keys())
    lost_primary = "primary" in before and "primary" not in after
    limited = any(v.get("omitted_issues") or v.get("witness", {}).get("omitted")
                  or review_checks.incomplete(v)
                  or v["unclosed_fence"] or v["skipped_lines"] or v.get("index_claims", {}).get("limited")
                  for v in (before, after))
    # Truncation can hide prior occurrences of an issue. Never promote such
    # differences to confirmed additions or silently treat deletion as repair.
    guard = revision_guard.compare(before, after, prior, current, samples)
    review = (lost_primary or lost or guard["missing_matches"] or guard["added_candidates"]
              or guard["removed_candidates"] or guard["limited"]
              or after.get("revision_delta", {}).get("missing")
              or after.get("revision_integrity", {}).get("missing"))
    status = "inconclusive" if limited else (
        "contradicted" if additions else "inspect" if review else "compared"
    )
    delta = dict(status=status, partial=True, guard=guard, previous_sha256=before["draft_sha256"],
                 current_sha256=after["draft_sha256"],
                introduced=None if limited else len(additions),
                retained=None if limited else len(after["issues"]) - len(additions),
                no_longer_reported=None if limited else sum(remaining.values()),
                new_issues=[] if limited else additions[:4],
                lost_primary=lost_primary, lost_references=lost[:12],
                omitted_references=max(0, len(lost)-12),
                scope="Reported findings only. A changed claim can look new. "
                      "Removed findings do not prove a correction. Check omissions manually.")
    review_preserve.compare(delta, old[1], new[1], samples)
    if not limited:
        dropped = review_focus.lost_times("\n".join(old[1]), "\n".join(new[1]), samples)
        if dropped:
            delta.update(missing_pre_times=dropped[:8], omitted_pre_times=max(0, len(dropped) - 8))
        change = verification_plan.changed_test(previous, text)
        if change:
            delta["changed_test"] = change
        if (change or dropped) and delta["status"] == "compared":
            delta["status"] = "inspect"
    delta["recommendation"] = revision_guard.decision(delta)
    return delta


def compare_drafts(previous, current, samples, check_registers, unit=None, rows=None, args=None,
                   project=None, current_index=None):
    old = _inspect(previous, samples, check_registers, unit, rows)
    new = _inspect(current, samples, check_registers, unit, rows, args, previous)
    context = args or {}
    module = context.get("register_module", context.get("module", ""))
    review_checks.ownership(old[0], previous, samples, project, module)
    review_checks.ownership(new[0], current, samples, project, module)
    if project is not None:
        review_focus.indexed(old[0], project, previous, samples, module)
        review_focus.record(new[0], current_index)
    delta = _difference(old, new, samples, previous, current)
    delta["edits"] = review_edits.changes(previous, current)
    return delta


def _indexed_checks(result, path, text, rows, samples, previous=None, old=None, module=""):
    """Optional, operator-selected index. An unavailable index must not hide numeric conflicts."""
    import sqlite3
    import time
    from navigate import Reader

    try:
        try:
            reader = Reader(path)
        except TypeError as exc:
            raise ValueError("Malformed checker index metadata.") from exc
        try:
            deadline = time.monotonic() + 2
            reader.db.execute("PRAGMA busy_timeout=300")
            reader.db.set_progress_handler(lambda: int(time.monotonic() > deadline), 5000)
            reader.db.execute("BEGIN")
            reader.check_ready()
            mapping = signal_mapping.review(reader, text, samples)
            if mapping:
                result["signal_mapping"] = mapping
                hint = signal_mapping.hint(mapping)
                if hint:
                    result["mapping_hint"] = hint
            answer_review.attach_checks(result, reader, text, rows)
            review_checks.ownership(result, text, samples, reader, module)
            review_focus.indexed(result, reader, text, samples, module)
            if old:
                review_checks.ownership(old[0], previous, samples, reader, module)
                review_focus.indexed(old[0], reader, previous, samples, module)
        finally:
            reader.db.close()
    except (sqlite3.Error, OSError, ValueError, KeyError):
        result["final_checks"] = {"status": "unavailable", "sites": [],
                                  "reason": "Check index readiness and source freshness."}


def audit(text, capture, *, previous=None, checker_db=None, **options):
    _check_text(text)
    if capture.summary()["format"] not in ("log", "jsonl"):
        raise ValueError("Choose a text or JSONL capture.")
    data = answer_review._read(capture)
    if data is None:
        raise ValueError("The capture changed during review.")
    live = answer_review.trusted(data)
    _, rows, page = data
    samples = list(live.values())
    registers = register_review.for_drafts(samples=samples, **options)
    current = _inspect(text, samples, registers, page["time_unit"], rows, previous=previous)
    result, lines, seen, table_refs = current
    result["unverified_lines"] = sorted(seen.keys() - live.keys())[:32]
    result["window"] = dict(trusted=len(live), unit=page["time_unit"],
                            limited=bool(page.get("partial") or page["matched"] > len(live)))
    old = (_inspect(previous, samples, registers, page["time_unit"], rows)
           if previous is not None else None)
    if not (hasattr(capture, "chain_rules") or hasattr(capture, "event_rules")):
        review_focus.sample_checks(result, "\n".join(lines), samples)
    if live and (seen or result.get("witness")):
        handoffs = edge_handoffs.review(rows, samples, seen, result.get("witness"), seen)
        if handoffs:
            result["handoffs"] = handoffs
    if live and seen:
        first = first_anomaly.review(rows, samples, {}, draft="\n".join(lines),
                                     limited=result["window"]["limited"])
        if first:
            result["first"] = first
        if previous is None:
            facts, clipped = revision_guard.matches(seen, samples)
            anchors = sorted(set(n for n, _ in facts))
            if anchors:
                result["anchors"] = dict(lines=anchors[:4] + anchors[4:][-4:],
                                         limited=clipped or len(anchors) > 8,
                                         scope="Matching cited assignments only. Recheck causality.")
        # Prefer table citations for selecting a route, retaining prose on every cited edge.
        refs = {n: seen[n] for n in table_refs} if table_refs else seen
        route = causal_segments.review(rows, {}, {}, samples, references=refs, contexts=seen)
        if route:
            result["segments"] = route
    if checker_db is not None:
        _indexed_checks(result, checker_db, text, rows if live else [], samples, previous, old,
                        options.get("module", ""))
    if checker_db is None or result.get("final_checks", {}).get("status") == "unavailable":
        if "field_ownership" not in result:
            review_checks.ownership(result, text, samples)
        if old and "field_ownership" not in old[0]:
            review_checks.ownership(old[0], previous, samples)
    if old:
        result["revision"] = _difference(old, current, samples, previous, text)
        result["revision"]["edits"] = review_edits.changes(previous, text)
    review_edits.plan(result, text)
    compilation = compile_review.audit(text, checker_db)
    if compilation:
        result["compilation"] = compilation
        if compilation.get("status") == "failed":
            result["status"] = "contradicted"
    if not capture.fresh():
        raise ValueError("The capture changed during review.")
    return result


def _feedback(result, *, remaining=None):
    return final_review.feedback(result, remaining=remaining)


def _hook(result, retry, close_loop=False, *, remaining=None):
    decision = final_review.stop_decision(result, retry, close_loop, remaining=remaining)
    if decision is not None:
        return decision
    if not result["conflicts"]:
        warnings = []
        if result.get("compilation", {}).get("status") in ("failed", "unavailable", "inconclusive"):
            warnings.append("SVA compilation failed or remains unconfirmed.")
        if (result["skipped_lines"] or result["unclosed_fence"] or result["window"]["limited"]
                or result["unverified_lines"]):
            warnings.append("Some lines or log evidence could not be checked.")
        candidate = result.get("candidates", {})
        if candidate.get("unchecked", 0) > candidate.get("excluded", 0):
            warnings.append("Some candidate assertions remain unchecked.")
        if (result.get("witness", {}).get("unchecked")
                or result.get("registers", {}).get("fields", {}).get("unchecked")
                or result.get("handoffs", {}).get("check_lines")):
            warnings.append("Check field ownership, local sampling and assertion timing.")
        if result.get("primary", {}).get("assertion_scope", {}).get("status") in ("risk", "unknown"):
            warnings.append("Verify assertion gating against the active transaction.")
        if (any(result.get("segments", {}).get(k) for k in ("missing", "unexplained_waits"))
                or result.get("segments", {}).get("visibility", {}).get("gaps")
                or result.get("first", {}).get("earlier")):
            warnings.append("Inspect possible omitted stages with review-answer.")
        if warnings:
            return {"systemMessage": "EdgeWeave: " + " ".join(warnings)}
        return {}
    lines = sorted({item["line"] for item in result["issues"] if item.get("line")})
    kinds = [k for k, count in result["checks"].items() if count["conflicts"]]
    message = (f"EdgeWeave found {result['conflicts']} possible numeric conflicts "
               f"({', '.join(kinds)}) at answer lines {lines}. Verify these statements "
               "against the original evidence. Correct only supported errors.")
    return dict(decision="block", reason=message) if retry else dict(systemMessage=message)


def _bound_file(path, limit):
    source = evidence.Source(path)
    with source._open() as f:
        data = f.read(limit + 1)
    if len(data) > limit or not source.fresh():
        raise ValueError("Review input is too large or changed.")
    return data.decode("utf-8-sig")


def main(args):
    started = time.monotonic()
    seconds = getattr(args, "review_seconds", None)
    review_time.validate(seconds, args.close_loop)
    if args.close_loop and (not args.claude_stop or args.retry):
        raise ValueError("Use --close-loop with --claude-stop alone.")
    if args.retry and not args.claude_stop:
        raise ValueError("--retry requires --claude-stop.")
    remaining = getattr(args, "remaining_calls", None)
    if remaining is not None and (not args.close_loop or not 0 <= remaining <= 10000):
        raise ValueError("Use --remaining-calls 0..10000 with --claude-stop --close-loop.")
    if args.claude_stop and args.answer != "-":
        raise ValueError("--claude-stop reads only stdin.")
    edits_path = getattr(args, "edits", None)
    if edits_path is not None and (args.previous or args.claude_stop):
        raise ValueError("Use --edits with the original answer, without --previous or --claude-stop.")
    try:
        if args.answer == "-":
            raw = sys.stdin.buffer.read(1048577)
        else:
            source = evidence.Source(args.answer)
            with source._open() as f:
                raw = f.read(4 * _MAX + 4)
            if not source.fresh():
                raise ValueError("Answer file changed.")
        if len(raw) > 1048576:
            raise ValueError("Event exceeds 1 MiB.")
        text = raw.decode("utf-8-sig")
        if args.claude_stop:
            event = json.loads(text, object_pairs_hook=evidence._unique)
            if not isinstance(event, dict) or event.get("hook_event_name") != "Stop":
                raise ValueError("Expected a Claude Code Stop event.")
            text = event.get("last_assistant_message")
        if str(args.capture).lower().endswith(".fsdb"):
            raise ValueError("Expected a text or JSONL capture.")
        options = {"checker_db": getattr(args, "checker_db", None)}
        if args.register_module and not args.register_source:
            raise ValueError("--register-module requires --register-source.")
        if args.register_source:
            options.update(source=_bound_file(args.register_source, 262144),
                           module=args.register_module or "")
        if args.previous:
            options["previous"] = _bound_file(args.previous, 4 * _MAX + 4)
        if edits_path is not None:
            edits = json.loads(_bound_file(edits_path, 262144), object_pairs_hook=evidence._unique)
            options["previous"] = text
            text, receipt = review_edits.apply(text, edits, maximum=_MAX)
        result = audit(text, evidence.Source(args.capture), **options)
        if edits_path is not None:
            result.update(edited_draft=text, edit_receipt=receipt)
        if args.claude_stop:
            retry = (args.retry or args.close_loop) and event.get("stop_hook_active") is False
            unavailable = result.get("final_checks", {}).get("status") == "unavailable"
            if args.close_loop:
                result = review_time.decide(result, retry=retry, remaining=remaining,
                                            seconds=seconds, started=started, hook=_hook)
            else:
                result = _hook(result, retry, remaining=remaining)
            if unavailable:
                result["systemMessage"] = (result.get("systemMessage", "") +
                                           " EdgeWeave: checker index unavailable.").strip()
    except (ValueError, OSError, RecursionError) as exc:
        if not args.claude_stop:
            raise ValueError(str(exc)) from exc
        result = {"systemMessage": "EdgeWeave could not check this answer. Verify the Stop event and capture."}
    print(json.dumps(result, ensure_ascii=True, separators=(",", ":")))
