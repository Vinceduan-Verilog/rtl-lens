"""Audit exact final text locally or from Claude Code's Stop event. No writes."""

import hashlib
import json
import re
import sys

import answer_consistency
import answer_numbers
import answer_review
import assertion_scope
import causal_segments
import chain_coverage
import draft_bits
import draft_numbers
import evidence
import first_anomaly
import table_review

_MAX = 32768
_LIMIT = 4096
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_DECLARATION = re.compile(r"(?ms)^\s*property\s+([A-Za-z_]\w*)\s*;.*?\bendproperty\b")
_BINDING = re.compile(r"\bassert\s+property\s*\(\s*([A-Za-z_]\w*)\s*\)")
_EXAMPLE = re.compile(r"(?:示例|举例|反例|错例|误写|假设|例如|example|hypothetical|incorrect|wrong)", re.I)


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
    }


def audit(text, capture):
    if not isinstance(text, str) or not text.strip() or len(text) > _MAX:
        raise ValueError("Expected 1..32768 characters of final answer text.")
    if capture.summary()["format"] not in ("log", "jsonl"):
        raise ValueError("Choose a text or JSONL capture.")
    data = answer_review._read(capture)
    if data is None:
        raise ValueError("The capture changed during review.")
    live = answer_review.trusted(data)
    _, rows, page = data
    samples = list(live.values())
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
    result = dict(status="contradicted" if conflicts else "review_required",
                  draft_sha256=hashlib.sha256(text.encode("utf8")).hexdigest(),
                  checks=totals, conflicts=conflicts, issues=claims, omitted_issues=conflicts-len(claims),
                  partial=True, skipped_lines=skipped[:16], unclosed_fence=unclosed,
                  unverified_lines=sorted(seen.keys() - live.keys())[:32],
                  window=dict(trusted=len(live), unit=page["time_unit"],
                              limited=bool(page.get("partial") or page["matched"] > len(live))),
                  scope="Explicit numeric claims and candidate stages only. No proof of correctness. "
                        "Counts may overlap. Check the exact final text again after edits.")
    if properties:
        start, primary = properties[0]
        result["primary"] = dict(line=start, blocks=len(properties),
                                 assertion_scope=assertion_scope.review(primary, {}) if 0 < len(primary) <= 1024
                                 else {"status": "unknown"})
    if live and seen:
        first = first_anomaly.review(rows, samples, {}, draft="\n".join(lines),
                                     limited=result["window"]["limited"])
        if first:
            result["first"] = first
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
    if result["conflicts"]:
        where = _locations(i.get("line") for i in result["issues"])
        parts.append("答卷中存在待核对的数值矛盾" + ("，答卷行 " + where if where else "") + "。")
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
    return ("请仅做一次证据复核，再用中文重新提交完整、独立可读的最终答卷。"
            "保留有据的根因、修复、验证方法和完整断言。"
            + "".join(parts) + "必要时用只读 MCP 查原始行。仅修改有依据的结论，证据不足请明确说明。")


def _hook(result, retry, close_loop=False):
    # Never feed an untrusted quote, signal name, or model-authored string back
    # into Claude as a hook instruction. Evidence gaps require explicit opt-in.
    if close_loop:
        feedback = _feedback(result)
        if feedback and retry:
            return dict(decision="block", reason=feedback)
        if feedback:
            return {"systemMessage": "EdgeWeave: 复核后仍有待查证据，请检查最终答卷。"}
    if not result["conflicts"]:
        warnings = []
        if (result["skipped_lines"] or result["unclosed_fence"] or result["window"]["limited"]
                or result["unverified_lines"]):
            warnings.append("Some lines or log evidence could not be checked.")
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
        result = audit(text, evidence.Source(args.capture))
        if args.claude_stop:
            retry = (args.retry or args.close_loop) and event.get("stop_hook_active") is False
            result = _hook(result, retry, args.close_loop)
    except (ValueError, OSError, RecursionError) as exc:
        if not args.claude_stop:
            raise ValueError(str(exc)) from exc
        result = {"systemMessage": "EdgeWeave could not check this answer. Verify the Stop event and capture."}
    print(json.dumps(result, ensure_ascii=True, separators=(",", ":")))
