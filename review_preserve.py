"""Retain cited comparison sites across edits. Citations do not prove execution."""

import re
from collections import defaultdict

import table_review as table
from failure_sites import _REFERENCE


_CHECK = re.compile(
    r"检查器|检查点|校验|比较|比对|不匹配|失配|失败条件|失败点|报错|越界检查|"
    r"\b(?:scoreboard|checker|compare|mismatch|assert|uvm_(?:report_)?(?:fatal|error))\b|"
    r"\$(?:fatal|error|stop)\b",
    re.ASCII | re.I,
)
_SUFFIX = re.compile(r"\.(?:svh?|vh?|svi)")
_EXCLUDE = re.compile(
    r"并非|不是|误引|写错|反例|排除(?:了)?该|不应引用|不要使用|示例|举例|例如|"
    r"\b(?:incorrect|instead of|rejected|example|wrong)\b", re.ASCII | re.I
)
_END = re.compile(r"\s*[-–—~至]\s*[Ll]?([1-9][0-9]{0,8})(?![\w])", re.ASCII)
_NEXT = re.compile(r"(?:及|和|与|、|，|,|以及)\s*[:：]([1-9][0-9]{0,8})(?![\w])", re.ASCII)
_ZH_LINE = re.compile(r"(\.(?:svh?|vh?|svi))\s*第\s*([1-9][0-9]{0,8})\s*行", re.ASCII)
_GUARD = re.compile(r"(?<![\w$.])(if|assert)\s*\(", re.ASCII)
_ID = r"[a-zA-Z_][a-zA-Z_0-9]{0,63}"
_SIGNAL = rf"{_ID}(?:\s*\[\s*(?:{_ID}|[0-9]{{1,9}}(?:\s*:\s*[0-9]{{1,9}})?)\s*\])?"
_CMP = re.compile(
    rf"(?<![\w.$])({_SIGNAL})\s*(===?|!==?|>=?|<=?)\s*"
    rf"({_SIGNAL}|0[xX][0-9a-fA-F_]{{1,64}}|[0-9]{{1,32}})(?![\w.']|\s*\[)",
    re.ASCII,
)
_MAX_SITES = 48
_ROW = re.compile(r"(?:日志(?:行)?\s*)?L([1-9][0-9]{0,15})(?:\s*[:：]\s*|\s+)(.+)", re.ASCII | re.I)
_ASSIGNMENT = re.compile(rf"({_ID})\s*=\s*(0[xX][0-9a-fA-F_]{{1,64}}|[0-9]{{1,32}})"
                         r"(?:$|[\s,，、]+)", re.ASCII)


def _references(line):
    """Read bounded source coordinates only. Never open a path supplied by a draft."""
    line = _ZH_LINE.sub(r"\1:\2", line)
    refs = list(_REFERENCE.finditer(line))
    for ref in refs:
        name = re.sub(r"^(?:\./)+", "", ref[1])
        first = int(ref[2])
        if not first or any(p in ("", ".", "..") for p in name.split("/")):
            continue
        tail = _END.match(line, ref.end())
        end = int(tail[1]) if tail else first
        if first <= end < first + 32:
            yield name, first, end
        if len(refs) == 1:
            # Keep shorthand only after a list separator, not a time or bit slice.
            for more in _NEXT.finditer(line, ref.end(), ref.end() + 80):
                yield name, int(more[1]), int(more[1])


def _guards(clause):
    """Keep short literal conditions, including two levels of grouped terms."""
    for match in _GUARD.finditer(clause):
        depth = 1
        start = match.end()
        for i in range(start, min(len(clause), start + 161)):
            if clause[i] == "(":
                depth += 1
                if depth > 3:
                    break
            elif clause[i] == ")":
                depth -= 1
                if depth == 0:
                    yield match[1], "".join(clause[start:i].split()), "#guard"
                    break


def _sites(lines):
    """Use prose only. Installation paths, user prose and operand names stay local."""
    found = {}
    for n, raw in enumerate(lines, 1):
        if len(raw) > 4096 or not _SUFFIX.search(raw):
            continue
        text = raw.replace("\\", "/").replace("\x60", " ").replace("**", " ")
        for clause in re.split(r"[。；;\n]", text):
            if not _SUFFIX.search(clause) or _EXCLUDE.search(clause):
                continue
            pairs = {("".join(a.split()), op, "".join(b.split()))
                     for a, op, b in _CMP.findall(clause)}
            if not _CHECK.search(clause) and not pairs:
                continue
            pairs.update(_guards(clause))
            refs = list(_references(clause))
            # Comparisons are hints only. Do not associate multiple conditions
            # with arbitrary citations just because they share a paragraph.
            for site in refs:
                if site not in found and len(found) >= _MAX_SITES:
                    return found, True
                _, claims = found.setdefault(site, (n, set()))
                if len(refs) == 1:
                    claims.update(pairs)
    return found, False


def anchor(result, lines):
    """Only the answer coordinates are suitable for an untrusted Stop prompt."""
    sites, clipped = _sites(lines)
    if sites:
        refs = sorted({line for line, _ in sites.values()})
        result["checker_anchors"] = dict(
            lines=refs[:2] + refs[2:][-2:], limited=clipped or len(refs) > 4,
            scope="Draft lines citing possible checks. Verify source, comparison and enable.",
        )


def _literal_rows(lines):
    """Accept only short, complete L<n> field=value rows. Ignore expressions and prose."""
    for n, raw in enumerate(lines, 1):
        if len(raw) > 512:
            continue
        text = raw.replace("\x60", " ").replace("**", " ").strip().rstrip("。")
        match = _ROW.fullmatch(text)
        if not match:
            continue
        fields = []
        start = 0
        while start < len(match[2]):
            field = _ASSIGNMENT.match(match[2], start)
            if not field or len(fields) >= 8:
                break
            value = table._unsigned(field[2])
            if value is None:
                break
            fields.append((field[1], value))
            start = field.end()
        else:
            for key, value in fields:
                yield int(match[1]), key, value, n


def _drift(previous, current, samples):
    """Detect appended values even if the revised answer still quotes the correct one."""
    prior = defaultdict(set)
    for row, name, value, _ in _literal_rows(previous):
        prior[row, name].add(value)
    changes = [(row, name, line) for row, name, value, line in _literal_rows(current)
               if (row, name) in prior and value not in prior[row, name]]
    if not changes:
        return []
    keys = {row for row, _, _ in changes}
    records = {s["line"]: table._record(s) for s in samples if s["line"] in keys}
    issues = []
    for row, name, line in changes:
        record = records.get(row)
        if record and prior[row, name] == {table._unsigned(record.fields.get(name))}:
            issues.append(dict(line=line, log_line=row, field=name))
            if len(issues) == 4:
                break
    return issues


def compare(delta, previous, current, samples):
    """Do not auto-accept a changed citation or promote a citation loss to a conflict."""
    drift = _drift(previous, current, samples)
    if drift:
        delta["changed_claims"] = drift
        if delta["status"] == "compared":
            delta["status"] = "inspect"
    before, clipped = _sites(previous)
    if not before:
        return
    after, limited = _sites(current)
    if clipped or limited:
        delta["guard"]["limited"] = True
        delta["checker_limited"] = True
    else:
        paths = defaultdict(set)
        for path, _, _ in after:
            paths[path.split("/")[-1]].add(path)
        missing = []
        for (path, start, end), (line, comparisons) in before.items():
            # Adding an unambiguous directory may clarify a bare basename.
            # Removing one cannot preserve the identity of a same-named file.
            names = paths.get(path, set())
            same = next(iter(names)) if len(names) == 1 else path
            matches = [pairs for (name, lo, hi), (_, pairs) in after.items()
                       if name == same and lo <= start <= end <= hi]
            revised = set().union(*matches)
            operands = {(x, y) for x, _, y in comparisons}
            if not matches or not comparisons <= revised:
                missing.append(dict(line=line, source_line=start,
                                    reason="comparison" if matches else "citation"))
            elif any((x, y) in operands for x, _, y in revised - comparisons):
                missing.append(dict(line=line, source_line=start, reason="operator"))
        if not missing:
            return
        delta["missing_checker_count"] = len(missing)
        delta["missing_checkers"] = missing[:4]
    if delta["status"] == "compared":
        delta["status"] = "inspect"
