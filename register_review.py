"""Check explicit name/address claims against bounded static declarations.

No instance elaboration, preprocessing or evaluation of HDL.
"""
import json
import re
from typing import NamedTuple

import assertion_context
import assertion_declarations as decl
import register_fields
from assertion_semantics import _literal
from lex_sv import tokenize
from table_review import _tables

_NAME = r"[A-Za-z_][A-Za-z0-9_]{0,63}"
_HEX = r"(?:0[xX]|[0-9]{0,3}'[hH])[0-9a-fA-F](?:_?[0-9a-fA-F]){0,63}"
# In particular, STATUS=0x1 normally describes a read value. Require an
# unambiguous address cue for name-first assignments.
_ADDR = r"(?:地址|偏移量?|(?i:addr(?:ess)?|offset))"
_LABEL = r"(?:寄存器(?:名(?:称)?)?|名称|(?i:reg(?:ister)?(?: name)?|name|CSR))"
_LINK = r"(?:映射(?:到|为)?|对应(?:的?寄存器)?(?:为|是)?|为|是|即|=|→|->|(?i:is|maps to)(?=\s))"
_PAIR = re.compile(
    r"(?<![a-zA-Z0-9_$.#'\\])(?:"
    rf"({_HEX})\s*(?:{_LINK}\s*(?:寄存器\s*)?({_NAME})|\(\s*({_NAME})\s*\))"
    rf"|({_NAME})\s*(?:(?:@|位于|(?:的\s*)?{_ADDR}(?:\s*(?:是|为|=|:|：|(?i:is)))?)\s*({_HEX})"
    rf"|\(\s*(?:{_ADDR}\s*[:：=]?\s*)?({_HEX})\s*\)|=\s*({_HEX})))"
    r"(?![a-zA-Z0-9_$'\[\]])",
    re.ASCII,
)
_ADDRESS_NAME = re.compile(r"(?:^|_)(?:ADDR(?:ESS)?|OFFSET)(?:_|$)", re.I)
_MAP = re.compile(r"寄存器(?:地址|映射|表)|地址(?:映射|定义|表)|(?i:register map|address map)")
_UNCERTAIN = re.compile(
    r"不是|并非|不对应|不应|不在|未必|不能|有误|误写|写错|不对|不确定|可能|假设|如果|"
    r"是否|[?？]|反例|示例|举例|例如|猜测|错例|错误示范|待确认|为假|是错的|是错误的|"
    r"\b(?:if|not|no|wrong|never|example|maybe|incorrect|hypothetical|could|might)\b",
    re.I | re.ASCII,
)
_READ_VALUE = re.compile(
    r"(?:的\s*|\(\s*)?(?:值|复位值|读回值?|读值|内容|位图|掩码|数值|字段|数据|"
    r"(?i:value|readback|mask|reset value)\b)"
)
_SCOPE = dict(decl._SCOPE, specify="endspecify", fork="join", checker="endchecker")
_PARAMS = {"parameter", "localparam"}


def _prose(draft):
    fence = ""
    example = False
    for raw in draft.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            example = False
        if (not fence and (line.endswith((":", "：")) or line.startswith("#"))
                and re.search(r"示例|举例|反例|假设|例如|example|hypothetical", line, re.I)):
            example = True
        if fence:
            if line.startswith(fence) and not line.strip(fence[0]):
                fence = ""
        elif re.match(r"^(?:`{3,}|~{3,})", line):
            fence = re.match(r"^`+|^~+", line)[0]
        elif not (example or raw.startswith(("    ", "\t")) or line.startswith((">", "//"))
                  or line.count("`") % 2 or _UNCERTAIN.search(line)):
            yield line
            continue
        yield ""


def _claims(draft):
    lines = list(_prose(draft))
    for n, raw in enumerate(lines, 1):
        raw = re.sub(r"^(?:[-*+]|\d{1,3}[.)])\s+", "", raw)
        line = raw.replace("`", " ").replace("**", "  ").replace("（", "(").replace("）", ")")
        line = re.sub(r"\s+", " ", line)
        # A read value and a register address can occur on the very same line.
        context = False
        cursor = 0
        event = re.search(r"\b(?:bytes|valid|ready|data|prdata|write|index)\s*=", line,
                          re.I | re.ASCII)
        for m in _PAIR.finditer(line):
            name = m[2] or m[3] or m[4]
            prefix = line[cursor:m.start()]
            cursor = m.end()
            if re.search(r"[；;。]", prefix):
                prefix = re.split(r"[；;。]", prefix)[-1]
                context = False
            if _MAP.search(prefix):
                context = True
            if re.search(r"读回|读取|读到|读值|复位值|返回值|\b(?:reads?|readback|value)\b", prefix,
                         re.I | re.ASCII):
                context = False
                if m[6] or m[7]:
                    continue
            if m[7] and not (_ADDRESS_NAME.search(name) or context):
                continue
            if (event and not context and (m[5] or m[7])
                    and re.search(r"\baddr\s*=", m[0], re.I | re.ASCII)):
                # A monitor event like TRANSFER addr=... bytes=... is not an address alias.
                continue
            # Do not guess the value of an expression, a range or a qualified name.
            left = line[max(0, m.start() - 4):m.start()].rstrip()
            right = line[m.end():m.end() + 24].lstrip()
            if (left.endswith((".", "+", "-", "*", "/", "&", "^", "<", ">", "[", "::", "||"))
                    or re.match(r"[-+*/%&^|\[<>=~]|\.\.|\.[A-Za-z_]|::|到|至", right)
                    or _READ_VALUE.match(right)):
                continue
            yield n, name, m[1] or m[5] or m[6] or m[7], m[0].strip()
    for n, labels, cells in _tables("\n".join(lines)):
        if cells and len(labels) == len(cells):
            addrs = [i for i, key in enumerate(labels) if re.fullmatch(_ADDR, key)]
            names = [i for i, key in enumerate(labels) if re.fullmatch(_LABEL, key)]
            if len(addrs) == len(names) == 1:
                name, addr = cells[names[0]][1], cells[addrs[0]][1]
                if re.fullmatch(_NAME, name) and re.fullmatch(_HEX, addr):
                    yield n, name, addr, f"{name} @ {addr}"


class _Fact(NamedTuple):
    value: int
    width: int
    signed: bool
    conditional: bool
    line: int


def _address(token):
    if token[:2].lower() == "0x":
        return int(token, 16)
    return _literal(token, None).bits


def _expression(tokens, facts):
    """Only exact, nonnegative additions and subtractions without intermediate wrap."""
    if not 1 <= len(tokens) <= 48:
        raise ValueError
    tokens = tokens[::-1]

    def atom():
        key = tokens.pop()
        if key == "(":
            fact = expression()
            if tokens.pop() != ")":
                raise ValueError
            return fact
        if key in facts:
            if facts[key] is None:
                raise ValueError
            return facts[key]
        if len(key) > 258 or not re.match(r"[0-9']", key):
            raise ValueError
        word = _literal(key, None)
        if word.number(True) < 0:
            raise ValueError
        return _Fact(word.bits, word.width, word.signed, False, 0)

    def expression():
        lhs = atom()
        while tokens and tokens[-1] in ("+", "-"):
            op = tokens.pop()
            rhs = atom()
            width = max(lhs.width, rhs.width)
            signed = lhs.signed and rhs.signed
            value = lhs.value + (rhs.value if op == "+" else -rhs.value)
            if value < 0 or value.bit_length() > width - signed:
                raise ValueError
            lhs = _Fact(value, width, signed, lhs.conditional or rhs.conditional, 0)
        return lhs

    result = expression()
    if tokens:
        raise ValueError
    return result


def _define(tokens, lines, facts, *, header=False):
    shape = None
    kind = "parameter" if header else None
    pos = 0
    for part in decl._split(tokens):
        pos += len(part) + 1
        if not part:
            continue
        if part[0] in _PARAMS:
            kind, part = part[0], part[1:]
            shape, tail = decl._type(part, {})
            if not tail or (part[0] in ("signed", "unsigned") and part[1:2] != ["["]):
                shape = False
            part = tail
        if not kind or "=" not in part:
            continue
        idx = part.index("=")
        if not idx or not re.fullmatch(_NAME, part[idx - 1]):
            continue
        name = part[idx - 1]
        if name in facts or len(facts) >= 4096:
            raise ValueError("Duplicate names or too many declarations.")
        if idx != 1:
            # Unsupported type or dimension also applies to inherited declarations.
            shape = False
        try:
            if shape is False:
                raise ValueError
            word = _expression(part[idx + 1:], facts)
            width, sign, outer = shape or (word.width, word.signed, None)
            if outer is not None or word.value.bit_length() > width - sign:
                raise ValueError
            loc = lines[pos - len(part) + idx - 2]
            conditional = kind == "parameter" or word.conditional
            facts[name] = _Fact(word.value, width, sign, conditional, loc)
        except (ValueError, IndexError):
            facts[name] = None


def _scan(source, module, decoder=None):
    if (not isinstance(source, str) or len(source) > decl.MAX_SOURCE
            or len(source.encode("utf8")) > decl.MAX_SOURCE):
        raise ValueError("Need one source within 256 KiB.")
    tokens, lines = tokenize(source)
    starts = [i for i, tok in enumerate(tokens) if tok == "module"]
    ends = [i for i, tok in enumerate(tokens) if tok == "endmodule"]
    if len(starts) != len(ends) or any(
        not a + 1 < b < c for a, b, c in zip(starts, ends, starts[1:] + [len(tokens)])
    ):
        raise ValueError("Incomplete or nested module definitions.")
    names = [a + 2 if tokens[a + 1] in ("automatic", "static") else a + 1 for a in starts]
    hits = [(a, b) for a, b in zip(names, ends) if not module or tokens[a] == module]
    if len(hits) != 1:
        raise ValueError("Need one complete, unambiguous module definition.")
    a, b = hits[0]
    if not re.fullmatch(_NAME, tokens[a]) or a >= b:
        raise ValueError("Unsupported module name.")
    if any(t.startswith("`") and t not in ("`timescale", "`default_nettype") for t in tokens[:b]):
        raise ValueError("Cannot verify preprocessed source.")
    facts = {}
    pos = a + 1
    if tokens[pos:pos + 2] == ["#", "("]:
        depth = 1
        start = pos = pos + 2
        while pos < b and depth:
            depth += (tokens[pos] == "(") - (tokens[pos] == ")")
            pos += 1
        if depth:
            raise ValueError("Incomplete parameter list.")
        _define(tokens[start:pos - 1], lines[start:pos - 1], facts, header=True)
    stack = []
    start = pos
    for i in range(pos, b):
        t = tokens[i]
        if t in _SCOPE:
            stack.append(_SCOPE[t])
        elif stack:
            if t == stack[-1] or stack[-1] == "join" and t in ("join_any", "join_none"):
                stack.pop()
                start = i + 1
        elif t == ";":
            if tokens[start] in _PARAMS:
                _define(tokens[start:i], lines[start:i], facts)
            start = i + 1
    if decoder is not None:
        decoder.append(register_fields.decode(tokens[a:b], lines[a:b], facts, _address))
    return facts, tokens[a]


def _explicit(mapping):
    if type(mapping) is not dict or not 1 <= len(mapping) <= 4096:
        raise ValueError("Supply 1..4096 register names and unsigned addresses.")
    facts = {}
    for name, addr in mapping.items():
        if not isinstance(name, str) or not re.fullmatch(_NAME, name):
            raise ValueError("Supply exact register identifiers.")
        if type(addr) is str and re.fullmatch(_HEX, addr):
            addr = _address(addr)
        if type(addr) is not int or not 0 <= addr < 1 << 256:
            raise ValueError("Supply unsigned register addresses of at most 256 bits.")
        facts[name] = _Fact(addr, 256, False, False, 0)
    return facts


def _related(facts, name):
    """Affixes suggest what to inspect, never which constant a bus decodes."""
    items = []
    for key in ("ADDR_" + name, "REG_" + name, "CSR_" + name, name + "_ADDR",
                name + "_OFFSET", name + "_REG", "REG_" + name + "_ADDR"):
        fact = facts.get(key)
        if fact:
            item = dict(source_name=key, source_line=fact.line)
            item["default" if fact.conditional else "constant"] = hex(fact.value)
            items.append(item)
    return items[:3]


def _basis(project, module, source, mapping, decoder):
    """Load the declarations once, including the unavailable-source outcome."""
    if mapping is not None:
        return _explicit(mapping), {"basis": "explicit"}
    meta = {}
    if source is None:
        record = assertion_context._resolve(project, module)
        if not record.get("text"):
            return None, {"reason": record.get("reason") or "Source index not ready."}
        source = record["text"]
        if len(json.dumps(record["file"])) <= 256:
            meta["file"] = record["file"]
        else:
            meta["file_omitted"] = True
    try:
        facts, meta["module"] = _scan(source, module, decoder)
    except ValueError as exc:
        return None, dict(meta, reason=str(exc))
    return facts, dict(meta, basis="rtl")


def for_drafts(*, project=None, module="", source=None, mapping=None, samples=()):
    """Request-local checker. Both submissions see the same address declarations."""
    if source is not None and mapping is not None:
        raise ValueError("Choose one address evidence source.")
    if not isinstance(module, str) or (module and not re.fullmatch(_NAME, module)):
        raise ValueError("Use one exact RTL module name.")
    basis = None
    decoder = []

    def check(draft):
        nonlocal basis
        if not isinstance(draft, str) or len(draft) > 32768:
            raise ValueError("Expected up to 32768 characters from the answer draft.")
        supplied = module or source is not None or mapping is not None
        claims = list(_claims(draft)) if supplied else []
        fields = register_fields.claims(list(_prose(draft)), samples, _address)
        if not claims and not fields:
            return {}
        if basis is None:
            basis = (_basis(project, module, source, mapping, decoder) if supplied else
                     (None, {"reason": "Supply register_module or --register-source to check the read decode."}))
        result = _compare(claims, *basis)
        if fields:
            register_fields.compare(result, fields, basis[0], decoder[0] if decoder else ({}, []))
        return _trim(result)

    return check


def review(draft, **options):
    return for_drafts(**options)(draft)


def _compare(claims, facts, meta):
    result = dict(status="inconclusive", checked=0, matched=0, unchecked=len(claims),
                  partial=True, issues=[], omitted_issues=0, matches=[], unresolved=[],
                  scope="Static name/address pairs only. Verify aliases, bus address space, "
                        "decode and parameter overrides independently.", **meta)
    if facts is None:
        return result
    addresses = {}
    for name, fact in facts.items():
        if fact and not fact.conditional:
            addresses.setdefault(fact.value, []).append(name)
    for n, name, literal, quote in claims:
        fact = facts.get(name)
        try:
            claimed = _address(literal)
        except ValueError:
            fact = None
        item = dict(line=n, name=name, claimed=literal)
        if fact and fact.line:
            item.update(source_line=fact.line, source_name=name)
        if not fact or fact.conditional:
            if len(result["unresolved"]) < 2:
                if fact:
                    item.update(default=hex(fact.value), reason="Parameter may be overridden.")
                else:
                    item.update(reason="Unknown, ambiguous or unsupported constant or address.")
                    if meta["basis"] == "rtl" and name not in facts:
                        item["candidates"] = _related(facts, name)
                result["unresolved"].append(item)
            continue
        result["checked"] += 1
        result["unchecked"] -= 1
        item["actual"] = hex(fact.value)
        if claimed == fact.value:
            result["matched"] += 1
            if len(result["matches"]) < 2:
                result["matches"].append(item)
        elif len(result["issues"]) < 5:
            item.update(kind="register_address", quote=quote[:160])
            if claimed in addresses:
                item["constants_at_claimed"] = addresses[claimed][:3]
            result["issues"].append(item)
        else:
            result["omitted_issues"] += 1
    if result["issues"]:
        result["status"] = "contradicted"
    elif not result["unchecked"]:
        result["status"] = "matched"
    if result["unchecked"]:
        result["reason"] = "Check unresolved names, address literals and parameter overrides."
    return result


def _trim(result):
    fields = result.get("fields", {})
    for section, key in ((result, "matches"), (fields, "matches"), (result, "unresolved"),
                         (fields, "unresolved"), (result, "issues")):
        while section.get(key) and len(json.dumps(result).encode()) > 3072:
            if key == "issues" and len(result[key]) == 1:
                break
            section[key].pop()
            if key == "issues":
                result["omitted_issues"] += 1
    return result
