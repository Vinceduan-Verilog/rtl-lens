"""Cross-check explicit bit positions and physical array indices in answer prose.

Only named, fixed-width declarations and complete concatenations are facts.
A sampled selector is a lead for checking the monitor, never proof of a write.
"""

import json
import re
import sqlite3
from collections import Counter, defaultdict
from decimal import Decimal
from itertools import islice

import assertion_context
import assertion_declarations as decl
import consumption_review as monitor
import lex_sv
import register_review
import reset_barrier
import rtl_scan
import signal_mapping
import table_review
from assertion_semantics import _literal
from sample_check import _number
from sampled_cdc import _UNKNOWN_TAG


_NAME = register_review._NAME
_LEFT = r"(?<![\w.$'\\])"
_RIGHT = r"(?![\w$]|\.[a-zA-Z_]|\s*\[)"
_BITS = r"\[\s*(\d{1,4})\s*(?::\s*(\d{1,4})\s*)?\]"
_LINK = r"(?:对应|属于|映射到|占据?|位于|为|是|即|=|←|→|->|:|：|\bis\b)"
_FORWARD = re.compile(
    rf"{_LEFT}({_NAME})?\s*{_BITS}\s*{_LINK}\s*(?:字段\s*)?({_NAME}){_RIGHT}", re.A)
_REVERSE = re.compile(
    rf"{_LEFT}({_NAME})\s*(?:字段)?\s*{_LINK}\s*({_NAME})?\s*{_BITS}", re.A)
_WIDTH = re.compile(
    rf"{_LEFT}({_NAME})\s*(?:字段)?(?:的)?\s*(?:位宽|宽度|宽|width)\s*"
    r"(?:为|是|=|:|：|is)?\s*([0-9]{1,4})\s*(?:位|bits?)?", re.A)
_ACCESS = re.compile(rf"{_LEFT}({_NAME})\s*{_BITS}", re.A)
_CITE = re.compile(r"(?<![\w./-])([\w./-]{1,160}\.s?v)(?::|#)L?(\d{1,8})\b", re.A)
_LOG = re.compile(r"(?<![\w:#])L([1-9][0-9]{0,12})\b", re.A)
_LAYOUT = re.compile(r"位段|位域|位分布|布局|位位置|字段位置|\blayout\b", re.A | re.I)
_REJECT = re.compile(r"未核实|未确认|未确定|待核实|不|无法|错误示范|或是|或者|"
                     r"别将|并非|错在|错把|误把|错的|有错|\bor\b", re.I | re.A)
# A prefix of an expression or a partial field description is not a claim.
_END = re.compile(r"\s*(?:字段\s*)?(?:$|[，,。；;]|\.(?=\s|$))")
_PHYSICAL = re.compile(r"物理|下标|数组|槽位|写入|写到|读取|读出|\b(?:slot|array|physical)\b", re.A | re.I)
_READ = re.compile(r"读|\bread\b", re.A | re.I)
_WRITE = re.compile(r"写|入队|\b(?:push|write)\b", re.A | re.I)
_LIMIT = 24


def _extract(draft):
    for n, raw in enumerate(register_review._prose(draft), 1):
        if not raw or len(raw) > 4096 or _REJECT.search(raw):
            continue
        s = re.sub(r"\s+", " ", raw.replace("`", "").replace("**", ""))
        cites = _CITE.findall(s)
        refs = _LOG.findall(_CITE.sub("", s))
        if len(cites) > 1:
            continue
        base = dict(line=n, cite=cites[0] if len(cites) == 1 else None,
                    ref=int(refs[0]) if len(refs) == 1 else None)
        for m in _WIDTH.finditer(s):
            if _END.match(s, m.end()):
                yield dict(base, kind="field_width", field=m[1], claimed=int(m[2]))
        used = set()
        for pattern in (_FORWARD, _REVERSE):
            for m in pattern.finditer(s):
                owner, hi, lo, field = m.groups() if pattern == _FORWARD else m.groups()[1:] + (m[1],)
                if (owner == field or not _END.match(s, m.end())
                        or s[:m.start()].rstrip().endswith((".", "::", "+", "&", "|", "^", "*", "!"))
                        or not owner and pattern == _FORWARD and re.search(r"[\w$.]$", s[:m.start()].rstrip(), re.A)
                        or any(start < m.end() and m.start() < end for start, end in used)):
                    continue
                # A bare [n] is often a footnote. Require an explicit field context.
                if not lo and not ("字段" in s or _LAYOUT.search(s) or owner and not _PHYSICAL.search(s)):
                    continue
                used.add(m.span())
                yield dict(base, kind="field_slice", owner=owner, field=field,
                           membership="属于" in m[0], explicit="字段" in s or bool(_LAYOUT.search(s)),
                           claimed=[int(hi), int(lo or hi)])
        for m in _ACCESS.finditer(s):
            if any(start <= m.start() < end for start, end in used):
                continue
            name, hi, lo = m.groups()
            if lo:
                # foo[7:4] in an RHS expression refers to local vector bits.
                # A labeled layout can instead be annotating destination bits.
                if _LAYOUT.search(s) or ("{" in s and "}" in s):
                    yield dict(base, kind="annotation", field=name, claimed=[int(hi), int(lo)])
            elif (base["ref"] or base["cite"] or _PHYSICAL.search(s)) and "{" not in s:
                if "逻辑" in s and not _PHYSICAL.search(s):
                    continue
                read, write = bool(_READ.search(s)), bool(_WRITE.search(s))
                if re.match(r"\s*(?:<=|=(?!=))", s[m.end():]):
                    write = True
                mode = "unknown" if read == write else "read" if read else "write"
                yield dict(base, kind="array_index", field=name, claimed=int(hi), access=mode)


def _rows(samples):
    """Reparse time before using a selector. A later row can inhibit this edge."""
    rows, units, blocked = {}, set(), set()
    probes = Counter()
    for i, sample in enumerate(islice(samples, 513)):
        if i == 512 or not isinstance(sample, dict):
            return {}
        line = sample.get("line")
        stamp, text = sample.get("time"), sample.get("text")
        if (not isinstance(stamp, str) or not reset_barrier._TIME.fullmatch(stamp)
                or not isinstance(text, str) or len(text) > 8192):
            return {}
        tick = Decimal(stamp)
        if type(line) is not int or not 0 < line < 10**13:
            return {}
        if line in rows or any(sample.get(k) for k in (
                "weak_time_field", "clipped", "truncated", "unterminated", "barrier")):
            rows[line] = None
            blocked.add(tick)
            continue
        rows[line] = None
        record = table_review._record(sample)
        if not record:
            return {}
        units.add(record.unit)
        event, cols = record.event, record.fields
        if reset_barrier.inhibited(event, cols) or reset_barrier.text_barrier(text):
            blocked.add(tick)
            continue
        if (not event or monitor._REPORT.search(event) or monitor._assertion(event, cols)
                or any(isinstance(cols.get(k), str) and monitor._REPORT.search(cols[k])
                       for k in ("severity", "level", "kind", "type"))):
            continue
        if (not all(isinstance(cols.get(k), str) and len(cols[k]) <= 192 and
                    signal_mapping._PATH.fullmatch(cols[k]) and not _UNKNOWN_TAG.fullmatch(cols[k])
                    for k in ("scope", "clock"))
                or not monitor._phases(cols) or any(p != "pre" for p in monitor._phases(cols))):
            continue
        key = tick, cols["scope"], cols["clock"], event.upper()
        probes[key] += 1
        if monitor._clock(cols) != cols["clock"] or cols["clock"].lower() in monitor._POLARITY:
            continue
        rows[line] = key, cols
    if len(units) != 1:
        return {}
    return {k: v[1] for k, v in rows.items()
            if v and v[0][0] not in blocked and probes[v[0]] == 1}


def _part(part, found, arrays):
    if not part or len(part) > 6:
        return None
    name = part[0]
    if len(part) == 1 and re.fullmatch(r"\d{1,3}'[sS]?[hHdDbBoO][\da-fA-F_]{1,256}", name):
        try:
            return "", _literal(name, None).width
        except ValueError:
            return None
    if name not in found or name in arrays:
        return None
    width = found[name][0]
    if len(part) == 1:
        return name, width
    if len(part) in (4, 6) and part[1] == "[" and part[-1] == "]":
        if len(part) == 6 and part[3] != ":":
            return None
        if all(re.fullmatch("[0-9]{1,3}", x) for x in (part[2], part[-2])):
            hi, lo = int(part[2]), int(part[-2])
            if lo <= hi < width:
                return name, hi - lo + 1
    return None


def _layout(rhs, width, found, arrays):
    if not (5 <= len(rhs) <= 192 and rhs[0] == "{" and rhs[-1] == "}"):
        return {}
    parts = [_part(part, found, arrays) for part in decl._split(rhs[1:-1])]
    if None in parts or not 2 <= len(parts) <= 32:
        return {}
    pos, result = 0, {}
    for field, size in reversed(parts):
        if field:
            result[field] = None if field in result else [pos + size - 1, pos]
        pos += size
    return result if pos == width else {}


def _local_names(ts, start, end, found):
    """A nested declaration or blocking update invalidates a pre-edge name."""
    types = decl._NET | decl._PORT | {
        "int", "integer", "shortint", "longint", "byte", "time", "genvar", "parameter",
        "localparam", "automatic", "static", "signed", "unsigned",
    }
    stack, local, declaring = [], set(), False
    for i in range(start + 2, end):
        token = ts[i]
        if token in decl._SCOPE:
            stack.append(decl._SCOPE[token])
            declaring = False
        elif stack and token == stack[-1]:
            stack.pop()
            declaring = False
        elif stack:
            if token in types:
                declaring = True
            elif token == ";":
                declaring = False
            elif token in found:
                if (declaring or ts[i-1] == "]" or ts[i+1] in ("=", "+=", "-=", "++", "--")
                        or ts[i-1] in ("++", "--")):
                    local.add(token)
    return local


def _scan(reader, module):
    src = assertion_context._source(reader, "index_claims", {"module": module})
    text = src.get("text")
    if not text or len(text) > 131072:
        return None
    ts, lines = lex_sv.tokenize(text)
    if len(ts) > 24000 or any(t.startswith("`") and t not in (
            "`timescale", "`default_nettype") for t in ts):
        return None
    found, arrays = decl.scan(text, module)
    if not found:
        return None
    drivers, guards, declarations = defaultdict(list), defaultdict(list), {}
    reads = defaultdict(list)
    for kind, scope, name, proc, detail, a, b in rtl_scan.extract(ts, lines):
        if scope != module:
            continue
        if kind == "driver":
            drivers[name].append((a, b))
            # Retain only a direct read. Never use the write port as a proxy.
            if a+5 == b and ts[a+1] in ("=", "<=") and ts[a+2] in arrays and ts[a+3] == "[":
                reads[ts[a+2]].append((a, b))
        elif kind == "guard":
            guards[a].append((proc, detail))
        elif kind == "port" and name in found:
            declarations[name] = lines[a]
    start = next(i for i, t in enumerate(ts[:-1]) if t == "module" and ts[i + 1] == module)
    end = ts.index("endmodule", start)
    type_end = decl._NET.union({"]", "int", "integer", "signed", "unsigned"})
    for i in range(start + 2, end):
        if ts[i] in found and ts[i-1] in type_end:
            declarations.setdefault(ts[i], lines[i])
    layouts = defaultdict(list)
    for owner, sites in drivers.items():
        if owner in arrays or owner not in found:
            continue
        for a, b in sites:
            if b-a > 193 or ts[a+1] not in ("=", "<=") or ts[a+2] != "{":
                continue
            fields = _layout(ts[a+2:b+1], found[owner][0], found, arrays)
            # Conditional and nested assignments are leads only. A local may
            # shadow a module name, or a generate branch may be inactive.
            direct = (ts[a-1] in ("assign", "always_comb")
                      and ts[a-2] in (";", "end", "endcase", "endgenerate"))
            if ts[a-1] in type_end:
                previous = ts[max(start, a-10):a][::-1]
                direct = ";" in previous and "wire" in previous[:previous.index(";")]
            for field, bits in fields.items():
                if bits:
                    layouts[field].append((owner, bits, lines[a], direct and len(sites) == 1))
    return dict(file=src["file"], span=(lines[start], lines[end]), ts=ts, lines=lines,
                found=found, arrays=arrays,
                layouts=layouts, drivers=drivers, guards=guards, declarations=declarations,
                reads=reads, local=_local_names(ts, start, end, found))


def _enabled(guards, row):
    for proc, expr in guards:
        if proc == "event":
            if expr != "posedge " + row["clock"]:
                return False
            if row.get("edge", "posedge") not in ("posedge", "rise", "rising"):
                return False
        elif proc == "if" and decl._NAME.fullmatch(expr):
            if _number(row.get(expr)) != 1:
                return False
        else:
            return False
    return True


def _array(item, unit, row):
    name = item["field"]
    bounds = unit["arrays"].get(name)
    if not bounds:
        return "skip"
    if name in unit["local"]:
        item["reason"] = "check_local_declaration"
        return "unresolved"
    lo, hi, packed = bounds
    item.update(bounds=[lo, hi], packed=packed)
    if not lo <= item["claimed"] <= hi:
        item["reason"] = "outside_declared_bounds"
        return "issues"
    ts, lines = unit["ts"], unit["lines"]
    access = item["access"]
    sites = (unit["reads"] if access == "read" else unit["drivers"]).get(name, [])
    if access == "unknown":
        item["reason"] = "check_access_direction"
        return "unresolved"
    if len(sites) != 1:
        item["reason"] = "check_access_site"
        return "unresolved"
    a, b = sites[0]
    item["source_line"] = lines[a]
    if access == "write" and (ts[a+1] != "[" or ts[a+3:a+5] not in (["]", "<="], ["]", "="])):
        item["reason"] = "check_selector_expression"
        return "unresolved"
    key = ts[a+4 if access == "read" else a+2]
    guards = unit["guards"].get(a, [])
    if key in unit["local"] or any(
            operand in unit["local"] for _, expr in guards for operand in expr.split()):
        item["reason"] = "check_local_declaration"
        return "unresolved"
    if re.fullmatch("[0-9]{1,9}", key):
        item["static_index"] = int(key)
        item["reason"] = "check_static_access_site"
        return "matches" if int(key) == item["claimed"] else "unresolved"
    if key not in unit["found"] or key in unit["arrays"]:
        item["reason"] = "check_selector_declaration"
        return "unresolved"
    item["selector"] = key
    width, signed, _ = unit["found"][key]
    value = _number(row.get(key))
    if (value is None or value.bit_length() > width - signed or not lo <= value <= hi
            or not _enabled(guards, row)):
        item["reason"] = "check_selector_sample"
        return "unresolved"
    item["observed"] = value
    if value == item["claimed"]:
        return "matches"
    item["reason"] = "check_selector_binding_and_enable"
    return "unresolved"


def _check(claim, unit, module, row):
    name, kind = claim["field"], claim["kind"]
    internal = ("ref", "cite", "membership", "explicit")
    item = {k: v for k, v in claim.items() if k not in internal and v is not None}
    item["module"] = module
    if claim["ref"] and row:
        item["sample_line"] = claim["ref"]
    if name in unit["declarations"]:
        item["source_line"] = unit["declarations"][name]
    if kind == "array_index":
        return _array(item, unit, row), item
    if kind == "field_width":
        if name in unit["arrays"] or name not in unit["found"]:
            return "unresolved", dict(item, reason="check_declaration")
        item["actual"] = unit["found"][name][0]
    else:
        candidates = [x for x in unit["layouts"].get(name, [])
                      if not claim.get("owner") or claim["owner"] == x[0]]
        if len(candidates) != 1:
            if kind == "annotation" or not candidates and not claim["explicit"]:
                return "skip", {}
            return "unresolved", dict(item, reason="check_layout_owner")
        owner, bits, line, direct = candidates[0]
        item.update(owner=owner, source_line=line, actual=bits)
        if kind == "annotation":
            # Never contradict a local part-select on the strength of layout alone.
            if bits == item["claimed"] or 0 <= item["claimed"][1] <= item["claimed"][0] < unit["found"][name][0]:
                return "skip", {}
            return "unresolved", dict(item, reason="check_local_vs_packed_bits")
        if not direct:
            return "unresolved", dict(item, reason="check_driver_context")
        if claim["membership"] and bits[1] <= item["claimed"][1] <= item["claimed"][0] <= bits[0]:
            return "matches", item
    return ("matches" if item["actual"] == item["claimed"] else "issues"), item


def _module(reader, claim, args, scopes):
    module = args["module"]
    row = args["rows"].get(claim["ref"], {})
    scope = row.get("scope")
    if not scope and not claim["ref"] and not module and not claim["cite"] and len(scopes) == 1:
        scope = next(iter(scopes))
    if scope:
        if scope not in args["sites"]:
            args["sites"][scope] = signal_mapping._site(reader, scope, "")
        site = args["sites"][scope]
        if not site or module and module != site[0]:
            return "", {}
        module = site[0]
    if claim["cite"] and not module:
        path, line = claim["cite"]
        results = reader.db.execute(
            "SELECT f.name FROM src s JOIN fact f ON f.fid=s.id WHERE s.path=? "
            "AND f.kind='module' AND f.first<=? AND f.last>=? LIMIT 2", (path, int(line), int(line)),
        ).fetchall()
        if len(results) == 1:
            module = results[0]["name"]
    if not module and not scopes and not claim["ref"]:
        # The partial index keeps this bounded even for a large full database.
        records = reader.db.execute(
            "SELECT name FROM fact WHERE kind='module' AND kind NOT IN "
            "('bind','driver','guard','port') LIMIT 2"
        ).fetchall()
        if len(records) == 1:
            module = records[0]["name"]
    return module, row


def _lookup(reader, tool, args):
    report = dict(checked=0, matched=0, unchecked=0, conflicts=0, issues=[],
                  unresolved=[], matches=[], partial=True,
                  scope="Static layouts and bounds. Sampled selectors do not prove access or acceptance.")
    units = {}
    scopes = {row["scope"] for row in args["rows"].values()}
    skipped = 0
    for claim in args["claims"]:
        module, row = _module(reader, claim, args, scopes)
        if not module or not decl._NAME.fullmatch(module):
            skipped += 1
            continue
        if module not in units and len(units) < 3:
            units[module] = _scan(reader, module)
        unit = units.get(module)
        if not unit:
            skipped += 1
            continue
        cite = claim["cite"]
        if cite:
            first, last = unit["span"]
            if not first <= int(cite[1]) <= last or not ("/" + unit["file"]).endswith("/" + cite[0]):
                skipped += 1
                continue
        bucket, item = _check(claim, unit, module, row)
        if bucket == "skip":
            skipped += 1
            continue
        key = {"issues": "conflicts", "matches": "matched", "unresolved": "unchecked"}[bucket]
        report[key] += 1
        if len(report[bucket]) < 4:
            report[bucket].append(item)
    report["checked"] = report["matched"] + report["conflicts"]
    if not (report["checked"] or report["unchecked"]):
        return {}
    if args["limited"] or skipped:
        report.update(limited=True, skipped=skipped, claim_limit_hit=args["limited"])
    report["status"] = ("contradicted" if report["conflicts"] else
                        "inconclusive" if report["unchecked"] or report.get("limited") else "matched")
    report["omitted_issues"] = report["conflicts"] - len(report["issues"])
    for key in ("matches", "unresolved", "issues"):
        while report[key] and len(json.dumps(report)) > 2304:
            report[key].pop()
            if key == "issues":
                report["omitted_issues"] += 1
    return report


def review(reader, draft, samples, module=""):
    """Read only bounded indexed sources selected for these exact claims."""
    if (not reader or not isinstance(draft, str) or len(draft) > 32768
            or not isinstance(module, str) or module and not decl._NAME.fullmatch(module)):
        return {}
    claims = list(islice(_extract(draft), _LIMIT + 1))
    if not claims:
        return {}
    args = dict(module=module, rows=_rows(samples), claims=claims[:_LIMIT], sites={},
                limited=len(claims) > _LIMIT)
    try:
        if hasattr(reader, "call"):
            out = reader.call("index_claims", args, _lookup)
        elif hasattr(reader, "db"):
            out = _lookup(reader, "index_claims", args)
        else:
            return {}
    except (ValueError, OSError, sqlite3.Error, RecursionError, IndexError, StopIteration):
        return {}
    return out if out and "issues" in out else {}


def hint(report):
    """Keep raw source, paths, identifiers and log text out of a Stop message."""
    for item in (report or {}).get("issues", []) + (report or {}).get("unresolved", []):
        start = f"答卷 L{item['line']}"
        if item.get("source_line"):
            start += f"，核对 RTL 第 {item['source_line']} 行"
        if item["kind"] == "array_index":
            if item.get("reason") == "check_local_declaration":
                return f"{start}。检查同名局部声明和块内赋值，确认物理下标与监视器采样对象一致。"
            if item.get("reason") == "outside_declared_bounds":
                lo, hi = item["bounds"]
                return f"{start}。数组物理下标范围为 {lo} 至 {hi}，勿与逻辑序号混用。"
            if "observed" in item:
                return (f"{start}。日志 L{item['sample_line']} 同名选择信号为 {item['observed']}，"
                        "复核绑定、使能与物理下标，勿套用逻辑序号。")
            if "static_index" in item:
                return f"{start}。该处静态数组下标为 {item['static_index']}，复核读写位置与逻辑序号。"
            return f"{start}。核对数组物理下标表达式和同拍采样，勿套用逻辑序号。"
        if item["kind"] == "field_width":
            width = f"声明宽度为 {item['actual']} 位，" if "actual" in item else ""
            return f"{start}。{width}复核字段位宽及拼接位置。"
        if "actual" in item:
            hi, lo = item["actual"]
            return f"{start}。按拼接从低位累加，核对字段所在的 [{hi}:{lo}] 与向量局部切片。"
        return f"{start}。核对字段所属寄存器及整段拼接位宽，区分局部切片。"
    if (report or {}).get("limited"):
        return "部分字段位宽或物理下标未核实，分段核对并确认对应 RTL 模块。"
    return ""
