"""Check explicit register offsets and flag ambiguous readback evidence.

Address arithmetic alone never proves that a field belongs to a register.
Hints about repeated APB values or printed widths are not contradictions.
"""

import re
import sqlite3
from decimal import Decimal
from itertools import islice

import index_claims
import register_review
import revision_guard
import table_review
from sample_check import _number


_FLAGS = re.I | re.ASCII
_NAME = register_review._NAME
_HEX = r"0[xX][0-9a-fA-F](?:_?[0-9a-fA-F]){0,15}"
_NUM = rf"(?:{_HEX}|0|[1-9][0-9]{{0,18}})"
_BASE = r"(?:基址|基地址|(?:[a-z_][a-z_0-9]{0,47}_)?base(?:_addr(?:ess)?)?)"
_LEFT = r"(?<![\w'$.\\])"
_END = r"(?![\w'$]| *(?:[~+\-*%&^|<>/\[=]|\.(?! |$)))"
_PREFIX = re.compile(
    r"(?:[=.+\-*/^&|~%<>!]|::|(?:\b(?:read(?:back)?|p?rdata|data|value)\b|读回(?:值|数据)?|"
    r"值|读取到?|读到|数据) *(?:为|是|等于|:|：)?) *$", _FLAGS,
)
_SUFFIX = re.compile(
    r"^ *(?:[(，,] *)?(?:为|是|即)? *(?:读回(?:值|数据)|读值|读到|数据|(?:p?rdata|data|value)\b)",
    _FLAGS,
)
_JOIN = r"(?:=|:|：|为|是|即|对应(?:地址)?|->|→|\()"
_DECLARE = re.compile(rf"{_LEFT}({_BASE}) *{_JOIN} *({_HEX}){_END}", _FLAGS)
_OFFSET = rf"({_BASE}) *\+ *({_NUM})(?: */ *\+ *({_NUM}))?"
_ADDR = rf"({_HEX})(?: */ *({_HEX}))?"
_FORWARD = re.compile(rf"{_LEFT}{_OFFSET} *{_JOIN} *{_ADDR}{_END}", _FLAGS)
_REVERSE = re.compile(rf"{_LEFT}{_ADDR} *{_JOIN} *{_OFFSET}{_END}", _FLAGS)
_NAMES = rf"({_NAME}) */ *({_NAME})"
_FIELD_FIRST = re.compile(
    rf"{_LEFT}{_NAMES} *(?:字段)? *(?:@|位于|地址(?:为|是|=)?|映射到|at\b) *{_ADDR}{_END}", _FLAGS,
)
_ADDRESS_FIRST = re.compile(
    rf"{_LEFT}{_ADDR} *(?:对应|→|->|属于|\() *(?:字段)? *{_NAMES}{_END}", _FLAGS,
)
_REF = re.compile(r"(?<![\w.:#])L([1-9][0-9]{0,11})\b", _FLAGS)
_WORD = re.compile(rf"{_LEFT}{_HEX}(?![\w'$])", _FLAGS)
_WIDTH = re.compile(
    r"(?:只|仅|只会|仅会|\bonly\b) *"
    r"(?:有|含|包含|打印|显示|输出|记录|采样|prints?|shows?|contains?) *了? *"
    rf"(?:(?:{_NAME}) +(?:的 *)?)?(?:低位?|lower )? *"
    r"([1-9][0-9]{0,3}) *(?:位|比特|bits?\b)", _FLAGS,
)
_READ = re.compile(r"\b(?:APB|CSR|paddr|read|readback|register)\b|读回|读取|软件读|寄存器", _FLAGS)
_OWNER = re.compile(
    r"字段|低字|高字|序号|索引|计数|状态|字节数|\b(?:bytes|count|index|field)\b|"
    r"\b\w{1,64}_(?:hi|lo|high|low)\b", _FLAGS,
)
_UNCLEAR = re.compile(
    r"未核实|未确认|未确定|未知|无需|待核|待查|推测|误认|误把|不应|不正确|有误|"
    r"不成立|不代表|不表示|不等于|不足|无法|或|若|假如|可能|猜想|反证|"
    r"按字寻址|字偏移|字地址|word[- ](?:offset|address)|"
    r"\b(?:or|unknown|unverified|assume|invalid)\b", _FLAGS,
)
_RELEVANT = re.compile(r"base|基址|基地址|仅|只|only|APB|CSR|读|寄存器|field|register|/", _FLAGS)
_LIMIT = 24
_MAX = (1 << 64) - 1
_SCOPE = ("Explicit byte offsets and full-address read decode only. Equal APB values and unpadded "
          "hex digits cannot prove field ownership or signal width.")


def _value(token):
    return int(token, 16 if token.startswith(("0x", "0X")) else 10)


def _statements(draft):
    """Keep physical draft line numbers, ignoring code and hypothetical statements."""
    for n, raw in enumerate(register_review._prose(draft), 1):
        if not raw or len(raw) > 4096 or not _RELEVANT.search(raw):
            continue
        text = re.sub(r"^(?:[-*+]|\d{1,3}[.)])\s+", "", raw)
        text = text.replace("（", "(").replace("）", ")").replace("**", " ")
        text = " ".join(text.replace(chr(96), " ").split())
        if not _UNCLEAR.search(text):
            yield n, text


def _address_context(text, item):
    # Whitespace has been collapsed. Avoid rescanning an entire row per match.
    before = text[max(0, item.start() - 32):item.start()]
    after = text[item.end():item.end() + 32]
    return not (_PREFIX.search(before) or _SUFFIX.match(after))


def _offsets(text):
    for pattern in (_FORWARD, _REVERSE):
        for item in pattern.finditer(text):
            if not _address_context(text, item):
                continue
            if pattern is _FORWARD:
                name, lo, hi, first, last = item.groups()
            else:
                first, last, name, lo, hi = item.groups()
            if bool(hi) != bool(last):
                continue
            offsets = [_value(lo)] + ([_value(hi)] if hi else [])
            addresses = [_value(first)] + ([_value(last)] if last else [])
            yield name, offsets, addresses


def _basis(reader, module):
    if not reader or not isinstance(module, str) or not re.fullmatch(_NAME, module):
        return {}, {}, {}
    decoder = []
    try:
        facts, _ = register_review._basis(reader, module, None, None, decoder)
    except (ValueError, sqlite3.Error, OSError):
        return {}, {}, {}
    constants = {name: fact for name, fact in (facts or {}).items()
                 if fact and not fact.conditional and 0 <= fact.value <= _MAX}
    pairs = decoder[0][0] if decoder else {}
    owners = {}
    for address, (field, line) in pairs.items():
        owners[field] = (address, line) if field not in owners else None
    return constants, pairs, owners


def _pairs(text):
    """Require two explicit ordered fields. E.g. result_lo/result_hi @ 0x88/0x8c."""
    for pattern in (_FIELD_FIRST, _ADDRESS_FIRST):
        for m in pattern.finditer(text):
            if not _address_context(text, m):
                continue
            first, last, low, high = m.groups()
            if pattern is _FIELD_FIRST:
                first, last, low, high = low, high, first, last
            if not last or low == high:
                continue
            yield [low, high], [_value(first), _value(last)]


def _decode(basis, names, addresses, line, module):
    _, pairs, owners = basis
    if not all(addr in pairs for addr in addresses) or not all(owners.get(k) for k in names):
        return
    expected = [owners[k][0] for k in names]
    if max(expected) > _MAX:
        return
    entry = dict(kind="register_word_pair", line=line, module=module, fields=names,
                 claimed=list(map(hex, addresses)), actual=list(map(hex, expected)),
                 source_lines=[owners[k][1] for k in names])
    yield "matches" if expected == addresses else "issues", entry


def _math(statements, reader, module):
    basis = None
    for n, text in statements:
        if reader and module and "/" in text:
            for names, addresses in _pairs(text):
                if basis is None:
                    basis = _basis(reader, module)
                yield from _decode(basis, names, addresses, n, module)
        if "+" not in text:
            continue
        declarations = {}
        for m in _DECLARE.finditer(text):
            if _address_context(text, m):
                declarations.setdefault(m[1], set()).add(_value(m[2]))
        if not declarations and not (reader and module):
            continue
        for name, offsets, addresses in _offsets(text):
            bases = declarations.get(name, ())
            entry = dict(kind="register_offset", line=n, name=name,
                         offsets=offsets, claimed=list(map(hex, addresses)))
            if len(bases) > 1:
                continue
            if bases:
                base, = bases
            else:
                if basis is None:
                    basis = _basis(reader, module)
                fact = basis[0].get(name)
                if not fact:
                    continue
                base = fact.value
                entry.update(module=module, source_line=fact.line)
            values = [base + offset for offset in offsets]
            if max(values) <= _MAX:
                entry.update(base=hex(base), actual=list(map(hex, values)))
                yield "issues" if values != addresses else "matches", entry


def _read_words(samples):
    """Accepted read pairs must be consecutive in the original physical log."""
    data = list(islice(samples or (), 513))
    if (len(data) > 512 or any(not isinstance(x, dict) or not isinstance(x.get("text"), str)
                               or len(x["text"]) > 8192 for x in data)
            or not any("apb" in x["text"].lower() for x in data)):
        return {}
    live = index_claims._rows(data)
    if not live:
        return {}
    words = {}
    for item in data:
        n = item.get("line")
        fields = live.get(n)
        if not fields:
            continue
        record = table_review._record(item)
        value = revision_guard._read(record)
        addresses = {_number(fields[k]) for k in ("paddr", "addr", "address") if k in fields}
        if value is None or len(addresses) != 1 or None in addresses:
            continue
        address = addresses.pop()
        if 0 <= address <= _MAX:
            words[n] = (address, value, (fields["scope"], fields["clock"]), Decimal(record.stamp))
    return words


def _repeated(words):
    for n, (addr, value, site, tick) in words.items():
        other = words.get(n + 1)
        if not other:
            continue
        addr2, value2, site2, tick2 = other
        if (site == site2 and tick < tick2 and value == value2
                and abs(addr - addr2) in (1, 2, 4, 8, 16)):
            yield n, addr, addr2


def _hints(statements, samples):
    pairs = None
    warned = set()
    for n, text in statements:
        for m in _WIDTH.finditer(text):
            if re.search(r"日志|打印|显示|采样|记录|\blog\b|\bprints?\b", text, _FLAGS):
                yield "unresolved", dict(kind="printed_width", line=n, bits=int(m[1]))
        if not (_READ.search(text) and _OWNER.search(text)):
            continue
        refs = {int(m[1]) for m in _REF.finditer(text)}
        words = {_value(m[0]) for m in _WORD.finditer(text)
                 if not text[max(0, m.start() - 8):m.start()].rstrip().endswith(
                     ("=", "读到", "读值", "读回值"))}
        if not refs and not words:
            continue
        if pairs is None:
            pairs = list(_repeated(_read_words(samples)))
        for line, first, second in pairs:
            if (refs and refs.isdisjoint((line, line + 1))
                    or not refs and words.isdisjoint((first, second))):
                continue
            if line in warned:
                break
            warned.add(line)
            yield "unresolved", dict(kind="equal_readback", line=n,
                                     log_lines=[line, line + 1], addresses=[hex(first), hex(second)])
            break


def review(draft, samples, *, reader=None, module=""):
    """Evaluate one draft without mixing samples or declarations across requests."""
    if not isinstance(draft, str) or len(draft) > 32768 or not _RELEVANT.search(draft):
        return {}
    statements = list(_statements(draft))
    result = dict(partial=True, scope=_SCOPE, checked=0, unchecked=0, conflicts=0,
                  issues=[], unresolved=[], matches=[], limited=False)
    total = 0
    for stream in (_math(statements, reader, module), _hints(statements, samples)):
        for bucket, entry in stream:
            total += 1
            if total > _LIMIT:
                result["limited"] = True
                break
            if len(result[bucket]) < 3:
                result[bucket].append(entry)
            result["checked"] += bucket != "unresolved"
            result["unchecked"] += bucket == "unresolved"
            result["conflicts"] += bucket == "issues"
        if result["limited"]:
            break
    if not total:
        return {}
    result["omitted_issues"] = result["conflicts"] - len(result["issues"])
    result["status"] = "contradicted" if result["conflicts"] else "review_required"
    return result


def hint(report):
    """Do not pass user-controlled names or arbitrary log values to a Stop hook."""
    for issue in report.get("issues", []):
        n, values = issue.get("line"), issue.get("actual")
        if (type(n) is int and 1 <= n <= 32768 and isinstance(values, list)
                and 1 <= len(values) <= 2 and all(type(v) is str and re.fullmatch(_HEX, v)
                                                for v in values)):
            method = "按模块读译码" if issue.get("kind") == "register_word_pair" else "按基址加偏移"
            return f"答卷 L{n} {method}应为 {'/'.join(values)}，核实寄存器字段及高低字。"
    for item in report.get("unresolved", []):
        n = item.get("line")
        if type(n) is not int or not 1 <= n <= 32768:
            continue
        if item.get("kind") == "printed_width":
            return f"答卷 L{n} 核实打印参数和信号声明，十六进制省略前导零不能证实位宽。"
        if item.get("kind") == "equal_readback":
            return f"答卷 L{n} 相邻寄存器读值相同。按基址、实例步距和字段偏移复算，核对高低字。"
    return ""
