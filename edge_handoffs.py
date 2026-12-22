"""Separate internal transfer candidates from AXI channel samples.

These are independent pre-edge observations, never an inferred transaction.
"""
import re
from collections import Counter, deque
from decimal import Decimal

import causal_segments
import chain_coverage
import channel_review
import reverse_transaction as rev

_BUS = {"aw", "w", "b", "ar", "r"}
_INTERNAL = {"default", "out", "in", "issue", "wr", "write", "send", "cmd", "req"}
_CONTROL = ("fence", "end_frame", "end_column", "last", "commit", "advance")
_SKIP = {"APB", "CSR", "ACCESS", "READBACK", "REG_READ", "WRITE", "READ"}


def _transfers(probe):
    if probe.phase != "pre" or not probe.scope or not probe.clock or probe.label.upper() in _SKIP:
        return (), ()
    accepted = set(causal_segments._accepted(probe))
    if not accepted:
        return (), ()
    groups = channel_review.groups(probe.fields)
    bus = sorted(_BUS & accepted)
    # A lone fire on a transport probe is not an upstream interface.
    if bus or groups.keys() & _BUS:
        return (), bus
    inner = sorted(_INTERNAL & accepted)
    if not inner or len(inner) != len(accepted) or len(inner) > 2:
        return (), ()
    # An explicit local write_fire may coexist with a full valid/ready pair.
    # Show both successful gates without fabricating an alias.
    if len(inner) > 1 and ("default" not in inner or not {"valid", "ready"} <= groups["default"].keys()):
        return (), ()
    if "default" in inner and not any(
            key in probe.fields for key in ("addr", "bytes", "payload", "data") + _CONTROL):
        return (), ()
    if any(k in probe.fields and probe.get(k) != 1 for k in ("active", "advance")):
        return (), ()
    return inner, ()


def _point(p, channels):
    result = dict(line=p.line, time=str(p.tick), clock=p.clock, scope=p.scope,
                  channels=channels)
    for name in ("addr", "awaddr", "araddr", "wstrb"):
        number = p.get(name)
        if number is not None:
            result[name] = hex(number)
    flags = [key for key in _CONTROL if p.get(key) == 1]
    if flags:
        result["controls"] = flags
    return result


def _compatible(a, b):
    if a.scope == b.scope or not rev._same_clock(a, b):
        return False
    for key in ("txn", "tag", "token"):
        if key in a.fields and key in b.fields and a.fields[key] != b.fields[key]:
            return False
    return True


_LOCAL = re.compile(r"(?:内部|本地|上游|局部|internal|local).{0,16}(?:接纳|消费|握手|accept|fire)", re.I)
_NEGATED = re.compile(r"不应|并非|不是|尚未|没有|未发生|不等于|不能|区分|而非|否认|\bnot\b", re.I)


def review(rows, samples, cited, witness=None, contexts=None):
    """Bound comparisons to a single continuous epoch per nearby observation."""
    requested = set(cited)
    times = {Decimal(x["claimed"]) for x in (witness or {}).get("items", [])
             if x.get("status") in ("unknown", "contradicted")
             and re.fullmatch(r"[0-9]{1,50}(?:\.[0-9]{1,33})?", x.get("claimed", ""))}
    if not (requested or times) or not samples:
        return {}
    valid = {s["line"] for s in samples}
    groups = rev._window(rows)
    counts = Counter((p.tick, p.clock, p.scope) for p, _ in groups.values() if p.phase == "pre")
    selected, attention, inner_lines = {}, set(), set()
    previous = None
    # Neighbourhood hints only. Never pair an address with a data beat.
    recent = deque(maxlen=16)
    for anchor, group in groups.values():
        if previous is group:
            continue
        previous = group
        recent.clear()
        barriers = {p.tick for p in group if p.phase == "@barrier" or p.line not in valid}
        for p in group:
            if p.tick in barriers or counts[p.tick, p.clock, p.scope] > 1:
                recent.clear()
                continue
            inner, bus = _transfers(p)
            if inner:
                recent.append((p, inner))
            if not bus:
                continue
            local_claim = any(
                _LOCAL.search(text) and not _NEGATED.search(text)
                and len(chain_coverage.references(text)) <= 1
                for text in (contexts or {}).get(p.line, ())
            )
            claim = p.tick in times or local_claim
            for q, gates in reversed(recent):
                if p.line - q.line > 16:
                    break
                if not (claim or p.line in requested or q.line in requested):
                    continue
                if not _compatible(p, q):
                    continue
                selected[p.line] = (p, bus)
                selected[q.line] = (q, gates)
                inner_lines.add(q.line)
                if claim and q.tick < p.tick:
                    attention.update((q.line, p.line))
                break
    if not selected:
        return {}

    def priority(line):
        p = selected[line][0]
        return (line not in attention, not any(p.get(k) == 1 for k in _CONTROL[:3]),
                line not in requested, -line)

    def detail(lines):
        chosen = sorted(sorted(lines, key=priority)[:4])
        return [_point(*selected[n]) for n in chosen]

    return dict(status="inspect", partial=True, internal=detail(inner_lines),
                bus=detail(selected.keys() - inner_lines), check_lines=sorted(attention)[:8],
                omitted=max(len(inner_lines)-4, 0) + max(len(selected)-len(inner_lines)-4, 0),
                scope="Nearby independent pre-edge samples. Verify scope and RTL gating before using "
                      "a bus time for a local assertion. No ownership, order or AW/W pairing inferred.")
