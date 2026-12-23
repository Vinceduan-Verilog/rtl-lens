"""Optional bounded SystemVerilog compilation of proposed concurrent assertions."""

import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import assertion_candidates
import assertion_declarations
from lex_sv import tokenize


_MAX_BLOCKS = 4
_MAX_BYTES = 16384
_TIMEOUT = 3
_MODULE = re.compile(r"[A-Za-z_][A-Za-z0-9_$]{0,255}")
_PLAIN = re.compile(
    r"^(?:module|property|generate)\b|^(?:[a-zA-Z_][a-zA-Z_0-9$]*\s*:\s*)?assert\s+property\b"
)
_WORKER = Path(__file__).resolve().with_name("assertion_compiler.py")
_IDENTIFIER = re.compile(r"(?<![\\A-Za-z0-9_$])[A-Za-z_][A-Za-z0-9_]{0,39}(?![A-Za-z0-9_$])")
_SYMBOL_CODES = ("UndeclaredIdentifier", "TypoIdentifier", "NotAValue")


class _VerifiedName(str):
    """Only local, source-checked identifiers can enter Stop. JSON loses this marker."""


def _verify_sites(report, blocks):
    """Check each visible identifier at the original candidate's line and column."""
    items = report.get("diagnostics", ())
    trial_sites = report.pop("binding_scope_analyzed", None)
    clean = report.pop("binding_scope_only", False) is True
    warnings = report.pop("binding_scope_warnings", None)
    scope_only = ((clean or warnings is not None)
                  and report["status"] == "failed" and report["mode"] == "indexed"
                  and report["blocks"] == report["checked"] == 1 and not report.get("conditional")
                  and type(trial_sites) is int
                  and report["assertions"] == trial_sites == blocks[0]["count"])
    for item in items:
        name = item.pop("identifier", None)
        scope = item.pop("scope", None)
        col = item.pop("column", None)
        line = item.get("line")
        if (item.get("severity") == "error" and item.get("code") in _SYMBOL_CODES
                and type(line) is int and 1 <= line <= 32768
                and type(col) is int and 1 <= col <= _MAX_BYTES
                and isinstance(name, str)):
            for block in blocks:
                if item.get("where") != block["where"]:
                    continue
                lines = block["text"].split("\n")
                row = line - block["first"]
                if 0 <= row < len(lines):
                    hit = _IDENTIFIER.match(lines[row], col - 1)
                    if hit and hit[0] == name:
                        item.update(identifier=_VerifiedName(hit[0]), column=col)
                        if scope in ("property_local_action", "generate_index"):
                            item["scope"] = scope
                        break
        scope_only &= item.get("scope") == "generate_index"
    if scope_only and items and clean and warnings is None:
        report.update(binding_scope_only=True, binding_scope_analyzed=trial_sites)
    elif (scope_only and items and not clean and isinstance(warnings, dict)
          and type(warnings.get("count")) is int and 1 <= warnings["count"] <= 65535
          and isinstance(warnings.get("codes"), list) and 1 <= len(warnings["codes"]) <= 3
          and all(isinstance(c, str) and re.fullmatch("[A-Za-z0-9_]{1,60}", c)
                  for c in warnings["codes"])):
        report.update(binding_scope_analyzed=trial_sites, binding_scope_warnings=dict(
            count=warnings["count"], codes=warnings["codes"]))


def _proposals(args):
    """Only complete source blocks. Never strip a gate, add a clock or repair a delimiter."""
    explicit = (args.get("assertion") or {}).get("property_text") or args.get("property_text")
    if explicit:
        yield "property_text", 1, explicit, True
    draft = args.get("draft", "")
    if draft and "assert" in draft:
        plain = draft.strip()
        for first, raw, reason, fenced in assertion_candidates._sections(draft):
            if reason == "Unclosed code fence.":
                yield "draft", first, raw, False
            elif not reason and (fenced or _PLAIN.match(raw.strip())):
                # A live inline or broken block cannot borrow the result of
                # another fence. Count it but do not infer missing context.
                yield "draft", first, raw, fenced or raw.strip() == plain


_SCOPE_PAIR = r"[A-Za-z_]\w{0,39}(?:\([A-Za-z_]\w{0,39}\)|\[[A-Za-z_]\w{0,39}\])"
_NAMED_LOOPS = re.compile(rf"\x60{_SCOPE_PAIR}\x60(?:\s*/\s*\x60{_SCOPE_PAIR}\x60){{1,3}}", re.ASCII)


def _binding_path(block, draft):
    """Accept one explicit path only. The worker must independently locate it."""
    line = block["text"].lstrip().partition("\n")[0].strip()
    clear = re.fullmatch(r"//\s*generate\s*:\s*(.+)", line, re.ASCII)
    paths = []
    if clear:
        if not re.fullmatch(rf"{_SCOPE_PAIR}(?:\.{_SCOPE_PAIR}){{0,3}}", clear[1], re.ASCII):
            return []
        paths.append(clear[1])
    if block["where"] == "draft" and block["first"] >= 3:
        lines = draft.split("\n")
        # Only the nonblank line immediately introducing this fence can qualify it.
        preface = next((s for s in reversed(lines[:block["first"] - 2]) if s.strip()), "")
        if len(preface) <= 512:
            hints = _NAMED_LOOPS.findall(preface)
            if hints and len(re.findall(rf"\x60{_SCOPE_PAIR}\x60", preface, re.ASCII)) != (
                    hints[0].count("/") + 1):
                return []
            paths.extend(hints)
    if not paths:
        return None
    pairs = [re.findall(r"(\w+)[(\[](\w+)", path, re.ASCII) for path in paths]
    return pairs[0] if all(p == pairs[0] for p in pairs) else []


def _select(args):
    selected, seen, total = [], set(), 0
    budget = _MAX_BYTES
    for where, first, code, complete in _proposals(args):
        stripped = code.strip()
        # A partial proposal can repeat a complete one verbatim. It still lacks
        # its own boundary, so keep it visible as omitted in either order.
        key = (stripped, complete)
        if key in seen or "assert" not in stripped or "property" not in stripped:
            continue
        seen.add(key)
        tokens = tokenize(code)[0]
        count = sum(a == "assert" and b == "property" for a, b in zip(tokens, tokens[1:]))
        if not count:
            continue
        total += 1
        if not complete:
            continue
        size = len(code.encode("utf8", "replace"))
        if len(selected) == _MAX_BLOCKS or size > budget or "\0" in code:
            continue
        if ("…" in tokens or any(t == "." and tokens[i:i + 3] == ["."] * 3
                                 for i, t in enumerate(tokens))
                or tokens.count("module") > 1 or "endmodule" in tokens and "module" not in tokens):
            continue
        selected.append(dict(where=where, first=first, text=code, count=count,
                             standalone="module" in tokens))
        budget -= size
    return total, selected


def _decode(raw, payload, *, interrupted):
    """Only a complete pre-probe failure may survive an interrupted worker."""
    if not isinstance(raw, bytes) or not raw or len(raw) > 16384:
        return None
    probing = raw.startswith(b"failed:")
    if probing:
        prior, newline, final = raw[7:].partition(b"\n")
        if not newline:
            return None
        raw = prior if interrupted else final
    elif interrupted:
        return None
    try:
        result = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if (not isinstance(result, dict) or type(result.get("checked", 0)) is not int
            or not 0 <= result.get("checked", 0) <= len(payload.get("blocks", ()))
            or result.get("status") not in ("passed", "failed", "unavailable", "inconclusive")
            or not isinstance(result.get("diagnostics", []), list)
            or not all(isinstance(d, dict) for d in result.get("diagnostics", ()))):
        return None
    if probing and (result["status"] != "failed" or result.get("mode") != "indexed"
                    or not result.get("diagnostics")):
        return None
    if (interrupted or not probing) and any(key.startswith("binding_scope_") for key in result):
        return None
    return result


def _run(payload):
    """The server never loads the optional native extension or runs a design executable."""
    cmd = [sys.executable, "-IB", "-X", "utf8", str(_WORKER)]
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ}
    try:
        proc = subprocess.run(
            cmd, input=json.dumps(payload, ensure_ascii=False).encode("utf8"),
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            cwd=str(_WORKER.parent), env=env, timeout=_TIMEOUT, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        result = _decode(proc.stdout, payload, interrupted=proc.returncode != 0)
        if result:
            return result
    except subprocess.TimeoutExpired as exc:
        return (_decode(exc.stdout, payload, interrupted=True)
                or dict(status="inconclusive", reason="Compiler deadline reached."))
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return dict(status="inconclusive", reason="Compiler isolated process unavailable or limited.")


def review(args, *, prepared=None):
    """One isolated compiler process per review. Use only the already validated indexed source."""
    total, blocks = _select(args)
    if not total:
        return {}
    module = args.get("module", "")
    source, dependencies, complete = "", [], True
    if module and prepared and _MODULE.fullmatch(module) and any(not b["standalone"] for b in blocks):
        data = prepared[0]
        code, deps = data.get("text", ""), data.get("dependencies", [])
        if (isinstance(deps, (list, tuple)) and len(deps) <= 12
                and all(isinstance(x, str) for x in deps)
                and sum(len(x.encode("utf8", "replace")) for x in (code, *deps))
                <= assertion_declarations.MAX_SOURCE):
            source, dependencies = code, deps
        complete = bool(source) and data.get("dependencies_complete", True)
    base = dict(status="inconclusive", mode="none", simulated=False, blocks=total,
                checked=0, omitted=total, assertions=0, analyzed=0, diagnostics=[])
    if not blocks:
        return dict(base, reason="Use one complete SV candidate within 16 KiB.")
    try:
        available = importlib.util.find_spec("pyslang") is not None
    except (ImportError, ValueError, OSError):
        available = False
    if not available:
        return dict(base, status="unavailable", reason="Optional pyslang 11 unavailable.")
    if source and len(blocks) == total == 1:
        path = _binding_path(blocks[0], args.get("draft", ""))
        if path is not None:
            blocks[0]["loop_path"] = path
    result = _run(dict(blocks=blocks, module=module, source=source,
                       dependencies=dependencies, complete=complete))
    base.update(result)
    base["omitted"] = total - base["checked"]
    _verify_sites(base, blocks)
    if base["status"] == "passed":
        expected = sum(block["count"] for block in blocks)
        if base["omitted"] or base["assertions"] != expected or base["analyzed"] != expected:
            base.update(status="inconclusive", reason="Some proposed assertions were not analyzed.")
    return base


def hint(report):
    """Only confirmed errors. No compiler prose, suggested spelling or source excerpts."""
    if report.get("status") != "failed":
        return ""
    for item in report.get("diagnostics") or ():
        if (not isinstance(item, dict) or item.get("severity") != "error"
                or item.get("where") not in ("draft", "property_text")):
            continue
        line, code = item.get("line"), item.get("code", "")
        if (type(line) is not int or not 1 <= line <= 32768
                or not isinstance(code, str)
                or not re.fullmatch("[A-Za-z0-9_]{1,60}", code)):
            continue
        label = "答卷" if item["where"] == "draft" else "property_text"
        name = item.get("identifier")
        verified = type(name) is _VerifiedName and _IDENTIFIER.fullmatch(name)
        if code in _SYMBOL_CODES and verified:
            if item.get("scope") == "property_local_action":
                tip = (f"动作块看不到 property 局部变量「{name}」。"
                       "在属性内保留比较，动作块只引用外层可见信号。")
            elif item.get("scope") == "generate_index" and report.get("binding_scope_only") is True:
                tip = (f"模块末绑定无法使用循环变量「{name}」。"
                       "原片段在匹配的 generate 内静态编译通过，提交时请补齐外层循环。")
            elif item.get("scope") == "generate_index" and report.get("binding_scope_warnings"):
                tip = (f"模块末绑定无法使用循环变量「{name}」。"
                       "在匹配的 generate 内可解析，仍有编译警告。核对警告并注明插入位置。")
            else:
                site = "模块末绑定处" if report.get("mode") == "indexed" else "此处"
                tip = f"{site}无法使用「{name}」，请核实信号名和该位置可见的声明。"
            return f"{label} L{line} 的 SVA 静态编译报错 {code}。{tip}"
        tips = {
            "AssertionNoClock": "请按真实时钟沿补全采样事件。",
            "UndeclaredIdentifier": "请核实信号名和该位置可见的声明。",
            "TypoIdentifier": "请核实信号名和该位置可见的声明。",
            "NotAValue": "请核实表达式中的标识符能否在此处取值。",
            "UnexpectedEndDelim": "请逐层核对 begin/end 与 generate/endgenerate。",
            "ExpectedToken": "请核对缺失的分隔符或关键字。",
            "ExpectedStatement": "请核对语句及结束符。",
            "PastNumTicksInvalid": "请核实 $past 的采样拍数。",
        }
        if code in tips:
            return f"{label} L{line} 的 SVA 静态编译报错 {code}。{tips[code]}"
        return f"{label} L{line} 的 SVA 静态编译报错，请核对原断言后重新编译。"
    return ""
