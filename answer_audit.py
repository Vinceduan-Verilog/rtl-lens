"""Audit exact final text locally or from Claude Code's Stop event. No writes."""

import hashlib
import json
import re
import sys
from collections import Counter

import answer_consistency
import answer_numbers
import answer_review
import assertion_candidates
import assertion_witness
import edge_handoffs
import cdc_edges
import revision_guard
import assertion_scope
import assertion_examples
import causal_segments
import chain_coverage
import draft_bits
import draft_numbers
import evidence
import first_anomaly
import register_review
import table_review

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
    example = False
    for n, line in enumerate(text.splitlines(), 1):
        if mark:
            if line.strip().startswith(mark) and not line.strip().strip(mark[0]):
                body = "\n".join(pending)
                if start and not example and ("|->" in body or "|=>" in body):
                    properties.append((start, _primary(body)))
                mark = None
            else:
                pending.append(line)
            lines.append("")
        elif (fence := _FENCE.match(line)):
            mark = fence[1]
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


def _inspect(text, samples, check_registers, unit=None, rows=None, args=None):
    _check_text(text)
    lines, properties, unclosed = _separate(text)
    claims, skipped, seen, table_refs = [], [], {}, set()
    totals = {}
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
    return result, lines, seen, table_refs


def _identity(issue):
    """Ignore Markdown layout, but never merge distinct observed rows or bad values."""
    body = {k: v for k, v in issue.items() if k not in ("line", "column")}
    if body.get("kind") == "register_address":
        return ("register", body["name"], register_review._address(body["claimed"]), body["actual"])
    if "quote" in body:
        body["quote"] = " ".join(body["quote"].split())
    return json.dumps(body, sort_keys=True)


def _difference(old, new, samples):
    before, _, prior, _ = old
    after, _, current, _ = new
    remaining = Counter(_identity(issue) for issue in before["issues"])
    additions = []
    for issue in after["issues"]:
        key = _identity(issue)
        if remaining[key]:
            remaining[key] -= 1
        else:
            additions.append(issue)
    lost = sorted(prior.keys() - current.keys())
    lost_primary = "primary" in before and "primary" not in after
    limited = any(v.get("omitted_issues") or v.get("witness", {}).get("omitted")
                  or v["unclosed_fence"] or v["skipped_lines"]
                  for v in (before, after))
    # Truncation can hide prior occurrences of an issue. Never promote such
    # differences to confirmed additions or silently treat deletion as repair.
    guard = revision_guard.compare(before, after, prior, current, samples)
    review = (lost_primary or lost or guard["missing_matches"] or guard["added_candidates"]
              or guard["removed_candidates"] or guard["limited"])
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
    delta["recommendation"] = revision_guard.decision(delta)
    return delta


def compare_drafts(previous, current, samples, check_registers, unit=None, rows=None, args=None):
    return _difference(_inspect(previous, samples, check_registers, unit, rows),
                       _inspect(current, samples, check_registers, unit, rows, args), samples)


def audit(text, capture, *, previous=None, **options):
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
    current = _inspect(text, samples, registers, page["time_unit"], rows)
    result, lines, seen, table_refs = current
    result["unverified_lines"] = sorted(seen.keys() - live.keys())[:32]
    result["window"] = dict(trusted=len(live), unit=page["time_unit"],
                            limited=bool(page.get("partial") or page["matched"] > len(live)))
    if previous is not None:
        result["revision"] = _difference(
            _inspect(previous, samples, registers, page["time_unit"], rows), current, samples
        )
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
    if not capture.fresh():
        raise ValueError("The capture changed during review.")
    return result


def _locations(values):
    return ", ".join("L" + str(n) for n in sorted({
        i for i in values if type(i) is int and 0 < i <= 9007199254740991
    })[:8])


def _feedback(result):
    """Use fixed instructions and validated coordinates. Do not interpolate capture text."""
    parts = []
    if result.get("registers", {}).get("status") == "contradicted":
        parts.append("核对寄存器名和地址，查解码常量，区分读值与地址。")
    if result.get("registers", {}).get("fields", {}).get("unchecked"):
        parts.append("核对寄存器字段归属。查实际读解码或检查器中的基址、偏移、高低字，"
                     "勿凭连续相同读值推定字段。")
    missing = _locations(result.get("segments", {}).get("precompute", {}).get("missing", []))
    if missing:
        parts.append("日志 " + missing + " 有前瞻计算候选。区分增量预计算、初始化、装载和当前输出，"
                     "核实推进条件及围栏。相同数值不能证明传递。")
    handoffs = result.get("handoffs", {})
    edges = _locations(handoffs.get("check_lines", []))
    if edges:
        parts.append("对照日志 " + edges + "。分别核对内部消费和各总线通道握手，"
                     "确认声明引用了正确的接口，内部断言不能直接套用总线接纳时间。")
    witness = result.get("witness", {})
    if witness.get("conflicts") or witness.get("unchecked"):
        points = _locations(x.get("line") for x in witness.get("items", [])
                            if x.get("status") != "conditional")
        parts.append("核对答卷 " + points + " 的断言首报。按实际采样信号和时钟区分前件、"
                     "求值及失败，不能由首个异常值直接推出。缺观测时仅说明条件和待验证项。")
    candidates = result.get("candidates", {})
    risky = [item["line"] for item in candidates.get("items", [])
             if item.get("scenario") == "concurrent_nonmember"]
    if risky:
        parts.append("答卷 " + _locations(risky) + " 含并发候选反例。核对正文和行内备选断言，"
                     "删除不成立的替代式或注明适用条件。合成反例仍需确认合法性。")
    elif result.get("primary", {}).get("concurrency"):
        parts.append("验证并发非成员合法完成的可能性。检查受保护状态是否保持，避免要求所有完成者都属于当前任务。")
    if result["conflicts"]:
        where = _locations(i.get("line") for i in result["issues"])
        parts.append("答卷中存在待核对的数值矛盾" + ("，答卷行 " + where if where else "") + "。")
        for check, msg in (
            ("cdc_edges", "核对同步器沿前值。沿后更新必须有独立证据，不能用下一沿倒推。"),
            ("readback", "日志中有读数据。逐笔核对握手和实读字段，避免笼统否认。"),
        ):
            cited = _locations(n for i in result["issues"] if i.get("check") == check
                               for n in i.get("log_lines", []))
            if cited:
                parts.append("日志 " + cited + " " + msg)
        fields = [i for i in result["issues"] if i.get("kind") == "field"]
        refs = _locations(n for i in fields for n in i.get("log_lines", []))
        if fields:
            parts.append("回看日志 " + refs + "。按完整位宽逐字段抄核，十六进制分隔符不会补零。")
    visible = result.get("segments", {}).get("visibility", {})
    if visible.get("gaps"):
        waits = _locations(n for w in visible.get("waits", []) for n in (w["line"], w.get("through")))
        accept = _locations([visible.get("accept", {}).get("line")])
        if waits and accept:
            parts.append("核实候选跨域路径。日志 " + waits + " 的读口数据值、阻塞条件和日志 "
                         + accept + " 的接纳条件应分别交代。区分可见、有效和真正消费，核实归属。")
    first = result.get("first", {})
    earlier = _locations(p.get("line") for p in first.get("earlier", []))
    if earlier:
        parts.append("日志 " + earlier + " 已有同值候选。核对是否同一任务、哪个字段确实异常，"
                     "区分首次观测、首次传播和实际报错。同值本身不能证明异常。")
    if not parts:
        return ""
    anchors = _locations(result.get("anchors", {}).get("lines", []))
    if anchors:
        parts.append("日志 " + anchors + " 有与原稿相符的赋值。保留已核对的字段，因果关系仍需独立确认。")
    return ("请仅做一次证据复核，再用中文重新提交完整、独立可读的最终答卷。"
            "保留有据的根因、修复、验证方法和完整断言。只改待核处，保留已核实的行号、数值、接纳条件和最终检查点。"
            + "".join(parts) + "优先复用已读证据，必要时只补查缺行。不要重走全链或补写未经观测的细节。")


def _hook(result, retry, close_loop=False):
    # Never feed an untrusted quote, signal name, or model-authored string back
    # into Claude as a hook instruction. Evidence gaps require explicit opt-in.
    if close_loop:
        change = result.get("revision", {})
        if not retry and change.get("introduced"):
            where = _locations(item.get("line") for item in change["new_issues"])
            return {"systemMessage": "EdgeWeave: 修订后出现新增冲突，暂缓采用修订。保留原稿有据结论，复核答卷行 " + where + "。"}
        feedback = _feedback(result)
        if feedback and retry:
            return dict(decision="block", reason=feedback)
        if change.get("status") in ("inconclusive", "inspect") or change.get("guard", {}).get("limited"):
            return {"systemMessage": "EdgeWeave: 两稿比对不完整或原有证据、候选断言有变化，请对照首稿复核。"}
        if feedback:
            return {"systemMessage": "EdgeWeave: 复核后仍有待查证据，请检查最终答卷。"}
    if not result["conflicts"]:
        warnings = []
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
    if args.close_loop and (not args.claude_stop or args.retry):
        raise ValueError("Use --close-loop with --claude-stop alone.")
    if args.retry and not args.claude_stop:
        raise ValueError("--retry requires --claude-stop.")
    if args.claude_stop and args.answer != "-":
        raise ValueError("--claude-stop reads only stdin.")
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
        options = {}
        if args.register_module and not args.register_source:
            raise ValueError("--register-module requires --register-source.")
        if args.register_source:
            options.update(source=_bound_file(args.register_source, 262144),
                           module=args.register_module or "")
        if args.previous:
            options["previous"] = _bound_file(args.previous, 4 * _MAX + 4)
        result = audit(text, evidence.Source(args.capture), **options)
        if args.claude_stop:
            retry = (args.retry or args.close_loop) and event.get("stop_hook_active") is False
            result = _hook(result, retry, args.close_loop)
    except (ValueError, OSError, RecursionError) as exc:
        if not args.claude_stop:
            raise ValueError(str(exc)) from exc
        result = {"systemMessage": "EdgeWeave could not check this answer. Verify the Stop event and capture."}
    print(json.dumps(result, ensure_ascii=True, separators=(",", ":")))
