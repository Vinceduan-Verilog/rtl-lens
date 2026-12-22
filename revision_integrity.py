"""Check embedded conversions and preserve a narrow set of sampled relations.

A broken equality is arithmetic evidence. Dropping a previously anchored
observation only calls for review. No inference about unobserved cycles.
"""

import re
from collections import Counter
from itertools import islice

import answer_consistency
import answer_numbers
import chain_coverage as chain
import consumption_review as gates
import draft_numbers
import revision_delta as delta
import table_review as table
from reverse_transaction import _READS, _WRITES, _line

_FLAGS = re.I | re.ASCII
_LIMIT = 256
_HEX = r"0x[0-9a-f](?:_?[0-9a-f]){0,63}"
_DEC = r"(?:[0-9]{1,3}(?:,[0-9]{3}){1,25}|[0-9](?:_?[0-9]){0,77})"
_MARK = r"(?:十进制|decimal) *(?:为|是|[=:])? *"
# A naked address=value may be a register readback. Require an explicit
# binding or a decimal marker. Never extract an operand from an expression.
_BIND = re.compile(rf"(?<![\w.])(?:{table._NAME}|地址|偏移(?:量)?|数值|值|数据|位图|掩码)"
                   r" *(?:=|为|是) *$", _FLAGS)
_READBACK = re.compile(r"(?:读回|读出|读取|回读|\bread(?:back)?\b).{0,50}"
                       r"(?:地址|\w*addr(?:ess)?) *(?:=|为|是) *$", _FLAGS)
_RADIX = re.compile(
    rf"(?<![\w.'+-])({_HEX}) *(?:(?:=|即|等于|换算为) *({_MARK})?({_DEC})"
    rf"|\( *{_MARK}({_DEC}) *\))", _FLAGS)
_REVERSE = re.compile(
    rf"(?<![\w.',+-])({_DEC}) *(?:=|即|等于|换算为) *((?:十六进制|hex) *[=:]? *)?({_HEX})", _FLAGS)
_TRAILING = re.compile(r" *(?:[\w'*/%+^&=|~?:\[(.\\-]|,(?=[0-9])|<<|>>|[×÷加减乘除])", _FLAGS)
_TRANSLATE = str.maketrans("（）：＝", "():=")
_ARROW = r"(?:→|->|至|到)"
_ROWS = re.compile(rf"^(?:日志 *)?L([1-9][0-9]{{0,12}}) *{_ARROW} *L([1-9][0-9]{{0,12}})"
                   r"(?: +|[:：，,] *)(.+)$", _FLAGS)
_CHANGE = re.compile(
    rf"(?<![\w.])({table._NAME})(?: *[=:：从由] *| +)({table._WORD}) *{_ARROW} *"
    rf"({table._WORD})(?![\w.'])", _FLAGS)
_CONTROL = re.compile(r"\w*?(?:valid|ready|pop|empty|fire|paired|push|full)", _FLAGS)
_UNSUPPORTED = re.compile(
    r"握手(?:信号|线|状态|逻辑|条件|前|后|延迟)|等待|待(?:消费|接纳|握手)|尚待|"
    r"将|才[能可]|预计|等到|读出|[未没不无否]|\b(?:waiting|will)\b", _FLAGS)
_SCOPE = ("Embedded unsigned hexadecimal/decimal equalities. Missing items are previously "
          "sampled single-interface transfers or adjacent numeric observations, "
          "not new contradictions or proof of causality.")


def _pairs(text):
    for m in _RADIX.finditer(text):
        yield m, m[1], m[3] or m[4], m[2] or m[4]
    for m in _REVERSE.finditer(text):
        yield m, m[3], m[1], m[2]


def _conversions(lines):
    if not any("0x" in line.lower() for line in lines):
        return
    # A vertical bar inside code may be bitwise OR, not a column boundary.
    # Ignore speculative columns and malformed rows rather than losing context.
    if any("|" in line for line in lines):
        lines = lines[:]
        for n, labels, cells in table._tables("\n".join(lines)):
            lines[n - 1] = ""
            if cells and len(labels) == len(cells):
                lines[n - 1] = "，".join(
                    v for k, (_, v) in zip(labels, cells) if not delta._uncertain(k))
    for n, line in enumerate(lines, 1):
        if "0x" not in line.lower():
            continue
        for raw in answer_numbers._END.split(line):
            context = re.sub(r"错误(?=位图|地址|码)", "", raw)
            if (delta._uncertain(context) or draft_numbers._AMBIGUOUS.search(context)
                    or answer_numbers._evaluate(raw.strip()) is not None):
                continue
            clean = raw.translate(_TRANSLATE).replace(chr(96), " ")
            clean = re.sub(r"\*\*([^*]+)\*\*", r" \1 ", clean)
            clean = re.sub(r"^[-+*] +", "", " ".join(clean.split()))
            for cell in re.split(r"[，→]|,(?![0-9])", clean):
                if "0x" not in cell.lower() or draft_numbers._math(cell.strip()) is not None:
                    continue
                for m, hexadecimal, decimal, explicit in _pairs(cell):
                    prefix = cell[max(0, m.start() - 96):m.start()]
                    if not explicit and _READBACK.search(prefix):
                        continue
                    if not (explicit or _BIND.search(prefix)):
                        continue
                    if _TRAILING.match(cell, m.end()) or re.search(r"[-+*/%&(] *$", prefix):
                        continue
                    actual = table._unsigned(hexadecimal)
                    claimed = table._unsigned(decimal.replace(",", ""))
                    if None not in (actual, claimed):
                        yield n, actual, claimed


def _conclusions(lines):
    """One cited sample per transfer claim, two per numeric change."""
    for n, ref, cells in delta._located(lines[:]):
        if not ref:
            continue
        text = " ".join(cell for _, cell in cells)
        affirmative = chain._NOT_TAKEN.sub("", text)
        if (delta._uncertain(text) or delta._OTHER.search(text) or chain._UNCERTAIN.search(text)
                or _UNSUPPORTED.search(affirmative) or any(k.lower() in ("post", "沿后") for k, _ in cells)):
            continue
        events = {x for x in answer_consistency._EVENT.findall(text) if x.lower() not in table._PHASE}
        events.update(cell for k, cell in cells if k.lower() in ("事件", "event"))
        negative = text != affirmative
        positive = bool(chain._TAKEN.search(affirmative))
        if negative != positive and len(events) <= 1:
            controls = [(k, table._unsigned(v)) for k, v in table._ASSIGN.findall(text)
                        if _CONTROL.fullmatch(k)]
            yield n, (ref,), "", (positive,), (next(iter(events), None), controls)
    for n, line in enumerate(lines, 1):
        if "L" not in line.upper():
            continue
        line = " ".join(line.replace(chr(96), " ").replace("**", " ").split())
        for part in re.split(r"[。；;]", line):
            match = _ROWS.fullmatch(re.sub(r"^[-*+] +", "", part.strip()))
            if not match or delta._uncertain(part) or delta._OTHER.search(match[3]):
                continue
            refs = int(match[1]), int(match[2])
            if refs[1] != refs[0] + 1:
                continue
            for m in _CHANGE.finditer(match[3]):
                if m[1].lower() in delta._META or _TRAILING.match(match[3], m.end()):
                    continue
                values = table._unsigned(m[2]), table._unsigned(m[3])
                if None not in values and values[0] != values[1]:
                    yield n, refs, m[1], values, None


def _handshake(probe):
    if probe.phase != "pre" or (probe.port == "?" and probe.label in _READS | _WRITES):
        return None
    keys = {k for k in probe.fields if _CONTROL.fullmatch(k)}
    for prefix in ("", "r", "r_", "w", "w_"):
        if keys == {prefix + "valid", prefix + "ready"}:
            pair = {k[len(prefix):]: probe.fields[k] for k in keys}
            status, _ = gates._transfer(pair)
            if status != gates._UNKNOWN:
                return status == gates._SUPPORTED
    return None


def _verified(claims, rows):
    verified = {}
    for n, refs, key, values, context in claims:
        if not all(ref in rows for ref in refs):
            continue
        left = rows[refs[0]]
        if key:
            right = rows[refs[1]]
            if ((left.scope, left.clock) != (right.scope, right.clock)
                    or left.tick > right.tick
                    or left.tick == right.tick and (left.phase, right.phase) != ("pre", "post")
                    or values != tuple(table._unsigned(p.fields.get(key)) for p in (left, right))):
                continue
        else:
            event, controls = context
            if (event and event != left.label) or _handshake(left) != values[0]:
                continue
            if any(v is None or v != table._unsigned(left.fields.get(k)) for k, v in controls):
                continue
        verified.setdefault((refs, key, values), n)
    return verified


def _lost(before, after, draft, rows):
    lost = []
    absent = before.keys() - after.keys()
    # Two exact line-bound assignments can replace one compact transition.
    literals = {}
    if any(key for _, key, _ in absent):
        claims = list(islice(delta._claims(draft), _LIMIT + 1))
        if len(claims) > _LIMIT:
            return [], True
        _, literals = delta._evaluate(claims, rows, {})
    for refs, key, values in sorted(absent):
        item = dict(line=before[refs, key, values], log_lines=list(refs))
        if key:
            if all((ref, key) in literals for ref in refs):
                continue
            item.update(kind="sample_change", field=key, values=list(map(str, values)))
        else:
            item.update(kind="handshake", accepted=values[0])
        lost.append(item)
    return lost, False


def review(draft, samples, previous=None):
    """Keep direct conflicts separate from changes needing a second look."""
    if any(not isinstance(t, str) or len(t) > 32768 for t in (draft, previous or "")):
        return {}
    now, old = (delta._plain(t) for t in (draft, previous or ""))
    current, prior = (list(islice(_conversions(lines), _LIMIT + 1)) for lines in (now, old))
    limited = max(len(current), len(prior)) > _LIMIT
    issues = [dict(line=n, kind="radix_equivalence", hex_value=hex(a),
                   expected_decimal=str(a), claimed_decimal=str(b))
              for n, a, b in current[:_LIMIT] if a != b]
    lost = []
    checked = min(_LIMIT, len(current))
    unchecked = 0
    if previous and samples:
        before = list(islice(_conclusions(old), _LIMIT + 1))
        if before:
            after = list(islice(_conclusions(now), _LIMIT + 1))
            limited |= max(len(before), len(after)) > _LIMIT
            if not limited:
                wanted = {i for _, refs, *_ in before + after for i in refs}
                rows = delta._evidence(samples, wanted, set())
                supported = _verified(before, rows)
                checked += len(supported)
                unchecked += len(before) - len(supported)
                lost, limited = _lost(supported, _verified(after, rows), draft, rows)
    if not issues and not lost and not limited:
        return {}
    result = dict(status="contradicted" if issues else "review_required", partial=True,
                  checked=checked, unchecked=unchecked, conflicts=len(issues),
                  issues=issues[:4], omitted_issues=max(0, len(issues) - 4),
                  limited=limited, scope=_SCOPE)
    if previous is not None:
        counts = [Counter((a, b) for _, a, b in claims if a != b) for claims in (current, prior)]
        result.update(introduced=None if limited else sum((counts[0] - counts[1]).values()),
                      missing=lost[:4], omitted_missing=max(0, len(lost) - 4))
    return result


def hint(report):
    """Never interpolate draft or log text into an instruction."""
    for item in report.get("issues", [])[:1]:
        n = item.get("line")
        if _line(n):
            return f"复核答卷第 {n} 行的十六进制与十进制换算，两处数值不相等。"
    for item in report.get("missing", [])[:1]:
        n, refs = item.get("line"), item.get("log_lines")
        if (_line(n) and isinstance(refs, list) and 1 <= len(refs) <= 2
                and all(_line(i) for i in refs)):
            label = "、".join(f"L{i}" for i in refs)
            return f"核对首稿第 {n} 行引用的日志 {label}，修订后未再确认该采样关系。"
    return ""
