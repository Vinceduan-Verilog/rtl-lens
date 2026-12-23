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
        if proc.returncode == 0 and len(proc.stdout) <= 16384:
            result = json.loads(proc.stdout)
            if (isinstance(result, dict) and type(result.get("checked", 0)) is int
                    and 0 <= result.get("checked", 0) <= len(payload.get("blocks", ()))
                    and result.get("status") in ("passed", "failed", "unavailable", "inconclusive")):
                return result
    except subprocess.TimeoutExpired:
        return dict(status="inconclusive", reason="Compiler deadline reached.")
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
    result = _run(dict(blocks=blocks, module=module, source=source,
                       dependencies=dependencies, complete=complete))
    base.update(result)
    base["omitted"] = total - base["checked"]
    if base["status"] == "passed":
        expected = sum(block["count"] for block in blocks)
        if base["omitted"] or base["assertions"] != expected or base["analyzed"] != expected:
            base.update(status="inconclusive", reason="Some proposed assertions were not analyzed.")
    return base


def hint(report):
    """Only confirmed compiler errors can justify a revision. Never quote the source."""
    if report.get("status") != "failed":
        return ""
    for item in report.get("diagnostics", ()):
        if item.get("severity") != "error" or item.get("where") not in ("draft", "property_text"):
            continue
        line, code = item.get("line"), item.get("code", "")
        if (type(line) is not int or not 1 <= line <= 32768
                or not re.fullmatch("[A-Za-z0-9_]{1,60}", code)):
            continue
        label = "答卷" if item["where"] == "draft" else "property_text"
        tip = {
            "AssertionNoClock": "请按真实时钟沿补全采样事件。",
            "UndeclaredIdentifier": "请核实目标模块、信号名和作用域。",
            "TypoIdentifier": "请核实目标模块、信号名和作用域。",
            "UnexpectedEndDelim": "请逐层核对 begin/end 与 generate/endgenerate。",
        }.get(code, "请核对原断言后重新编译。")
        return f"{label} L{line} 的 SVA 静态编译报错 {code}。{tip}"
    return ""
