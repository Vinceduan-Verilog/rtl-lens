"""Cross-check the actual draft against the supplied primary property and log claims."""

import re

import assertion_candidates
import assertion_concurrency
import assertion_context
import answer_consistency
import assertion_syntax
import assertion_timing
import assertion_wires
import compile_review
import draft_bits
import draft_numbers
import review_edits
import review_focus
import review_checks

_OPERATOR = re.compile(r"\|[-=]>")
_CHECKER_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,59}\.(?:svh?|vh?)", re.ASCII | re.I)


def _concurrent(out):
    """Only live proposals. Never promote a synthetic probe to a measured failure."""
    return [item for item in out.get("candidates", {}).get("items", [])
            if not item.get("excluded") and (
                item.get("scenario") == "concurrent_nonmember"
                or item.get("effect", {}).get("kind") == "membership_only")]


def _candidate(draft):
    return assertion_candidates.primary(draft)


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


def check(args, out, samples, rows, unit, *, project=None):
    """Run bounded checks independently. No inference of a healthy state from a bad log."""
    timing = args.get("assertion")
    draft = args.get("draft", "")
    explicit = (timing or {}).get("property_text")
    candidate = _candidate(draft)
    text = explicit or candidate
    prepared = assertion_context.prepare(project, args) if text else None
    compilation = compile_review.check(args, project, prepared)
    if compilation:
        out["compilation"] = compilation
    candidates, wires = assertion_candidates.review_with_wires(
        draft, args, project=project, samples=samples, prepared=prepared,
    )
    if candidates:
        out["candidates"] = candidates
    alternatives = candidates.get("total", 0) - candidates.get("excluded", 0)
    wire = wires[0] if wires and alternatives == 1 else None
    if wire and candidate and not wire.reason:
        candidate = wire.original
        text = explicit or candidate
    binding = _binding(explicit, candidate)
    if (not candidate and _OPERATOR.search(draft)) or alternatives > 1:
        binding = "unverified"
    if timing and not explicit and binding == "unverified":
        # A parameter-only implication must not inherit a draft's clock or
        # failure time when the draft contains unresolved alternatives.
        out["assertion"] = {
            "status": "unknown", "line": timing["line"], "comparison": "unknown",
            "reason": "Supply one complete primary SVA in its own sv fence, or pass property_text.",
        }
    elif timing:
        if candidate and not explicit:
            timing = dict(timing, property_text=candidate)
        out["assertion"] = assertion_timing.derive(
            samples, timing, unit, context=rows, scope=args.get("scope")
        )
        report = out["assertion"]
        if (report["status"] == "unknown" and "period_check" not in report and
                timing.get("period") and timing.get("property_text")):
            # Even if the SVA is outside our grammar, the monitor clock grid
            # can falsify an asserted period. Never transfer an evaluation time.
            grid = {k: v for k, v in timing.items() if k != "property_text"}
            check = assertion_timing.derive(samples, grid, unit, context=rows).get("period_check")
            if check and check["status"] == "conflict":
                report["period_check"] = dict(check, scope="Monitor clock only. SVA clock unverified.")
    if text:
        if wire and (not explicit or binding in ("same_text", "same_expression")):
            out.update(assertion_wires.inspect(wire, args, samples, prepared))
        elif wires and explicit and any(
            w.reason or any(re.search(rf"\b{name}\b", text) for name in w.names) for w in wires
        ):
            out.update(assertion_wires.inspect(
                assertion_wires.Binding(text, "", (), "Ambiguous local wire binding."),
                args, samples, prepared,
            ))
        else:
            out.update(assertion_context.inspect(
                project, args, text, samples=samples, prepared=prepared,
            ))
        out["semantics"]["binding"] = binding
    elif "healthy" in args or "scope" in args or _OPERATOR.search(draft):
        out["semantics"] = {
            "status": "unknown", "healthy": "unknown",
            "reason": "Pass one primary implication in assertion.property_text.",
        }
    if draft or args.get("fields"):
        bits = draft_bits.review(draft, args.get("fields"))
        if bits["checked"] or bits["unchecked"]:
            out["bits"] = bits
    if draft:
        consistency = answer_consistency.check(draft, samples)
        if consistency["checked"] or consistency["unchecked"]:
            out["consistency"] = consistency
        stats = draft_numbers.review(
            draft, out.get("assertion") if binding not in ("different_text", "unverified") else None
        )
        if stats["checked"] or stats["unchecked"]:
            out["prose"] = stats


def summarize(args, out):
    """Keep actionable caveats even when optional evidence details are reduced."""
    issues = list(review_checks.tips(out))
    compiler = out.get("compilation", {})
    if compiler and compiler.get("status") in ("inconclusive", "unavailable"):
        issues.insert(0, "Compilation unconfirmed. Check module binding, dependencies and compiler availability.")
    if out.get("cdc_identity", {}).get("routes"):
        issues.append("Inspect each cdc_identity.routes entry separately. Separate visible "
                      "blocked samples from acceptance. Verify which read and state change belong to this job.")
    elif out.get("cdc_identity"):
        issues.append("Check cdc_identity against the write, stalled reads, acceptance and post state. "
                      "Compare the pointer and the entire payload, including detail.")
    if (out.get("early_state", {}).get("missing_lines")
            or any(item.get("turns", {}).get("missing")
                   for item in out.get("early_state", {}).get("items", ()))):
        issues.append("Backtrack early_state before choosing the first external failure.")
    if out.get("index_claims", {}).get("status") in ("contradicted", "inconclusive"):
        issues.append("Check index_claims. Verify packed offsets and the sampled physical selector.")
    if out.get("registers", {}).get("fields", {}).get("unchecked"):
        issues.append("Verify base, offset and low/high words in the read decoder or checker. "
                      "Equal read values cannot identify a field.")
    if out.get("segments", {}).get("precompute", {}).get("missing"):
        issues.append("Check segments.precompute for earlier calculations, load gates and fences.")
    if out.get("handoffs", {}).get("check_lines"):
        issues.append("Separate internal acceptance from bus handshakes. Check the assertion's own interface.")
        issues.extend(_edge_hints(out))
    witness = out.get("witness", {})
    if witness.get("unchecked") or witness.get("conflicts"):
        issues.append("Inspect witness. Distinguish trigger, evaluation and actual failure on sampled edges.")
    sem = out.get("semantics", {})
    if sem.get("binding") in ("different_text", "unverified"):
        issues.insert(0, "Draft differs from or cannot be linked to property_text. Recheck the actual SVA.")
    candidates = out.get("candidates", {})
    if candidates.get("unchecked"):
        issues.append("Review unsupported or omitted candidates separately. Submit one simple SVA at a time.")
    if candidates.get("conflicts"):
        issues.append("Check each failing candidate against the caller's legal sample.")
    if candidates.get("total", 0) > 1 and candidates.get("risks"):
        issues.append("Check all alternatives, including inline assertions. Verify synthetic assumptions.")
    if out.get("cdc_edges", {}).get("conflicts"):
        issues.append("Check cdc_edges against sampled values before and after each clock edge.")
    if out.get("readback", {}).get("status") == "contradicted":
        issues.append("Inspect the accepted APB read. Distinguish observed read data from write data.")
    if sem.get("healthy") == "violated":
        issues.append("The proposed assertion rejects the supplied legal sample. Verify legality and revise.")
    elif sem.get("healthy") in ("disabled", "vacuous"):
        issues.append("The healthy attempt did not exercise the check. Provide a legal trigger.")
    elif sem.get("healthy") == "unknown":
        issues.append("Healthy result unknown. Check widths, sampled fields and disable conditions.")
    elif sem.get("healthy") == "not_supplied":
        issues.append("Try a legal trigger in healthy.pre and, for |=>, healthy.next.")
    issues.extend(_assertion_hints(out, soft=True))
    if sem.get("warnings"):
        issues.extend(sem["warnings"][:2])
    if out.get("examples", {}).get("scenario") == "concurrent_nonmember" or _concurrent(out):
        issues.insert(0, "Check whether another owner may legally complete concurrently. "
                         "Replay the same input before and after the fix. If both fail, "
                         "check the effect on protected state at the next sample.")
    if _checker(out):
        issues.append("Inspect the leading final_checks site. Verify its caller, enable and "
                      "operands. A static candidate does not establish execution.")
    change = out.get("revision", {})
    if change.get("missing_checker_count"):
        issues.append("Recheck the original comparison site, enable and operands. "
                      "Citations or comparisons changed in the revision.")
    if change.get("changed_claims"):
        issues.append("Compare changed field values to the cited samples. "
                      "Do not mix the original value with predictions.")
    if change.get("status") == "inspect":
        issues.append("Review revised claims and any missing primary property or log references.")
    if change.get("missing_pre_times"):
        issues.append("Compare revision.missing_pre_times against the original table before replacing a sample.")
    if change.get("changed_test"):
        issues.append("Compare the original write test, checked endpoints and protected bytes.")
    if out.get("registers", {}).get("status") == "inconclusive":
        issues.append("Inspect register source, module and address units. The mapping is unverified.")
    if out.get("examples", {}).get("status") == "candidate":
        issues.append("Replay the synthetic candidate only if its assumptions are legal. "
                      "It is not a measured false alarm.")
    if out.get("inputs", {}).get("warnings"):
        issues.append("Check inputs.warnings before relying on inferred values.")
    timing = out.get("assertion", {})
    if timing and not sem:
        issues.append("No primary property supplied. Send assertion.property_text for semantic checks.")
    if timing.get("status") == "unknown":
        issues.append("Evaluation time unverified. Check reset and clock period before stating a time.")
    if timing.get("period_check", {}).get("status") == "conflict":
        issues.append("Stated period conflicts with the logged monitor clock. Inspect period_check.")
    if out.get("coverage", {}).get("status") in ("partial", "gaps"):
        issues.append("Use coverage to restore missing stages or explicitly mark them unobserved.")
    if out.get("segments", {}).get("missing"):
        issues.append("Read segments.missing and verify downstream handoffs even after finding the bug.")
    if out.get("segments", {}).get("visibility", {}).get("gaps"):
        issues.append("Inspect segments.visibility. Cite the visible bus word, blocking gate "
                      "and separate accepted read. Check the transaction identity.")
    if out.get("first", {}).get("earlier"):
        issues.append("Check first.earlier before claiming first use or first observable mismatch.")
    if out.get("assertion_scope", {}).get("status") == "risk":
        issues.append("Inspect assertion_scope. Separate the first violation from the target transaction.")
    conflicts = [k for k in ("assertion", "numbers", "table", "consumption", "prose", "bits",
                              "consistency", "first", "registers", "revision", "readback", "witness", "index_claims",
                              "verification_plan", "revision_delta", "assertion_edge",
                              "field_ownership", "revision_integrity")
                 if out.get(k, {}).get("status") == "contradicted"]
    if any(v["status"] == "contradicted" for v in out.get("values", [])):
        conflicts.append("values")
    if sem.get("status") == "counterexample":
        conflicts.append("semantics")
    if compiler.get("status") == "failed":
        conflicts.append("compilation")
    if candidates.get("conflicts"):
        conflicts.append("candidates")
    if out.get("cdc_edges", {}).get("conflicts"):
        conflicts.append("cdc_edges")
    out["status"] = "contradicted" if conflicts else "review_required"
    if not args.get("draft") and args.get("assertion"):
        issues.append("Only parameters checked. Submit the table and conclusion in draft.")
    if issues or conflicts:
        out["submission"] = {
            "status": "revise" if conflicts else "review",
            "conflicts": conflicts, "actions": issues,
        }


def _line(value):
    return type(value) is int and 0 < value <= 9007199254740991


def _locations(values, limit=8):
    return ", ".join("L" + str(n) for n in sorted({v for v in values if _line(v)})[:limit])


def _checker(out, *, reference="missing"):
    """Only return coordinates. Never send source, messages or a path as instructions."""
    report = out.get("final_checks") or {}
    if (report.get("draft_reference") != reference or report.get("priority") != "specific"
            or report.get("needs_refresh")
            or not report.get("sites")):
        return ""
    site = report["sites"][0]
    file, line = site.get("file"), site.get("line")
    if not _line(line) or not isinstance(file, str) or site.get("ambiguous_basename"):
        return ""
    name = file.replace("\\", "/").split("/")[-1]
    if not _CHECKER_NAME.fullmatch(name) or ".." in name:
        return ""
    guard = site.get("condition_line")
    where = f"{name}:{line}"
    if _line(guard) and guard != line:
        where += f"（条件行 {guard}）"
    return where


def _conflict_hint(result):
    issues = result.get("issues", [])
    where = _locations(i.get("line") for i in issues)
    refs = _locations(n for i in issues for n in i.get("log_lines", []))
    detail = ["核实答卷" + (" " + where if where else "") + " 的矛盾。"]
    times = review_focus.conflict_times(result)
    if refs:
        detail.append("对照日志 " + refs + "。")
    if times:
        detail.append(times)
    checks = result.get("checks", {})
    for kind, tip in (
        ("cdc_edges", "同步器沿后值需独立观测。"),
        ("readback", "核对读握手和实读字段。"),
        ("registers", "核对寄存器字段、译码地址与读值。"),
        ("witness", "区分前件和首报，按时钟核对实际求值沿。"),
    ):
        if checks.get(kind, {}).get("conflicts"):
            detail.append(tip)
    if any(i.get("kind") == "field" for i in issues):
        detail.append("按完整位宽核对字段，分隔符不会补零。")
    return "".join(detail)


def _effect_hint(result):
    risky = _concurrent(result)
    primary = result.get("primary", {})
    if not risky and not primary.get("concurrency"):
        return ""
    where = _locations(i.get("line") for i in risky) or _locations([primary.get("line")])
    prefix = ("答卷 " + where + " " if where else "") + "有并发候选反例。"
    for item in risky:
        if item.get("effect"):
            hint = assertion_concurrency.advice(item["effect"])
            if hint:
                return prefix + hint
    return (prefix + "核实独立完成是否合法。若合法，修复后同一输入仍可能失败，"
            "请改查受保护状态在下一沿是否保持，勿要求所有完成者都属于本任务。")


def _visibility(result):
    visibility = result.get("segments", {}).get("visibility", {})
    if visibility.get("gaps"):
        waits = _locations(n for w in visibility.get("waits", []) for n in (w["line"], w.get("through")))
        accept = _locations([visibility.get("accept", {}).get("line")])
        if waits and accept:
            return ("核对日志 " + waits + " 的可见数据和阻塞条件，区分日志 " + accept +
                    " 真正接纳的条件与归属。")
    return ""


def _edge_hints(result):
    """A nearby successful gate is a separate observation. Never claim ownership."""
    labels = {"blocked": "门控未通过", "post_sample": "是沿后观测",
              "different_source": "不是所述接口的握手证据"}
    roles = {"internal": "内部消费", "bus": "总线握手", "dequeue": "出队", "transfer": "接纳"}
    for correction in result.get("handoffs", {}).get("corrections", [])[:2]:
        line = correction.get("line")
        candidate = correction.get("candidate_line")
        kind, action = correction.get("kind"), correction.get("action")
        if not (_line(line) and isinstance(kind, str) and kind in labels
                and isinstance(action, str) and action in roles):
            continue
        text = f"日志 L{line} {labels[kind]}，核对{roles[action]}。"
        if _line(candidate) and candidate != line:
            text += f"L{candidate} 仅为候选，须独立核实接口、事务和使能。"
        yield text


def _gaps(result):
    """Prioritize a concrete source site over optional additional investigation."""
    site = _checker(result)
    if site and not (result.get("_prefer_cited_checker") and result.get("checker_anchors", {}).get("lines")):
        yield ("核实最终检查器静态候选 " + site +
               " 的调用、使能、比较值和失败条件，缺观测时勿断言已执行。")
    tips = "".join(_edge_hints(result))
    edges = _locations(result.get("handoffs", {}).get("check_lines", []))
    if tips:
        yield tips
    elif edges:
        yield "核对日志 " + edges + " 的内部消费和各通道握手。断言按本接口采样。"
    pre = result.get("segments", {}).get("precompute", {})
    missing = _locations(pre.get("missing", []))
    roles = {role for step in pre.get("steps", []) for role in step["roles"]}
    if missing and (pre.get("unsigned_equalities") or {"control", "transfer"} <= roles):
        transfers = _locations(n for stage in result["segments"].get("stages", [])
                               if stage.get("stage") == "transfers" for n in stage.get("missing", []))
        extra = "另核日志 " + transfers + " 的各接口接纳与事务身份。" if transfers else ""
        yield ("日志 " + missing + " 有预计算候选。核实初始化、装载、围栏和当前输出，"
               "用时刻与周期核算间隔，行号差不代表拍数。" + extra)
    fields = result.get("registers", {}).get("fields", {})
    if fields.get("unchecked") and any(
            "address" in item and (item.get("log_lines") or item.get("candidate_slices"))
            for item in fields.get("unresolved", [])):
        yield "核对寄存器字段归属、基址和高低字偏移。同值读回不能确定字段。"


def _protection(result):
    """Identify cited locations, not draft content. Never endorse a proposed checker."""
    refs = _locations(result.get("checker_anchors", {}).get("lines", []))
    site = _checker(result, reference="exact")
    if site:
        return ("保留原稿有据的检查器位置、使能和比较条件，核对静态候选 " + site +
                "，勿把静态位置当作执行证明。")
    if refs:
        return ("复核原答卷 " + refs + " 引用的检查器、比较条件和位置。"
                "保留有据的比较，不要用另一个检查或仅读值替代。")
    if (result.get("final_checks") or {}).get("draft_reference") == "exact":
        return "保留原稿有据的检查器位置、使能和比较条件。"
    return ""


def _revision_warnings(change):
    """An omission merits review. It does not establish a factual error."""
    if change.get("changed_test"):
        yield "未能复核首稿的同一写入方案，请核对配置、首末拍和保护字节。"
    changed = _locations(change.get("missing_pre_times", []))
    if changed:
        yield "日志 " + changed + " 的沿前时刻未在修订表中复核到，请对照首稿，勿用沿后或另一接口时刻替换。"
    if change.get("missing_checker_count"):
        refs = _locations(i.get("line") for i in change.get("missing_checkers", []))
        yield "首稿 " + refs + " 的检查器位置或比较式有变化，核实后再采用修订。"
    if change.get("lost_primary"):
        yield "首稿主断言未识别到，请对照原文。"
    if change.get("changed_claims"):
        rows = _locations(i.get("log_line") for i in change["changed_claims"])
        refs = _locations(i.get("line") for i in change["changed_claims"])
        yield "修订稿 " + refs + " 有新增取值，请对照日志 " + rows + "，区分实测和预测。"
    fields = change.get("guard", {}).get("missing_matches", [])
    lost = _locations([i.get("line") for i in fields] + change.get("lost_references", []))
    if lost:
        yield "日志 " + lost + " 的引用或匹配字段可能遗漏，请对照首稿。"


def _assertion_hints(result, *, soft=False):
    """Repeat only trusted diagnostics and validated draft line numbers."""
    live = [item for item in result.get("candidates", {}).get("items", [])
            if not item.get("excluded")]
    if soft:
        refs = _locations(item.get("line") for item in live if item.get("live_delta_gate") is True)
        if refs:
            yield (f"答卷 {refs} 的 |=> 后件用下一沿的相反门控计算本次增减。"
                   "试相邻两沿接纳不同事务，核对增量是否应使用 $past(整个门控)。此项只提示风险。")
    for scenario, message in (
        ("negative_offset", "有负偏移候选反例。先核负值是否合法。将偏移单独符号扩展到目标宽度，再与基址运算。"),
        ("carry", "有进位候选反例。先核是否允许回绕，对照运算上下文和截断点，先扩宽再运算。"),
    ):
        refs = _locations(item.get("line") for item in live
                          if item.get("synthetic") and item.get("scenario") == scenario)
        if refs:
            yield "答卷 " + refs + " " + message + "勿当作实测失败。"
    for status, message in (
        ("changed", "给定样本跨沿选择了不同元素。核对是否应跟踪前件同一事务。"),
        ("unverified", "跨沿动态下标未核实。核对重选是否符合协议，勿假定选择器稳定。"),
    ):
        if status == "unverified" and not soft:
            continue
        refs = _locations(item.get("line") for item in live
                          if item.get("index_check", {}).get("status") == status)
        if refs:
            yield "答卷 " + refs + " " + message + "区分 $past(整个读值) 与当前数组的历史下标。"


def _local_hints(result, *, soft=False):
    """Bound trusted templates produced locally by the answer auditor."""
    yield from _assertion_hints(result, soft=soft)
    for key, fallback in (
        ("mapping_hint", "核对日志标签与实际 RTL 端口或内部信号的对应关系，勿直接替换。"),
        ("packed_hint", "核实打包字段位宽与偏移后重算完整数值，分隔符不会补零。"),
    ):
        message = result.get(key)
        if isinstance(message, str) and message.strip():
            # Do not turn a truncated number or identifier into a new claim.
            yield message.strip() if len(message) <= 120 else fallback


SPARE_CALL = "优先复用已有证据。仅在预算允许且能改变结论时最多补查一次。"


def feedback(result, *, remaining=None):
    """One bounded rewrite only for a contradiction, a concrete risk or a verifiable gap."""
    if remaining is not None and (type(remaining) is not int or not 0 <= remaining <= 10000):
        raise ValueError("Expected 0..10000 remaining calls.")
    risk = _effect_hint(result)
    conflict = _conflict_hint(result) if result.get("conflicts") else ""
    parts = [tip for tip in (risk, conflict) if tip]
    compiler = result.get("compilation", {})
    if compiler.get("status") == "failed":
        precise = review_checks.ENGINES["compilation"].hint(compiler)
        parts.append(precise or "修正静态编译错误，核实采样时钟与信号作用域。")
    local = "".join(_local_hints(result))
    uncertain = result.get("window", {}).get("limited") or result.get("unclosed_fence")
    visibility = _visibility(result)
    if visibility and not uncertain:
        gaps = result["segments"]["visibility"]["gaps"]
        if remaining != 0 or any(g.get("code") in ("conflicting_wait", "conflicting_accept") for g in gaps):
            parts.append(visibility)
    if not uncertain and remaining != 0:
        parts.extend(_gaps(result))
    focus = [tip for tip in review_checks.tips(result, soft=not uncertain) if tip not in parts]
    focus.extend(review_focus.guidance(result, soft=not uncertain))
    if not parts and not local:
        if not (focus and not uncertain and remaining != 0 and review_focus.earlier_gap(result)):
            return ""
    earlier = _locations(p.get("line") for p in result.get("first", {}).get("earlier", []))
    if earlier and not uncertain:
        parts.append("日志 " + earlier + " 曾见同值，核实是否同一事务及首次异常。")
    anchors = _locations(result.get("anchors", {}).get("lines", []))
    retain = ("日志 " + anchors + " 有与原稿相符的赋值，保留已核实的字段。" if anchors else "")
    if not uncertain and "revision" not in result and not review_focus.conflict_times(result):
        retain += review_focus.time_hint(result)
    if remaining == 0:
        budget = "查询预算已用完。只复用已有证据，不再调用工具。"
    else:
        budget = SPARE_CALL
    if result.get("_compact_turn"):
        # Prioritize concrete corrections over generic checks. Keep complete
        # coordinates, including the original checker, and never quote source.
        refs = _locations(result.get("checker_anchors", {}).get("lines", []))
        retain = ("保留答卷 " + refs + " 的已核实检查器。" if refs else "")
        if anchors:
            retain += "保留日志 " + anchors + " 有据的值。"
        if not uncertain and not review_focus.conflict_times(result):
            retain += review_focus.time_hint(result)
        return ("只改下列疑点，保留原门控、时刻、断言和复测中已核实的内容，交一份完整短答。"
                + "".join(dict.fromkeys(parts[:4] + focus)) + local + retain + budget + "缺证据标未知。")
    return (review_edits.prompt(result) + "".join(parts[:4]) + "".join(focus)
            + local + _protection(result) + retain + budget + "缺证据处标为未知。")


def stop_decision(result, retry, close_loop=False, *, remaining=None):
    """None delegates to the ordinary numeric checks and existing Stop warnings."""
    if not close_loop:
        if not result.get("conflicts") and _effect_hint(result):
            return {"systemMessage": "EdgeWeave: Verify the assertion on a legal concurrent completion."}
        return None
    if retry:
        reason = feedback(result, remaining=remaining)
        if reason:
            return {"decision": "block", "reason": reason}

    warnings = []
    change = result.get("revision", {})
    if change.get("introduced"):
        where = _locations(item.get("line") for item in change.get("new_issues", []))
        warnings.append("修订后出现新增冲突，暂缓采用修订。复核答卷 " + where + "。")
    elif result.get("conflicts"):
        warnings.append(_conflict_hint(result))
    risk = _effect_hint(result)
    if risk:
        warnings.append("并发断言风险仍未排除，暂缓采用该断言。" + risk)
    warnings.extend(_local_hints(result, soft=True))
    warnings.extend(_edge_hints(result))
    warnings.extend(review_checks.tips(result))
    warnings.extend(review_focus.guidance(result, soft=False))
    if change.get("edits", {}).get("broad"):
        warnings.append("过半原稿行有变动，请对照首稿核实改写范围。")
    losses = list(_revision_warnings(change))
    warnings.extend(losses)
    if (change.get("status") == "inconclusive" or change.get("guard", {}).get("limited")
            or (change.get("status") == "inspect" and not losses)):
        warnings.append("两稿比对不完整或证据、断言有变化，请对照首稿。")
    checker = result.get("final_checks") or {}
    if (checker.get("draft_reference") in ("missing", "ambiguous")
            or result.get("segments", {}).get("precompute", {}).get("missing")
            or (not risk and result.get("candidates", {}).get("risks"))
            or _visibility(result) or next(_gaps(result), None)):
        warnings.append("仍有候选证据或断言待核实。")
    if warnings:
        return {"systemMessage": "EdgeWeave: " + "".join(warnings)}
    return None
