"""Translate bounded, same-clock samples into a physical ownership ledger."""

from collections import Counter
from decimal import Decimal
import json
import re

from evidence import _LOG_TIME, confidence_notes, on_final_edge
from reset_barrier import inhibited, mapped_label, plausible, text_barrier
from sample_check import _number

# Required columns and optional columns, independent of the source spelling.
_SCHEMA = {
    "pick": (("slot",), ("busy",)),
    "accept": (("slot", "stream", "id"), ("addr",)),
    "return": (("id",), ("slot", "last", "data")),
    "replay": (("slot", "stream"), ("last", "data")),
    "retire": (("slot", "stream"), ()),
    "flush": ((), ()),
    "reset": ((), ()),
}
_NAME = r"[A-Za-z_][0-9A-Za-z_]{0,79}"
_LABEL = re.compile(r"[a-zA-Z_][a-zA-Z_0-9.:-]{0,79}")
_VALUE = re.compile(rf"({_NAME}|[0-9]{{1,16}})(?:\[({_NAME}|[0-9]{{1,3}})\])?")
_MAX_INTEGER = (1 << 53) - 1
_MAX_RULES = 32
_MAX_EVENTS_PER_SAMPLE = 128
_MAX_WORK = 1200000
# Timestamp parts can be separate words, e.g. "@ 10 ns" or "time : 10".
_TIME_PART = re.compile(
    r"(?:[0-9]+(?:\.[0-9]+)?(?:[munpf]?s)?|(?:time_)?[munpf]?s|\$?time|t|ts|timestamp|[:=#])",
    re.IGNORECASE | re.ASCII,
)


def _reference(token):
    found = _VALUE.fullmatch(token)
    if not found:
        raise ValueError("Use a field name, decimal constant or mask[index]")
    key, bit = found.groups()
    return (
        int(key) if key.isdigit() else key,
        int(bit) if bit is not None and bit.isdigit() else bit,
    )


def _resolve(ref, fields):
    name, bit = ref
    value = name if isinstance(name, int) else _number(fields.get(name))
    if value is None or bit is None:
        return value
    index = bit if isinstance(bit, int) else _number(fields.get(bit))
    return (value >> index) & 1 if index is not None and index < 256 else None


def parse_map(text):
    """Literal names and bit selections only. No substitutions or expression evaluation."""
    if not isinstance(text, str) or len(text) > 4096 or "\0" in text:
        raise ValueError("Supply at most 4096 characters of event map rules")
    rules = {}
    size = 0
    for line in text.splitlines():
        for raw in line.partition("#")[0].split(";"):
            parts = raw.split()
            if not parts:
                continue
            if len(parts) < 2 or parts[1].lower() not in _SCHEMA:
                raise ValueError("Expected labels, an event kind and key=field assignments")
            labels = parts[0].split(",")
            kind = parts[1].lower()
            required, optional = _SCHEMA[kind]
            fields = {}
            for assignment in parts[2:]:
                key, sep, token = assignment.partition("=")
                if (
                    not sep
                    or key in fields
                    or key not in required + optional + ("has", "if")
                    or (key == "has" and not re.fullmatch(_NAME, token))
                ):
                    raise ValueError("Invalid or duplicate field in " + kind + " rule")
                fields[key] = _reference(token)
            missing = set(required) - fields.keys()
            if missing:
                raise ValueError("Missing " + kind + " field(s): " + ", ".join(sorted(missing)))
            presence = fields.pop("has", (None, None))[0]
            enable = fields.pop("if", None)
            for label in labels:
                if not _LABEL.fullmatch(label):
                    raise ValueError("Expected one or more comma-separated event labels")
                rule = (kind, presence, enable, fields)
                size += 1
                if size > _MAX_RULES or rule in rules.get(label, ()):
                    raise ValueError("Use at most 32 distinct label/rule combinations")
                rules.setdefault(label, []).append(rule)
    if not rules:
        raise ValueError("Empty event map")
    return rules


def load_map(capture, path):
    from evidence import Source

    if capture.summary()["format"] == "vcd":
        raise ValueError("Event maps require a sampled text log or JSONL")
    return parse_map(Source(path).configuration(16384))


def _decode(text, is_json, rules):
    # Ignore unrelated records. Reject duplicate columns in recognized samples.
    if is_json:
        # The capture reader has already validated JSON, including duplicate keys.
        fields = json.loads(text, parse_int=str)
        label = fields.get("event")
    else:
        fields = {}
        labels = []
        duplicate = False
        bare_words = 0
        for word in text.split():
            name, sep, value = word.partition("=")
            if sep:
                if name == "event" and name in fields:
                    raise ValueError("Duplicate event label")
                duplicate |= name in fields
                fields[name] = value
            elif word in rules or (not rules and word.lower() in _SCHEMA):
                # Only the first bare non-time word can introduce a canonical
                # transaction. Preserve duplicate labels and strict barriers.
                if (
                    bare_words and not labels and not rules
                    and word.lower() not in ("reset", "flush")
                ):
                    continue
                labels.append(word)
            elif not word.startswith("@") and not (
                _TIME_PART.fullmatch(word) or _LOG_TIME.fullmatch(word)
            ):
                bare_words += 1
        if "event" in fields:
            label = fields["event"]
            if any(word != label if rules else word.lower() != label.lower() for word in labels):
                raise ValueError("Conflicting event labels")
        elif len(labels) > 1:
            raise ValueError("Multiple event labels")
        else:
            label = labels[0] if labels else None
            if label and not rules and label.lower() in ("flush", "reset") and bare_words:
                raise ValueError("Use an explicit event= for reset or flush in free text")
        recognized = isinstance(label, str) and (
            label in rules if rules else label.lower() in _SCHEMA
        )
        if duplicate and recognized:
            raise ValueError("Duplicate log field")
    if not isinstance(label, str):
        return None, fields
    return (label if rules else label.lower()), fields


def _event(kind, fields, columns, line, unknown):
    required, optional = _SCHEMA[kind]
    evt = dict(kind=kind, line=line)
    for name in required + optional:
        if name in optional and name not in (fields if columns is None else columns):
            continue
        value = _number(fields.get(name)) if columns is None else _resolve(columns[name], fields)
        if value is None:
            if name in ("busy", "addr", "data"):
                unknown[name] += 1
                continue
            raise ValueError("Missing or unknown " + name + " on " + kind)
        if name in ("busy", "last") and value > 1:
            raise ValueError("Expected one bit for " + name)
        if name in ("slot", "stream", "id") and value > _MAX_INTEGER:
            raise ValueError("Identifier exceeds the interoperable integer range")
        evt[name] = value
    if "last" in optional:
        evt.setdefault("last", 1)
    return evt


def _translate(text, line, is_json, rules, unknown):
    label, fields = _decode(text, is_json, rules)
    # The same-clock ledger must not infer RESET semantics from a signal
    # name or silently join live owners across an unmodelled reset. Tagged
    # CDC probes have their own link-specific reset semantics.
    suspect = False
    if is_json:
        if plausible(text) or "\\" in text:
            suspect = inhibited(label, fields, mapped=mapped_label(label, rules))
    elif plausible(text) and not any(w.startswith("CDC_") for w in text.split()[:2]):
        suspect = text_barrier(text, mapped=mapped_label(label, rules))
    error = "Unmapped reset or flush. Supply an explicit event or enable it in the event map."
    if not rules:
        if suspect and label not in ("reset", "flush"):
            raise ValueError(error)
        if label in _SCHEMA:
            yield _event(label, fields, None, line, unknown)
        return
    for kind, presence, enable, columns in rules.get(label, ()):
        if presence is not None and presence not in fields:
            continue
        if enable is not None:
            valid = _resolve(enable, fields)
            if valid not in (0, 1):
                raise ValueError("Missing or unknown enable for " + kind)
            if not valid:
                continue
        if kind in ("reset", "flush"):
            suspect = False
        yield _event(kind, fields, columns, line, unknown)
    if suspect:
        raise ValueError(error)


class _Samples:
    """Commit only complete timestamp groups. Never bridge an untrusted gap."""

    def __init__(self, ledger, fmt, rules):
        self.ledger = ledger
        self.is_json = fmt == "jsonl"
        self.rules = rules
        self.events = []
        self.time = None
        # Downstream monitors may be timed without mapping to ledger events.
        self.last_timed = None
        self.tick = None
        self.committed = None
        self.groups = 0
        self.unmapped = 0
        self.errors = []
        self.unknown = Counter()
        self.channels = Counter()
        self.work = 0
        self.first = self.mark = None
        self.rows = 0
        self._pending_unknown = Counter()

    def commit(self):
        if self.events and not self.ledger.stopped:
            if not self.groups:
                self.ledger.checks.initial_reset = any(e["kind"] == "reset" for e in self.events)
            self.ledger.step(self.time, self.events)
            if self.ledger.stopped:
                self.events = []
                return
            self.channels.update(e["kind"] for e in self.events)
            self.committed = self.time
            self.groups += 1
            self.events = []

    def visit(self, row):
        mark = self.mark is not None and self.rows % 1024 == 0
        try:
            events = list(
                _translate(
                    row["text"],
                    row["line"],
                    self.is_json,
                    self.rules,
                    self._pending_unknown if mark else self.unknown,
                )
            )
            if self.work + 1 + len(events) > _MAX_WORK:
                raise ValueError("Translation budget reached")
            if not events:
                if row["time"]:
                    self.last_timed = row["time"]
                self.work += 1
                self.unmapped += 1
                return
            if not row["time"]:
                raise ValueError("Recognized event without a timestamp")
            tick = Decimal(row["time"])
            if self.tick is not None and tick < self.tick:
                raise ValueError("Out-of-order time. Provide one ordered clock domain")
            if mark:
                self.mark(row)
                if self._pending_unknown:
                    self.unknown.update(self._pending_unknown)
                    self._pending_unknown.clear()
            self.work += 1 + len(events)
            self.last_timed = row["time"]
            if self.first is None:
                self.first = row["time"]
            self.rows += 1
            if self.tick != tick:
                self.commit()
                if self.ledger.stopped:
                    return False
                self.tick = tick
                self.time = row["time"]
            if len(self.events) + len(events) > _MAX_EVENTS_PER_SAMPLE:
                raise ValueError("More than 128 events at one timestamp")
            self.events.extend(events)
        except ValueError as exc:
            self.errors.append(f"Line {row['line']}: {exc}")
            return False


def _size(obj):
    return len(json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf8"))


def _witness(item):
    """Order one confirmed early beat by sample time. Equal times share an edge."""
    owner = item["owner"]
    previous = item.get("previous")
    pick = owner.get("pick", {})
    drop = pick.get("retire_with_survivor")
    rows = []

    def add(action, record, point):
        if point:
            row = dict(
                action=action,
                time=point["time"],
                line=point["line"],
                id=record["id"],
                stream=record["stream"],
            )
            if "data" in point:
                row["data"] = point["data"]
            if "busy" in point:
                row["busy"] = point["busy"]
            if action.endswith("accept") and "addr" in record:
                row["addr"] = record["addr"]
            rows.append(row)

    if previous:
        for field in ("accept", "return", "retire"):
            add("previous_" + field, previous, previous.get(field))
    if drop:
        add("retire_with_survivor", drop, drop)
    add("pick", owner, pick)
    add("accept", owner, owner["accept"])
    add("replay", owner, item)
    add("return", owner, item.get("return"))
    add("retire", owner, owner.get("retire"))
    rows.sort(key=lambda row: (Decimal(row["time"]), row["line"]))
    return dict(
        slot=item["slot"],
        beat=item["beat"],
        timeline=rows,
        matches_previous=item.get("matches_previous"),
        matches_return=item.get("matches_return"),
        basis="One confirmed early replay. Equal times are simultaneous. The previous "
        "same-slot beat is a candidate source. Check actual RAM enables, address and lanes. "
        "Trace the consumer and first error independently.",
        next_call=dict(
            name="trace_events",
            arguments=dict(start=item["time"], from_line=item["line"], limit=16),
        ),
    )


def mark_candidates(rows, confidence):
    """Annotate output copies only. A late response may affect an earlier replay."""
    tail = confidence.get("unterminated")
    if not tail:
        return
    for row in rows:
        if any(
            point and on_final_edge(tail, point.get("line"), point.get("time"))
            for point in (row, row.get("return"), row.get("replay"))
        ):
            row["provisional"] = True


def flag_witness(witness, confidence):
    if not confidence or not confidence.get("unterminated"):
        return
    mark_candidates(witness["timeline"], confidence)
    if any(p.get("provisional") for p in witness["timeline"]):
        witness["provisional"] = True
        witness["basis"] = (
            "Provisional replay. Verify the recorded time and final row before using this witness."
        )


def _fit(out, category, offset):
    # Keep the start of each page. Prefer a complete replay witness over
    # repetitive examples of lower-level symptoms. Never trim the counts.
    groups = out["examples"]
    for key in list(groups):
        if not groups[key]:
            del groups[key]
    priority = (
        "replay_early",
        "pick_clear",
        "retire_with_survivor",
        "overlap",
        "pick_busy",
        "replay_mismatch",
    )
    keys = sorted(groups, key=lambda key: priority.index(key) if key in priority else len(priority))
    pages = {key: groups[key] for key in keys}
    out["examples"] = {}
    used = _size(out)
    if not category and pages.get("replay_early"):
        witness = _witness(pages["replay_early"][0])
        flag_witness(witness, out["scan"].get("confidence"))
        cost = _size(witness) + 16
        if used + cost + _size(pages["replay_early"][0]) < 13200:
            out["witness"] = witness
            used += cost
    for i in range(max(map(len, pages.values()), default=0)):
        for key in keys:
            if len(pages[key]) <= i or len(out["examples"].get(key, ())) != i:
                continue
            item = pages[key][i]
            cost = _size(item) + len(key) + 10
            if used + cost > 13300:
                continue
            out["examples"].setdefault(key, []).append(item)
            used += cost
    remaining = {}
    for key in keys:
        step = len(out["examples"].get(key, ()))
        if out["counts"][key] > offset + step:
            remaining[key] = offset + step
    if remaining:
        out["more"] = remaining
        out["truncated"] = True
        if category and remaining[category] > offset:
            out["next_offset"] = remaining[category]
    return out


def trace(
    capture, slot=None, category=None, offset=0, limit=1, mapping=None, cursor=None, segments=1
):
    from ownership import CATEGORIES
    from transaction_scan import resume, stale

    fmt = capture.summary()["format"]
    if fmt not in ("log", "jsonl"):
        raise ValueError("Provide a sampled log. VCD changes are not transaction records.")
    if category is not None and category not in CATEGORIES:
        raise ValueError("Use one of: " + ", ".join(CATEGORIES))
    if offset and category is None:
        raise ValueError("Specify category when using offset")
    if type(segments) is not int or not 1 <= segments <= 8:
        raise ValueError("Use segments=1..8")
    if cursor is not None and (
        slot is not None or category is not None or mapping is not None or limit != 1
    ):
        raise ValueError("Use cursor with segments only. The initial filters are retained.")
    if type(limit) is not int or not 1 <= limit <= 6 or type(offset) is not int or offset < 0:
        raise ValueError("Use limit=1..6 and a nonnegative offset")
    rules = getattr(capture, "event_rules", {})
    source = "configured" if rules else "canonical"
    if mapping is not None:
        rules = parse_map(mapping)
        source = "inline"
    result = resume(capture, cursor, segments, slot, rules, source, (category, offset, limit))
    if result is None:
        return stale(capture)
    scan, (category, offset, limit), hit = result
    stream = scan.stream
    ledger = stream.ledger
    notes = (
        stream.errors + confidence_notes(scan.confidence, include_weak=scan.failed) + scan.warnings
    )
    out = ledger.finish(category=category, offset=offset, limit=limit)
    if "unterminated" in scan.confidence:
        for page in out["examples"].values():
            mark_candidates(page, scan.confidence)
    # Budget the longer spelling of the flag on both cold and warm pages.
    out["scan"] = scan.progress(capture, False)
    if scan.resumable:
        notes.append(
            "Prefix only. Continue with next_call in this session. The last edge may still be buffered."
        )
        out["next_call"] = dict(
            name="transaction_trace",
            arguments=dict(cursor=scan.cursor_for((category, offset, limit)), segments=segments),
        )
    elif scan.failed and stream.events:
        notes.append("Omitted the last buffered timestamp because it may be incomplete.")
    out["partial"] = bool(
        out["partial"]
        or not scan.complete
        or stream.unknown
        or stream.errors
        or "unterminated" in scan.confidence
    )
    if any(key.startswith("reset_suppressed_") for key in out["issues"]):
        notes.append(
            "RESET took priority over other events at the same time. "
            "Channels include suppressed input. See reset_suppressed_* for skipped counts."
        )
    if out.get("stopped"):
        notes.append("Ownership state budget reached.")
    if any(key.startswith("ambiguous_") for key in out["issues"]):
        notes.append(
            "An ambiguous edge suspends accounting until RESET. Channels include skipped input."
        )
    if out["counts"].get("replay_unconfirmed"):
        notes.append(
            "Some replay beats have no reliable matching response. They do not establish early replay."
        )
    if any(key.endswith("_slot_mismatch") for key in out["issues"]):
        notes.append(
            "A slot mismatch suspends early replay and data mismatch verdicts until RESET."
        )
    if stream.unknown:
        notes.append("Optional unknown values omitted. Check evidence before comparing payloads.")
    if not stream.groups and not out["partial"]:
        status = "no_events"
        notes.append("No matching events. Check trace_events and supply a column mapping.")
    elif out["partial"]:
        status = "partial"
    else:
        status = "observed"
    out.update(
        status=status,
        slot=ledger.slot,
        time_unit=scan.unit or "",
        mapping=scan.source,
        through=stream.committed,
        samples=stream.groups,
        channels=dict(stream.channels),
        ignored_rows=stream.unmapped,
        unknown=dict(stream.unknown),
        warnings=notes,
        scope="Channels and samples describe input. Counts start empty. Same-clock, per-ID FIFO returns and per-stream "
        "ordered retirement. Distinguish selection risk from accepted overlap. Missing channels "
        "cannot prove safety. Use category and offset to page examples, trace_events for raw rows.",
    )
    out = _fit(out, category, offset)
    out["scan"]["cache_hit"] = hit
    return out
