"""Line-addressed draft changes. Operate on caller-supplied strings only."""

import hashlib
import re
from collections import Counter

_COUNT = 8
_BREAKS = re.compile(r"[\x00\x0b\x0c\x1c-\x1e\x85\u2028\u2029]|\r(?!\n)")
SCHEMA = {
    "type": "array", "minItems": 1, "maxItems": _COUNT,
    "description": "With previous_draft instead of draft. Replace exact original lines in memory. "
                   "Use 1-based draft coordinates, not log lines. No file changes.",
    "items": {
        "type": "object", "required": ["line", "old", "new"], "additionalProperties": False,
        "properties": {
            "line": {"type": "integer", "minimum": 1, "maximum": 32768},
            "old": {"type": "string", "maxLength": 2048},
            "new": {"type": "string", "maxLength": 2048},
        },
    },
}


def _digest(text):
    try:
        return hashlib.sha256(text.encode("utf8")).hexdigest()
    except UnicodeError as exc:
        raise ValueError("Expected a valid Unicode draft.") from exc


def apply(previous, edits, maximum=4096):
    """All coordinates refer to the original. No fuzzy matching or partial apply."""
    if (not isinstance(previous, str) or not 1 <= len(previous) <= maximum
            or not previous.strip() or _BREAKS.search(previous)):
        raise ValueError("Supply one bounded nonempty original using LF or CRLF.")
    if not isinstance(edits, list) or not 1 <= len(edits) <= _COUNT:
        raise ValueError("Use 1..8 line edits.")
    lines = previous.splitlines(keepends=True)
    changed = set()
    for edit in edits:
        if not isinstance(edit, dict) or set(edit) != {"line", "old", "new"}:
            raise ValueError("Each edit needs exactly line, old and new.")
        line, old, new = edit["line"], edit["old"], edit["new"]
        if (type(line) is not int or not 1 <= line <= len(lines) or line in changed
                or any(not isinstance(s, str) or len(s) > 2048 or _BREAKS.search(s)
                       for s in (old, new)) or "\n" in old or new.count("\n") > 7):
            raise ValueError("Use distinct original line numbers and bounded line edits.")
        raw = lines[line - 1]
        if raw.rstrip("\r\n") != old:
            raise ValueError("Edit does not match the original draft at line %d." % line)
        end = raw[len(old):]
        separator = end or ("\r\n" if "\r\n" in previous else "\n")
        value = new.replace("\r\n", "\n").replace("\n", separator)
        if value == old:
            raise ValueError("An edit must change the original line.")
        lines[line - 1] = value + end
        changed.add(line)
    merged = "".join(lines)
    if not merged.strip() or len(merged) > maximum:
        raise ValueError("Edited draft empty or over the limit.")
    return merged, dict(original_sha256=_digest(previous), edited_sha256=_digest(merged),
                        original_lines=sorted(changed), scope="In-memory replacements only.")


def resolve(args):
    if not isinstance(args, dict) or "edits" not in args:
        return args, None
    if "draft" in args:
        raise ValueError("Use previous_draft with edits or draft, never both forms.")
    updated = dict(args)
    updated["draft"], receipt = apply(args.get("previous_draft"), updated.pop("edits"))
    return updated, receipt


def changes(previous, current):
    """A formatting-insensitive inventory, not proof that meaning was preserved."""
    def rows(value):
        return Counter(s.strip() for s in value.splitlines() if s.strip())

    before, after = rows(previous), rows(current)
    lost = sum((before - after).values())
    added = sum((after - before).values())
    return dict(missing_or_replaced=lost, added_or_replaced=added,
                broad=lost >= 6 and lost * 2 >= sum(before.values()),
                scope="Nonempty trimmed line counts only. Order is not checked.")


def plan(result, draft):
    """Targets for the next edit. Never include draft or evidence text in guidance."""
    if not draft:
        return
    count = len(draft.splitlines())
    lines = sorted({i.get("line") for i in result.get("issues", [])
                    if type(i.get("line")) is int and 1 <= i["line"] <= count})
    result["edit_plan"] = {
        "draft_lines": count, "characters": len(draft), "check_lines": lines[:8],
        "more": len(lines) > 8, "scope": "Draft coordinates. Keep unaffected evidence and SVA.",
    }


def prompt(result):
    plan = result.get("edit_plan", {})
    refs = [str(i) for i in plan.get("check_lines", [])[:8] if type(i) is int and 0 < i <= 32768]
    focus = ("优先核实原答卷第 " + "、".join(refs) + " 行。") if refs else ""
    return (focus + "在首稿上逐处改，缺证据只在对应段落补一句。保留其余已核实的原句、"
            "表格行、数组下标和完整断言，不重排全文。核对新增的换算与单位，按日志行复核时刻，"
            "保留握手和前后态、复测输入与对照。只提交一次完整中文答卷，不输出补丁。")
