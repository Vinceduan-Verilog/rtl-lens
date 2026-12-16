"""Bounded source hints for choosing a first-pass verification scan.

Only the first 64 KiB of eligible files are inspected. An unexpanded macro,
late declaration, or larger file may require an explicit full scan. No path
names or include targets are resolved and conditional branches stay visible.
"""

from pathlib import Path
import re


HEAD_BYTES = 64 * 1024
SV_MAX_BYTES = 8 * 1024**2
V_MAX_BYTES = 1024**2
_LIMITS = {ext: SV_MAX_BYTES for ext in (".sv", ".svh", ".svi", ".vh")}
_LIMITS[".v"] = V_MAX_BYTES

# Reject uninteresting prefixes before the lexical pass on common RTL.
_MARKERS = (
    b"class",
    b"uvm_",
    b"UVM_",
    b"connect",
    b"run_test",
    b"config_db",
    b"type_id",
    b"_phase",
    b"start_item",
    b"finish_item",
    b"covergroup",
    b"clocking",
    b"virtual",
)

# Treat clipped quotes and block comments as extending to the end of the sample.
_MASK = re.compile(rb'//[^\r\n]*|/\*.*?(?:\*/|\Z)|"(?:[^"\\]|\\.)*(?:"|\\?\Z)|\\\S*', re.S)
_UVM_HEADER = re.compile(rb'"(?:[^"\r\n]*[/\\])?uvm_[a-z0-9_]+\.(?:svh?|vh?)"', re.I)
_HINT = re.compile(
    rb"(?<![\w$])(?:"
    rb"(?:uvm|UVM)_\w+|class\s+[a-zA-Z_$]|virtual\s+interface\b"
    rb"|covergroup\b|clocking\b|config_db\s*(?:#|::)"
    rb"|(?:start_item|finish_item)\s*\("
    rb"|(?<!\.)run_test\s*\("
    rb"|(?:build|connect|end_of_elaboration|start_of_simulation|run|check|report|final)_phase\s*\("
    rb")"
    rb"|[\w$\]\)]\s*\.\s*connect\s*\("
    rb"|::\s*type_id\s*::\s*(?:create|set_type_override|set_inst_override)\s*\("
    rb"|\x60include\s+\x01"
)


def _mask(match):
    text = match[0]
    if text.startswith(b'"') and _UVM_HEADER.fullmatch(text):
        # Only meaningful if immediately preceded by an include directive.
        return b" \x01 "
    return b" "


def likely(path: Path, size: int) -> bool:
    """Return a conservative first-pass hint using the caller's stat size in bytes."""
    if not 0 < size <= _LIMITS.get(path.suffix.lower(), 0):
        return False
    try:
        with path.open("rb", buffering=0) as source:
            data = source.read(min(size, HEAD_BYTES))
    except OSError:
        return False
    if b"\x00" in data or not any(marker in data for marker in _MARKERS):
        return False
    return bool(_HINT.search(_MASK.sub(_mask, data)))
