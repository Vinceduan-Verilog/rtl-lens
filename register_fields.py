"""Addressed read fields. A sampled read value does not identify its owner."""

import re
from collections import Counter
from decimal import Decimal

import revision_guard
import table_review as table
from consumption_review import _phases
from reset_barrier import inhibited, text_barrier
from sample_check import _number
from sampled_cdc import _NAME as _TAG, _UNKNOWN_TAG

_ADDR = r"(?:0[xX]|[0-9]{0,3}'[hH])[0-9a-fA-F](?:_?[0-9a-fA-F]){0,63}"
_BOUND = rf"(?<![\w'$.])({_ADDR})(?![\w'$\.])"
_NAME = table._NAME
_ZH = r"(?:索引|字节数|计数器?|序号|状态字?)(?:低字|高字)?"
_FIELD = rf"(?:{_NAME}|{_ZH})"
_LINE = re.compile(r"(?<!\w)L([1-9][0-9]{0,15})(?!\w)", re.ASCII | re.I)
_READ = re.compile(
    rf"(?:读取?|read\b|\bp?addr(?:ess)?\s*[=:：]|地址\s*[=:：]?)\s*{_BOUND}", re.ASCII | re.I
)
_CLAIM = re.compile(
    rf"(?<![\w$.])({_FIELD})\s*(?:字段|寄存器字段)"
    rf"|(?:字段名?\s*[为是=:：]?\s*)({_FIELD})(?![\w$.])"
    rf"|(?<![\w$.])((?:bytes|index|count)(?:_lo|_hi)?|{_ZH})\s*(?=[=:：为是])",
    re.ASCII | re.I,
)
_NAMED = re.compile(
    rf"{_BOUND}\s*(?:对应|属于|是|为|->|→)\s*(?:字段\s*)?({_FIELD})(?![\w$.])", re.ASCII
)
_FIELD_ADDR = re.compile(
    rf"(?<![\w$.])({_FIELD})\s*字段(?:的)?\s*(?:地址|位于|@)\s*[=:：为是]?\s*{_BOUND}", re.ASCII
)
_HEX = re.compile(_BOUND, re.ASCII)
_HINT = re.compile(
    r"字段|字节数|索引|计数|序号|状态|\b(?:bytes|index|count)(?:_lo|_hi)?\b|\bfield\b", re.ASCII | re.I
)
_BUS = re.compile(r"\b(?:APB|CSR|paddr|read)\b|读|寄存器", re.ASCII | re.I)
_EXPR = re.compile(
    r"\s*(?:[-+*/%&^|<>~\[=]|或|还是|至|到|以及|和|与|及|\.\.|::|\bor\b|[,，、]\s*0[xX])",
    re.I | re.ASCII,
)
_READ_VALUE = re.compile(
    r"(?:读(?:取|到|回)|返回值?|读值|数据|\b(?:read|value))\s*$|[+*/=：:\-]\s*$", re.ASCII | re.I
)
_OUTPUTS = {"rdata", "prdata", "read_data", "rd_data"}
_INPUTS = {"addr", "paddr", "address", "rd_addr", "read_addr"}


def _reads(samples):
    records, blocked = [], set()
    count = Counter(row["line"] for row in samples)
    for row in samples:
        if row.get("time") is None:
            return {}
        rec = table._record(row)
        if (row.get("clipped") or row.get("truncated") or row.get("weak_time_field")
                or row.get("unterminated") or count[row["line"]] != 1
                or not rec or not rec.fields or inhibited(rec.event, rec.fields)
                or text_barrier(row["text"])):
            blocked.add(Decimal(row["time"]))
        elif str(rec.event).lower() in ("apb", "apb_read"):
            records.append(rec)
    found = {}
    for rec in records:
        if (Decimal(rec.stamp) in blocked or set(_phases(rec.fields)) != {"pre"}
                or any(not isinstance(tag, str) or not _TAG.fullmatch(tag) or _UNKNOWN_TAG.fullmatch(tag)
                       for tag in (rec.fields.get("scope"), rec.fields.get("clock")))):
            continue
        value = revision_guard._read(rec)
        addr = {_number(rec.fields[k]) for k in ("paddr", "addr", "address") if k in rec.fields}
        if value is not None and len(addr) == 1 and None not in addr:
            found[rec.line] = (addr.pop(), value)
    return found


def _rows(lines):
    for n, labels, cells in table._tables("\n".join(lines)):
        if not cells or len(labels) != len(cells):
            continue
        cols = [i for i, key in enumerate(labels) if key.lower() in ("字段", "字段名", "field", "寄存器字段")]
        addr = [i for i, key in enumerate(labels) if key.lower() in ("地址", "读地址", "addr", "address", "paddr")]
        if len(cols) == len(addr) == 1:
            field, value = cells[cols[0]][1], cells[addr[0]][1]
            if re.fullmatch(_FIELD, field) and re.fullmatch(_ADDR, value):
                refs = [cell for key, (_, cell) in zip(labels, cells) if table._LINE.fullmatch(key)]
                yield n, field, value, table._references(refs[0]) if len(refs) == 1 else []


def _prose(lines):
    for n, raw in enumerate(lines, 1):
        if not _HINT.search(raw):
            continue
        line = re.sub(r"\s+", " ", raw.replace("`", " ").replace("**", " "))
        if re.search(r"不是|不属于|未确认|未核实|可能|假设|示例|例如|未确定|不得|不代表|反例", line):
            continue
        refs = [int(m[1]) for m in _LINE.finditer(line)]
        direct = _FIELD_ADDR.search(line)
        if direct:
            if not _EXPR.match(line, direct.end()):
                yield n, direct[1], direct[2], refs
            continue
        addr = list(_READ.finditer(line))
        matched = list(_CLAIM.finditer(line))
        if len(matched) == 1:
            # A transfer's addr=... bytes=... normally records its length.
            # Do not turn an arbitrary producer event into register ownership.
            if matched[0][3] and not _BUS.search(line):
                continue
            field = next(i for i in matched[0].groups() if i)
            direct = _NAMED.search(line)
            if (direct and direct[2] == field and not addr
                    and not _READ_VALUE.search(line[:direct.start()])
                    and not re.match(r"\s*字段(?:的)?(?:值|读回值|复位值|内容)", line[direct.end():])):
                yield n, field, direct[1], refs
            elif len(addr) == 1 and not _EXPR.match(line, addr[0].end()) and not re.search(
                r"0[xX][0-9a-fA-F_]+\s*[=:：]", line[addr[0].end():]
            ):
                yield n, field, addr[0][1], refs
            elif not addr and len(refs) == 1 and _BUS.search(line) and "地址" not in line:
                yield n, field, None, refs
            elif "地址" in line and "或" in line:
                options = _HEX.findall(line)
                if len(options) == 2:
                    yield n, field, tuple(options), refs
        elif not matched:
            for m in _NAMED.finditer(line):
                if re.fullmatch(_ZH, m[2]) and not _READ_VALUE.search(line[max(0, m.start()-16):m.start()]):
                    yield n, m[2], m[1], refs


def claims(lines, samples, address):
    """Resolve only explicit field contexts or a single cited accepted APB read."""
    if not any(_HINT.search(s) for s in lines):
        return []
    reads = None
    result = {}
    for n, field, literal, refs in (*_rows(lines), *_prose(lines)):
        if len(refs) == 1 and reads is None:
            reads = _reads(samples)
        item = dict(line=n, field=field)
        if isinstance(literal, tuple):
            item["alternatives"] = list(literal)
        elif literal is not None:
            try:
                item["address"] = hex(address(literal))
            except ValueError:
                continue
        if len(refs) == 1 and refs[0] in reads:
            addr, value = reads[refs[0]]
            if "alternatives" not in item and item.get("address", hex(addr)) == hex(addr):
                item.update(address=hex(addr), log_lines=refs, read_data=hex(value))
        if "address" in item or "alternatives" in item:
            result[n, field, item.get("address")] = item
    return list(result.values())


def _port_width(ts, direction, name):
    """Recognize only explicit ANSI port declarations with a fixed descending range."""
    at = ts.index(name)
    if ts[at+1:at+2] not in ([","], [")"]) or ";" in ts[:at]:
        return 0
    start = at-1
    width = 1
    if (at >= 5 and ts[start] == "]" and ts[at-5] == "[" and ts[at-3:at-1] == [":", "0"]
            and re.fullmatch("[0-9]{1,3}", ts[at-4])):
        width = int(ts[at-4]) + 1
        start -= 5
    if start >= 0 and ts[start] in ("logic", "bit", "wire", "reg"):
        start -= 1
    return width if start > 0 and ts[start] == direction and ts[start-1] in ("(", ",") else 0


def _simple_case(ts, lines, pos, facts, literal):
    """Accept only flat full-address cases assigning whole identifiers."""
    selector = ts[pos-2]
    if (pos < 6 or ts[pos-6:pos-4] != [";", "always_comb"] or ts.count(selector) != 2
            or ts[:pos].count("begin") != ts[:pos].count("end")):
        return {}
    width = _port_width(ts, "input", selector)
    if not width:
        return {}
    pairs, dest = {}, None
    default = 0
    while pos < len(ts) and ts[pos] != "endcase":
        if ts[pos] == "default":
            if ts[pos+1:pos+2] == [":"]:
                pos += 1
            pos += 1
            if (pos + 4 >= len(ts) or ts[pos] != dest or ts[pos+1] != "="
                    or re.fullmatch(_NAME, ts[pos+2])
                    or ts[pos+3:pos+5] != [";", "endcase"]):
                return {}
            default = 1
            pos += 4
            break
        if (pos + 5 >= len(ts) or ts[pos+1] != ":" or ts[pos+2] not in _OUTPUTS
                or ts[pos+3] != "=" or ts[pos+5] != ";" or not re.fullmatch(_NAME, ts[pos+4])):
            return {}
        if dest and dest != ts[pos+2]:
            return {}
        dest = ts[pos+2]
        label = ts[pos]
        if label in facts and facts[label] and not facts[label].conditional:
            addr = facts[label].value
        elif re.fullmatch(_ADDR, label):
            try:
                addr = literal(label)
            except ValueError:
                return {}
        elif re.fullmatch(r"[0-9]{1,9}", label):
            addr = int(label)
        else:
            return {}
        if addr in pairs or addr.bit_length() > width:
            return {}
        pairs[addr] = (ts[pos+4], lines[pos])
        pos += 6
    if (not dest or pos == len(ts) or ts.count(dest) != 1 + len(pairs) + default
            or not _port_width(ts, "output", dest)):
        return {}
    return pairs


def decode(ts, lines, facts, literal):
    """Extract direct syntactic assignments and indexed slice hints separately."""
    cases, slices = [], []
    end = ""
    skip = {"task": "endtask", "function": "endfunction", "class": "endclass",
            "generate": "endgenerate", "property": "endproperty"}
    for i, token in enumerate(ts):
        if end:
            if token == end:
                end = ""
            continue
        if token in skip:
            end = skip[token]
            continue
        if (token in ("case", "casez", "casex") and i+3 < len(ts) and ts[i+1] == "("
                and ts[i+2] in _INPUTS and ts[i+3] == ")"):
            if len(cases) < 2:
                cases.append(_simple_case(ts, lines, i+4, facts, literal) if token == "case" else {})
        if token not in _OUTPUTS or i+15 >= len(ts) or len(slices) >= 4:
            continue
        # rdata = packed_row[W * paddr[H:L] +: W];
        t = ts[i:i+16]
        if (t[1] != "=" or t[3] != "[" or t[5] != "*" or t[6] not in _INPUTS
                or t[7] != "[" or t[9] != ":" or t[11:13] != ["]", "+:"]
                or t[14:] != ["]", ";"] or t[4] != t[13] or not re.fullmatch(_NAME, t[2])
                or not all(re.fullmatch("[0-9]{1,3}", t[j]) for j in (4, 8, 10))):
            continue
        w, hi, lo = map(int, (t[4], t[8], t[10]))
        if 1 <= w <= 256 and 0 <= lo <= hi < 64 and hi-lo < 16:
            slices.append((t[2], lines[i], w, hi, lo, _gate(ts, i)))
    return (cases[0] if len(cases) == 1 else {}), slices


def _gate(tokens, start):
    """Nearby single-name enable for a decode lookup, never a proof of selection."""
    for j in range(start-4, max(-1, start-32), -1):
        if tokens[j] in (";", "end"):
            break
        if (tokens[j:j+2] == ["if", "("] and tokens[j+3] == ")"
                and re.fullmatch(_NAME, tokens[j+2])):
            return tokens[j+2]
    return ""


def compare(result, items, facts, decode_info):
    """Merge field findings with existing register-address counters."""
    pairs, slices = decode_info
    owners = {}
    for addr, (name, line) in pairs.items():
        owners[name] = (addr, line) if name not in owners else None
    report = dict(checked=0, matched=0, unchecked=0, conflicts=0, unresolved=[], matches=[],
                  scope="Full-address case RHS or explicit mapping only. Read values and "
                        "candidate slices do not identify a field. Check base, stride, "
                        "word offset and the consuming checker.")
    for item in items:
        name = item["field"]
        addr = int(item["address"], 16) if "address" in item else None
        owner = None
        if addr is not None and result.get("basis") == "explicit" and name in facts:
            owner = (facts[name].value, 0)
        elif addr in pairs and owners.get(name):
            owner = owners[name]
            item.update(decoded=pairs[addr][0], decode_line=pairs[addr][1])
        if not owner:
            result["unchecked"] += 1
            report["unchecked"] += 1
            if len(report["unresolved"]) < 3:
                if slices and addr is not None:
                    item["candidate_slices"] = []
                    for signal, line, w, hi, lo, gate in slices:
                        idx = (addr >> lo) & ((1 << (hi-lo+1))-1)
                        candidate = dict(signal=signal, source_line=line, word=idx,
                                         lsb=w*idx, msb=w*(idx+1)-1)
                        if gate:
                            candidate["nearby_enable"] = gate
                        item["candidate_slices"].append(candidate)
                report["unresolved"].append(item)
            continue
        report["checked"] += 1
        result["checked"] += 1
        item.update(actual=hex(owner[0]), source_line=owner[1])
        if addr == owner[0]:
            report["matched"] += 1
            result["matched"] += 1
            if len(report["matches"]) < 2:
                report["matches"].append(item)
        else:
            report["conflicts"] += 1
            if len(result["issues"]) < 5:
                result["issues"].append(dict(item, kind="register_field"))
            else:
                result["omitted_issues"] += 1
    report["status"] = ("contradicted" if report["conflicts"] else
                        "inconclusive" if report["unchecked"] else "matched")
    result["fields"] = report
    result["status"] = ("contradicted" if result["issues"] else
                        "inconclusive" if result["unchecked"] else "matched")
