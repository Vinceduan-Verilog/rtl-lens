"""Check a tagged, sampled status path across two clocks in one capture window."""

import re

from evidence import _instant
from reset_barrier import inhibited, text_barrier
from sample_check import _number

_ID = re.compile(r"[A-Za-z0-9_.:/-]{1,64}")
_HEX = {
    "code",
    "token",
    "detail",
    "done",
    "error",
    "busy_reg",
    "done_reg",
    "error_reg",
    "reg",
    "data",
}
_REGS = ("busy", "done", "error")


class _Gap(ValueError):
    """Stop at the first unsupported step; retain earlier observations."""

    def __init__(self, reason, sample=None):
        super().__init__(reason)
        self.sample = sample


class _Sample:
    def __init__(self, row, label, pairs):
        self.point = {"time": row.get("time"), "line": row.get("line")}
        self.label = label
        self.fields = {}
        for pair in pairs:
            key, sep, value = pair.partition("=")
            if not sep or not value or "=" in value or key in self.fields:
                self.stop("Malformed or duplicate field")
            self.fields[key] = value
        self.link = self.name("link") if label != "@BARRIER" else ""
        if label not in ("RESET", "@BARRIER"):
            self.txn = self.name("txn")
            self.domain = self.name("domain")
            self.sample = self.name("sample")
        try:
            self.tick = _instant(self.point["time"])
        except ValueError:
            self.stop("Invalid timestamp")
        if self.tick is None or type(row.get("line")) is not int or row["line"] <= 0:
            self.stop("Missing time or line")
        if row.get("clipped"):
            self.stop("Clipped event")

    def stop(self, message):
        raise _Gap(
            f"{message} (CDC_{self.label}, line {self.point['line']}, time {self.point['time']})",
            self,
        )

    def name(self, key):
        value = self.fields.get(key, "")
        if not _ID.fullmatch(value):
            self.stop("Missing or invalid " + key)
        return value

    def get(self, key):
        value = _number(self.fields.get(key))
        if value is None:
            self.stop("Missing or unknown " + key)
        self.point[key] = hex(value) if key in _HEX else value
        return value

    def check(self, **expected):
        for key, value in expected.items():
            if self.get(key) != value:
                self.stop("Unexpected " + key)


def _samples(rows):
    unit = None
    last = None
    for row in rows:
        text = row["text"]
        words = text.split()
        if not any(word.startswith("CDC_") for word in words):
            if not (row.get("barrier") or text_barrier(text)):
                continue
            event = _Sample(row, "@BARRIER", [])
        elif len(words) < 2 or not re.fullmatch("CDC_[A-Z_]{1,32}", words[1]):
            raise _Gap(f"Malformed CDC event at line {row.get('line')}")
        else:
            event = _Sample(row, words[1][4:], words[2:])
        scale, _, time = words[0].partition("=")
        if not re.fullmatch("[munpf]?s", scale) or time != row["time"]:
            event.stop("Time label mismatch")
        if unit is not None and scale != unit:
            event.stop("Mixed time units")
        if last is not None and event.tick < last:
            event.stop("Time went backwards")
        unit, last = scale, event.tick
        yield event


def _matches(event, link, txn):
    return (not link or event.link == link) and (not txn or event.txn == txn)


def _select(rows, link, txn, result):
    samples = list(_samples(rows))
    starts = [e for e in samples if e.label == "SOURCE" and _matches(e, link, txn)]
    if not starts:
        result["status"] = "no_match"
        raise _Gap("Missing CDC_SOURCE in supplied window")
    source = next((e for e in starts if e.sample == "pre"), starts[0])
    result.update(
        link=source.link,
        txn=source.txn,
        source_domain=source.domain,
        source_time=source.point["time"],
    )
    if "anchor" in source.fields:
        if not re.fullmatch("[0-9]{1,16}", source.fields["anchor"]) or source.get("anchor") == 0:
            source.stop("Invalid source anchor")
        result["anchor"] = source.point["anchor"]
    path, polls, resets = [], [], []
    for e in samples:
        if e.label == "@BARRIER":
            resets.append(e)
        elif e.label == "RESET":
            if e.link == source.link:
                resets.append(e)
        else:
            if e.link == source.link and inhibited(e.label, e.fields):
                resets.append(e)
            if _matches(e, source.link, source.txn):
                (polls if e.label == "POLL" else path).append(e)
    end = max(path[-1].tick, polls[-1].tick if polls else source.tick)
    for reset in resets:
        if source.tick <= reset.tick <= end:
            reset.stop("Reset intersects selected transaction")
    return iter(path), polls


def _trace(result, path):
    previous = None
    src = result["source_domain"]

    def take(name, label, phase, domain, same_edge=False):
        nonlocal previous
        e = next(path, None)
        expected = f"CDC_{label} {phase}"
        if e is None:
            raise _Gap("Missing " + expected)
        if (e.label, e.sample) != (label, phase):
            e.stop("Expected " + expected)
        if domain is None:
            if e.domain == src:
                e.stop("Expected a different destination domain")
            result["destination_domain"] = e.domain
        elif e.domain != domain:
            e.stop("Unexpected domain")
        if previous is not None and (previous.tick == e.tick) != same_edge:
            e.stop("Expected same edge" if same_edge else "Expected strictly later edge")
        result["events"][name] = e.point
        previous = e
        return e

    source = take("source_pre", "SOURCE", "pre", src)
    fault = source.get("fault")
    if fault not in (0, 1):
        source.stop("Invalid fault flag")
    source.get("code")
    post = take("source_post", "SOURCE", "post", src, True)
    post.check(fault=fault)
    code = post.get("code")
    if fault:
        take("capture_pre", "CAPTURE", "pre", src).check(fault=1)
        take("capture_post", "CAPTURE", "post", src, True).check(valid=1, code=code)

    write = take("write_pre", "WRITE", "pre", src)
    write.check(valid=1, ready=1, fault=fault, code=code)
    ch, token, detail = write.get("ch"), write.get("token"), write.get("detail")
    if "ch" in source.fields:
        source.check(ch=ch)
    result["ch"] = ch
    if "ch_bits" in write.fields:
        bits = write.get("ch_bits")
        if not 1 <= bits < 256 or ch >= 1 << bits or token != ((fault << bits) | ch):
            write.stop("Token layout disagrees with channel or fault")
    ptr = take("write_post", "WRITE", "post", src, True).get("ptr")
    first = take("sync1", "SYNC", "post", None)
    first.check(s1=ptr, empty=1, valid=0)
    if first.get("s2") == ptr:
        first.stop("No distinct second stage before pointer propagation")
    dst = first.domain
    take("sync2", "SYNC", "post", dst).check(s1=ptr, s2=ptr, empty=1, valid=0)
    take("visible", "SYNC", "post", dst).check(s1=ptr, s2=ptr, empty=0, valid=1)
    read = take("read_pre", "READ", "pre", dst)
    read.check(valid=1, ready=1, token=token, detail=detail, ch=ch, fault=fault, busy=1)
    update = take("update_post", "UPDATE", "post", dst, True)
    update.check(busy=0, valid=fault)
    if fault:
        update.check(code=code)
    extra = next(path, None)
    if extra is not None:
        extra.stop("Duplicate or unexpected stage")
    return read, update, fault


def _bitmap(result, read, update, fault, polls):
    width = update.get("width")
    bit = result["ch"] - update.get("base")
    if not 0 <= bit < width <= 256:
        update.stop("Channel outside bitmap word")
    mask = 1 << bit
    result.update(bit=bit, mask=hex(mask))
    regs = {update.get(name + "_reg"): name for name in _REGS}
    if len(regs) != len(_REGS):
        update.stop("Ambiguous register identity")

    def check_bit(event, field, expected):
        value = event.get(field)
        if value.bit_length() > width or bool(value & mask) != expected:
            event.stop("Unexpected channel bit or width in " + field)

    before = {"busy": True, "done": False, "error": False}
    after = {"busy": False, "done": not fault, "error": bool(fault)}
    for field in ("done", "error"):
        check_bit(read, field, before[field])
        check_bit(update, field, after[field])

    seen = set()
    last = None
    for poll in polls:
        if poll.sample != "pre" or poll.domain != update.domain:
            poll.stop("Expected destination pre-edge poll")
        if poll.tick == last:
            poll.stop("Ambiguous simultaneous polls")
        last = poll.tick
        poll.check(ready=1, err=0)
        name = regs.get(poll.get("reg"))
        if name is None:
            poll.stop("Unknown register")
        if poll.tick < update.tick:
            # An earlier poll cannot show the post-update value.
            if poll.get("data").bit_length() > width:
                poll.stop("Poll data exceeds register width")
            continue
        if poll.tick == update.tick:
            check_bit(poll, "data", before[name])
            result["events"]["pre_update_" + name] = poll.point
            continue
        check_bit(poll, "data", after[name])
        result["events"].setdefault("poll_" + name, poll.point)
        seen.add(name)
    missing = [name for name in _REGS if name not in seen]
    if missing:
        raise _Gap("Missing later CDC_POLL for " + ", ".join(missing))


def crossing(rows: list, link="", txn="") -> dict:
    """Select the first matching SOURCE pre. Never associate samples by data or proximity."""
    result = {
        "status": "partial",
        "events": {},
        "gaps": [],
        "scope": "Tagged observations only. No proof of RTL causality, unobserved edges or CDC safety.",
    }
    try:
        path, polls = _select(rows, link, txn, result)
        read, update, fault = _trace(result, path)
        _bitmap(result, read, update, fault, polls)
        result.update(status="complete", outcome="error" if fault else "done")
    except _Gap as gap:
        result["gaps"].append(str(gap))
        if gap.sample is not None and gap.sample.point not in result["events"].values():
            result["stopped_at"] = {"label": gap.sample.label, **gap.sample.point}
    return result
