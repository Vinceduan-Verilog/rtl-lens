"""Review draft implications independently. Never use the fault capture as a legal trace."""

import hashlib
import re
from collections import Counter

import assertion_context
import assertion_syntax
import assertion_wires


_LIMIT = 8
_FENCE = re.compile(r"^ {0,3}(```+|~~~+)(.*)$")
_INLINE = re.compile(r"(`{1,2})([^`\r\n]+)\1")
_CODE = re.compile(r'//[^\n]*|/\*.*?(?:\*/|\Z)|"(?:\\[^\n]|[^"\\\n])*(?:"|$)', re.S | re.M)
_OPERATOR = re.compile(r"\|[-=]>")
_START = re.compile(r"\bassert(?:\s*\(|\s+property\b)|\bproperty\s+[a-zA-Z_]\w*\s*;|\|[-=]>", re.A)
_WRAPPER = re.compile(
    r"\bassert(?:\s*\(|\s+property\b)[^;]*(?:;|\Z)"
    r"|\bproperty\s+([a-zA-Z_]\w*)\s*;.*?(?:\bendproperty\b|\Z)", re.S | re.A
)
_NAMED = assertion_syntax.NAMED_ASSERTION
_CLOCK = re.compile(r"@\s*\(\s*(posedge|negedge)\s+(\w+)\s*\)")
_EXAMPLE = re.compile(
    r"反例|错例|误写|错误写法|(?:不要|不能|不应|别)(?:写成|这样写|这么写|使用|用)"
    r"|incorrect|wrong|counterexample|(?:do not|don't)\s+(?:use|write)", re.I
)
_NEGATIVE = "Possible negative example."
_LABEL = re.compile(
    r"^(?:[-*]\s+)?(?:主断言|断言|备选(?:断言)?|替代(?:式|断言|方案)?|alternative|primary)"
    r"[ \t]*[A-Za-z一二三四五六七八\d]?[ \t]*[:：][ \t]*", re.I
)


def rejected_label(text):
    """Only a local rejection, not a discussion of a previously rejected alternative."""
    return bool(re.search(
        r"(?:不推荐(?:使用|的断言)?|不建议(?:使用|采用)|原断言错误(?:[，, ]*应删除)?"
        r"|弃用的断言|do not recommend|deprecated assertion)[ \t*]*[:：]?[ \t*]*$",
        text, re.I,
    ))


def _negative_header(pending):
    header = next((s.strip() for s in reversed(pending) if s.strip()), "")
    return rejected_label(header) or bool(_EXAMPLE.search(header) and (
        header.endswith((":", "：")) or header.startswith("#") or _EXAMPLE.fullmatch(header)
    ))


def _sections(draft):
    """Keep source lines and Markdown boundaries. Never combine two inline snippets."""
    mark = None
    pending = []
    start = 1
    reason = ""
    for n, line in enumerate(draft.splitlines(), 1):
        if mark:
            if line.strip().startswith(mark) and not line.strip().strip(mark[0]):
                yield start, "\n".join(pending), reason, True
                mark = None
                pending = []
                start = n + 1
            else:
                pending.append(line)
            continue
        fence = _FENCE.match(line)
        if fence:
            yield start, "\n".join(pending), "", False
            negative = _negative_header(pending)
            mark, lang = fence.groups()
            start = n + 1
            pending = []
            reason = ""
            if lang.strip().lower() not in ("", "sv", "sva", "verilog", "systemverilog"):
                reason = "Unrecognized code fence."
            elif negative:
                reason = _NEGATIVE
            continue
        if line.lstrip().startswith(">"):
            pending.append("")
            continue
        if "`" in line and _START.search(line):
            yield start, "\n".join(pending), "", False
            negative = _negative_header(pending)
            pending = []
            start = n + 1
            pos = 0
            for match in _INLINE.finditer(line):
                prefix = line[pos:match.start()]
                yield n, prefix, "", False
                skip = _NEGATIVE if _EXAMPLE.search(prefix) or rejected_label(prefix) or negative else ""
                yield n, match[2], skip, False
                negative = False
                pos = match.end()
            yield n, line[pos:], "", False
        else:
            pending.append(line)
    yield start, "\n".join(pending), "Unclosed code fence." if mark else "", bool(mark)


def _mask(match):
    # Keep string operands outside the supported grammar. Whitespace between
    # identifiers prevents a comment from joining them into a new identifier.
    value = match[0]
    return '""' if value.startswith('"') else " " + "\n" * value.count("\n")


def _loose(text, line, reason):
    """One unwrapped expression per statement or line, including inline options."""
    for part in text.split(";"):
        if _OPERATOR.search(part) and not _OPERATOR.fullmatch(part.strip()):
            if len(_OPERATOR.findall(part)) == 1:
                offset = part[:len(part) - len(part.lstrip())].count("\n")
                yield line + offset, _LABEL.sub("", part.strip()), reason
            else:
                for i, fragment in enumerate(part.splitlines(), line):
                    if _OPERATOR.search(fragment):
                        yield i, _LABEL.sub("", fragment.strip()), reason
        line += part.count("\n")


def _parts(draft):
    """An outer clock, disable or gate can change the meaning of a named property."""
    parts = []
    unsafe = set()
    for first, raw, reason, fenced in _sections(draft):
        if not _START.search(raw):
            continue
        code = _CODE.sub(_mask, raw)
        matches = list(_WRAPPER.finditer(code))
        parts.append((first, raw, code, matches, reason, fenced))
        if not reason:
            for m in matches:
                if not m[1] and not _NAMED.fullmatch(m[0]):
                    unsafe.update(re.findall(r"[a-zA-Z_][a-zA-Z_0-9]*", m[0]))
    return parts, unsafe


def primary(draft):
    """One plain expression or one unambiguous fenced recommendation."""
    parts, unsafe = _parts(draft)
    blocks = []
    for _, raw, code, matches, reason, fenced in parts:
        if not reason and fenced and _OPERATOR.search(code):
            if any(m[1] in unsafe for m in matches if m[1]):
                return None
            blocks.append(raw.strip())
    if len(blocks) > 1:
        return None
    text = blocks[0] if blocks else draft.strip()
    if len(text) > 1024 or len(_OPERATOR.findall(text)) != 1:
        return None
    if not blocks:
        try:
            assertion_syntax.parse(text)
        except ValueError:
            return None
    return text


def _entries(draft):
    """Group local property declarations and simple references to the same property."""
    parts, unsafe = _parts(draft)
    for first, _, code, matches, reason, fenced in parts:
        local = code if fenced and not reason and re.search(r"\b(?:wire|logic|assign)\b", code) else ""
        names = Counter(m[1] for m in matches if m[1])
        position = 0
        for m in matches:
            gap = code[position:m.start()]
            for entry in _loose(gap, first, reason):
                yield (*entry, local)
            first += gap.count("\n")
            body = m[0]
            ref = _NAMED.fullmatch(body)
            if m[1] in unsafe:
                yield first, body, "Check the outer binding, clock and disable together.", ""
            elif m[1] and names[m[1]] > 1:
                yield first, body, "Ambiguous property declaration.", ""
            elif not ref or names[ref[1]] != 1:
                yield first, body, reason, local
            first += body.count("\n")
            position = m.end()
        for entry in _loose(code[position:], first, reason):
            yield (*entry, local)


def _extract(draft):
    """Use independent inputs for flat replay. Keep assertion line numbers intact."""
    remaining = _LIMIT
    for line, text, reason, local in _entries(draft):
        if local and remaining:
            remaining -= 1
            wire = assertion_wires.resolve(local, text)
            yield line, wire.expression or text, wire.reason
        else:
            yield line, text, "Verify the local wire separately." if local else reason


def _key(text):
    """Preserve clock, disable and operator but ignore presentation and labels."""
    return _CLOCK.findall(text), assertion_syntax.parse(text)


def _gate_terms(node):
    """Only current single-bit tests joined with &&. Ignore OR and history."""
    if node[0] == "&&":
        yield from _gate_terms(node[1])
        yield from _gate_terms(node[2])
        return
    negative = node[0] == "not"
    term = node[1] if negative else node
    if term[0] == "name" or (term[0] == "bit" and term[1][0] == term[2][0] == "name"):
        yield term, negative


def _next_delta(parsed):
    """Spot a live condition on the *next* event in a predicted register delta.

    This is a back-to-back stimulus suggestion, never proof the guard can
    change or that the design should have sampled it on the previous edge.
    """
    _, gate, op, check = parsed
    if op != "|=>" or check[0] not in ("==", "==="):
        return False
    state, update = check[1:]
    if update[0] == "name":
        state, update = update, state
    if state[0] != "name" or update[0] not in ("+", "-"):
        return False
    base, delta = update[1:]
    if update[0] == "+" and base[0] == "?:":
        base, delta = delta, base
    if base != ("$past", state) or delta[0] != "?:" or delta[2] == delta[3]:
        return False
    original = set(_gate_terms(gate))
    return any((key, not sign) in original for key, sign in _gate_terms(delta[1]))


def _inspect(line, text, reason, args, reference, samples, prepared, wire=None):
    item = dict(line=line, status="unknown", healthy="unknown")
    if reason == _NEGATIVE:
        item["excluded"] = True
    try:
        clock, parsed = _key(text)
    except ValueError:
        item["sha256"] = hashlib.sha256(text.encode()).hexdigest()
        item["reason"] = reason or "Unsupported or incomplete SVA. Verify separately."
        return item
    identity = (clock, parsed)
    if wire and wire.names:
        identity += (assertion_syntax.parse(wire.expression),)
        item["local_wires"] = list(wire.names)
    item["sha256"] = hashlib.sha256(repr(identity).encode()).hexdigest()
    if reason:
        item["reason"] = reason
        return item
    item["operator"] = parsed[2]
    if _next_delta(parsed):
        item["live_delta_gate"] = True
    if args.get("assertion", {}).get("property_text"):
        item["binding"] = "unverified" if reference[0] is None else (
            "same_expression" if (clock, parsed) == reference else "different_text"
        )
    same_edge = clock == reference[0]
    scope = args.get("scope", {})
    if clock and ("clock" in scope or "edge" in scope):
        edge, name = reference[0][0] if reference[0] else clock[0]
        same_edge = clock[0] == (scope.get("edge", edge), scope.get("clock", name))
    # Each candidate evaluates its own antecedent, sampling relation and reset.
    # A trace for another clock cannot certify or contradict this candidate.
    local = args
    if not same_edge:
        local = {k: v for k, v in args.items() if k not in ("healthy", "assume_enabled")}
    if wire:
        report = assertion_wires.inspect(wire, local, samples, prepared)
    else:
        report = assertion_context.inspect(None, local, text, samples=samples, prepared=prepared)
    semantics = report["semantics"]
    scope = report["assertion_scope"]
    examples = report["examples"]
    item.update(healthy=semantics["healthy"], gate=scope.get("gate", "unverified"),
                clock=scope.get("clock", "unverified"), status="review_required")
    if "index_check" in semantics:
        item["index_check"] = semantics["index_check"]
    if "healthy" in args and (not same_edge or item["clock"] == "mismatch"):
        item.update(healthy="unknown", reason="Verify the sampling clock before replay.")
    elif "conditional_healthy" in semantics:
        item["conditional_healthy"] = semantics["conditional_healthy"]
    if scope["status"] == "risk" or semantics["warnings"]:
        item["status"] = "risk"
    if examples["status"] == "candidate":
        item.update(synthetic=True, status="risk",
                    scenario=examples["examples"][0]["kind"])
        if "effect" in examples and item["healthy"] != "unknown":
            item["effect"] = examples["effect"]
    if item["healthy"] == "violated":
        item["status"] = "counterexample"
    if report["inputs"]["status"] == "unknown":
        item.update(status="unknown", reason="Unsupported input, layout or history.")
    if wire and semantics.get("reason") and item["healthy"] == "unknown":
        item["reason"] = semantics["reason"]
    return item


def review(draft, args=None, *, project=None, samples=(), prepared=None):
    """Report every recognized draft candidate, including explicit limits and gaps."""
    return review_with_wires(draft, args, project=project, samples=samples, prepared=prepared)[0]


def review_with_wires(draft, args=None, *, project=None, samples=(), prepared=None):
    """Also return bounded local bindings for the primary semantic check."""
    if not _START.search(draft):
        return {}, []
    args = args or {}
    explicit = args.get("assertion", {}).get("property_text")
    # Negative examples are visible for auditing but must not consume the
    # entire budget or determine the sampling context for a recommendation.
    selected = []
    other = []
    total = excluded = 0
    for total, entry in enumerate(_entries(draft), 1):
        negative = entry[2] == _NEGATIVE
        excluded += int(negative)
        bucket = other if negative else selected
        if len(bucket) < _LIMIT:
            bucket.append((total, entry))
    selected.extend(other[:_LIMIT - len(selected)])
    reference = None
    items, wires = [], []
    for _, (line, text, reason, code) in sorted(selected):
        if prepared is None and not reason:
            prepared = assertion_context.prepare(project, args)
        if reference is None and not reason:
            try:
                reference = _key(explicit or text)
            except ValueError:
                if explicit:
                    reference = (None, None)
        wire = assertion_wires.resolve(code, text) if code else None
        if wire:
            wires.append(wire)
        item = _inspect(line, text, reason, args, reference, samples, prepared, wire)
        if wire and wire.reason:
            item["sha256"] = hashlib.sha256((code + "\0" + text).encode()).hexdigest()
        items.append(item)
    if not items:
        return {}, []
    counts = Counter(item["status"] for item in items)
    checked = len(items) - counts["unknown"]
    conflicts = counts["counterexample"]
    return dict(
        status="contradicted" if conflicts else "review_required",
        partial=True, total=total, checked=checked, unchecked=total - checked,
        conflicts=conflicts, risks=counts["risk"], excluded=excluded,
        omitted=total - len(items), items=items,
        scope="Checked counts supported static reviews. Healthy replays assume the same "
              "sample context and a legal caller trace. Synthetic probes require an "
              "independent legality check. No inherited evaluation times.",
    ), wires
