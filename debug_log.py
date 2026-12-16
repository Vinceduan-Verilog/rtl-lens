"""Extract bounded hints from pasted simulation logs, never from external paths."""

import re


MAX_TEXT = 4096
MAX_ITEMS = 6
_LOCATION = re.compile(
    r"""(?<![A-Za-z0-9_$+@.-])([A-Za-z0-9_$][A-Za-z0-9_$+@.-]{0,235}\.(?:svh?|svi|vh?))"""
    r"""["']?[ \t]*(?:[(（][ \t]*([0-9]{1,10})[ \t]*[)）]"""
    r"""|(?:[,:，：][ \t]*(?:line[ \t]*(?:[:#][ \t]*)?)?|line[ \t]*(?:[:：#][ \t]*)?)"""
    r"""([0-9]{1,10})(?![A-Za-z0-9_]))""",
    re.ASCII | re.IGNORECASE,
)
_ID = re.compile(r"\[([A-Za-z_$][A-Za-z0-9_$.:/+ -]{0,95})\]")
_UVM_LEVEL = re.compile(r"(?<![A-Za-z0-9_$])UVM_(?:INFO|WARNING|ERROR|FATAL)\b", re.I | re.ASCII)
_SEVERITY = re.compile(
    r"(?<![A-Za-z0-9_$])(?:(?:UVM_)?(?:ERROR|FATAL)(?![A-Za-z0-9_$])"
    r"|assertion[ \t]+(?:failed|failure)\b|断言失败)",
    re.I | re.ASCII,
)
_SUMMARY = re.compile(r"UVM_(?:ERROR|FATAL)\s*:\s*\d+\s*$", re.I)
_INDEX = r"(?:\[[0-9]{1,10}\])*"
_NAME = r"[a-zA-Z_$][a-zA-Z0-9_$]*" + _INDEX
_HIER = re.compile(r"(?<![A-Za-z0-9_$./\\])" + _NAME + r"(?:\." + _NAME + r")*")
_ROOT = {"uvm_test_top", "uvm_top", "uvm_root", "tb", "top", "dut", "$root"}
_CALLS = {"uvm_report_" + level for level in ("error", "fatal", "warning")}
_CALLS.update(
    "\x60uvm_" + level + suffix
    for level in ("error", "fatal", "warning")
    for suffix in ("", "_context")
)
_REPORT_SEVERITIES = {"UVM_ERROR", "UVM_WARNING", "UVM_FATAL"}
_TOKEN = re.compile(
    r'//.*|/\*.*?(?:\*/|\Z)|"(?:[^"\\]|\\.)*(?:"|\\?\Z)|\\\S*|[\x60a-zA-Z_$][a-zA-Z0-9_$]*|\S'
)


def _add(items, entry):
    if len(items) < MAX_ITEMS and entry not in items:
        items.append(entry)


def _ids(line):
    for m in _ID.finditer(line):
        value = m[1].strip()
        # Reject bus/array indices. A severity label may directly precede [ID].
        prefix = line[max(0, m.start() - 11) : m.start()]
        if prefix and re.match(r"[a-zA-Z0-9_$]", prefix[-1]):
            if not prefix.upper().endswith(("UVM_ERROR", "UVM_FATAL", "UVM_WARNING")):
                continue
        if ".." not in value and ":/" not in value and " /" not in value:
            yield value


def _components(line):
    for m in _HIER.finditer(line):
        value = m[0]
        if len(value) > 256 or line[m.end() : m.end() + 1] in ("/", "\\"):
            continue
        parts = value.split(".")
        root = parts[0].split("[")[0]
        if len(parts) == 1:
            if root in ("uvm_test_top", "uvm_top"):
                yield value
        elif parts[-1].lower() not in ("v", "sv", "svh", "svi", "vh", "log", "txt"):
            if (
                root in _ROOT
                or root.endswith(("_tb", "_top"))
                or any(p.startswith("u_") or p == "dut" for p in parts)
            ):
                yield value


def parse(text):
    """Use the first 4096 characters. Results are candidates in encounter order."""
    if not isinstance(text, str):
        raise ValueError("Expected pasted log text")
    out = {"locations": [], "ids": [], "components": []}
    for line in text[:MAX_TEXT].splitlines():
        locations, ids, components = [], [], []
        for match in _LOCATION.finditer(line):
            number = int(match[2] or match[3])
            if 1 <= number <= 2_000_000_000:
                _add(locations, {"file": match[1], "line": number})
        for value in _ids(line):
            _add(ids, value)
        for value in _components(line):
            _add(components, value)
        for key, values in (("locations", locations), ("ids", ids), ("components", components)):
            for value in values:
                _add(out[key], value)
        if "first_error" in out or _SUMMARY.search(line):
            continue
        # A warning can mention an error in its message or ID.
        severity = _UVM_LEVEL.search(line)
        if severity and severity[0].upper() in ("UVM_INFO", "UVM_WARNING"):
            continue
        severity = severity or _SEVERITY.search(line)
        if severity:
            # Reconstruct a summary without echoing raw paths or arbitrary prose.
            fields = [severity[0].upper()]
            if locations:
                fields.append("{file}:{line}".format(**locations[0]))
            if ids:
                fields.append("[" + ids[0] + "]")
            if components:
                fields.append(components[0])
            out["first_error"] = " ".join(fields)[:240]
    return out


def report_match(line, ids):
    """Return the first exact literal ID in a same-line UVM diagnostic call."""
    if not ids:
        return None
    if isinstance(ids, str):
        ids = (ids,)
    line = line[:MAX_TEXT].split("\n", 1)[0].split("\r", 1)[0]
    if "uvm_" not in line or not any(item in line for item in ids):
        return None
    tokens = [m[0] for m in _TOKEN.finditer(line) if not m[0].startswith(("//", "/*"))]
    for i, name in enumerate(tokens):
        if name not in _CALLS and name != "uvm_report":
            continue
        if i + 1 >= len(tokens) or tokens[i + 1] != "(":
            continue
        k = i + 2
        if name == "uvm_report":
            if k + 1 >= len(tokens) or tokens[k] not in _REPORT_SEVERITIES or tokens[k + 1] != ",":
                continue
            k += 2
        named = tokens[k : k + 3] == [".", "id", "("]
        if named:
            k += 3
        if k + 1 >= len(tokens) or tokens[k + 1] != (")" if named else ","):
            continue
        value = tokens[k]
        if value.startswith('"') and value.endswith('"') and value[1:-1] in ids:
            return value[1:-1]
    return None
