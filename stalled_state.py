"""Bounded observations around one stalled offer. Never infer intervening edges."""

import re
from functools import lru_cache

import channel_review
import first_anomaly as onset
import reverse_transaction as rev


ACCEPT = re.compile(r"(?:([a-z][a-z0-9_]{0,63})_)?accept", re.ASCII)
_ROLES = {
    "choice": re.compile(r"(?:\w+_)?(?:grant|gnt|winner|selected|select|sel|pick|candidate|choice)"
                         r"(?:_id|_idx|_index|_port|_ch|_channel)?(?:_o)?"),
    "mask": re.compile(r"(?:\w+_)?(?:req|reqs|request|requests|eligible|candidates|pending)"
                       r"(?:_mask|_vec|_vector|_bits|_bitmap)?"),
    "state": re.compile(r"(?:\w+_)?(?:ptr|pointer|cursor|base|head|priority|rr)"
                        r"(?:_q|_idx)?(?:_?[0-9]{1,4})?"),
}


def _controls(p):
    """Distinguish a state-only sample from ambiguous explicit gates."""
    fields = dict(p.fields)
    names = {name.lower() for name in fields}
    alias = False
    for name, value in p.fields.items():
        match = ACCEPT.fullmatch(name.lower())
        if match:
            prefix = match[1] + "_" if match[1] else ""
            if prefix + "ready" in names or prefix + "valid" not in names:
                return
            fields[prefix + "ready"] = value
            names.add(prefix + "ready")
            alias = True
    channels = channel_review.groups(fields)
    if not channels:
        return ()
    if len(channels) != 1:
        return
    channel, bits = next(iter(channels.items()))
    return (channel, alias, channel + "valid" in names), bits


def _offer(controls):
    if not controls:
        return
    channel, bits = controls
    ready = bits.get("ready")
    if (bits.get("valid") == 1 and ready in (0, 1) and bits.get("fire", ready) == ready
            and not bits.keys() - {"valid", "ready", "fire"}):
        return channel, ready


def offer(p):
    """Require one consistent pre valid/ready or valid/accept pair and optional fire."""
    if p.phase == "pre":
        return _offer(_controls(p))


def compatible(channel, q):
    """Post gates can change value, but must not identify another channel."""
    controls = _controls(q)
    if controls == ():
        return True
    if not controls or controls[0] != channel:
        return False
    if q.phase == "post":
        return all(x in (0, 1) for x in controls[1].values())
    return bool(_offer(controls))


@lru_cache(maxsize=512)
def _role(name):
    if len(name) <= 64 and not name.lower().startswith(("exp_", "expected_", "golden_")):
        for key, pattern in _ROLES.items():
            if pattern.fullmatch(name.lower()):
                return key


def primary(names, p, q, channel):
    """Separate a pointer change from a changing selection or request vector."""
    if not names or not compatible(channel, q):
        return
    roles = {_role(name): name for name in names}
    choice = _unique(p, "choice")
    mask = _unique(p, "mask")
    if not _known(p, choice, mask) or not _known(q, choice, mask):
        return
    if len(names) == 1:
        if "mask" not in roles or not choice:
            return next(iter(names))
        return
    if None in roles or len(roles) != len(names):
        return
    if choice and _unique(q, "choice") == choice and _value(q, choice) is not None:
        return roles.get("state", choice)


def _unique(p, role):
    names = [k for k in p.fields if _role(k) == role]
    return names[0] if len(names) == 1 else None


def _value(p, name):
    return onset._number_of(p.fields.get(name))


def _known(p, *names):
    return all(_value(p, k) is not None for k in names if k in p.fields)


def related_post(p, post, field):
    """A missing post column is not an explicit unknown or a different owner."""
    return (not onset._task_marker(post) and compatible(offer(p)[0], post)
            and _known(post, field, _unique(p, "choice"), _unique(p, "mask")))


def _after_release(batch, j, channel, last_line):
    """An ambiguous sample ends comparisons, not necessarily the current stall."""
    for k in range(j, len(batch)):
        q = batch[k]
        if q.line > last_line:
            break
        if q.phase != "pre":
            continue
        controls = _controls(q)
        if controls and controls[0] == channel:
            bits = controls[1]
            if _offer(controls) == (channel, 1) or (
                    bits.get("valid") == 0 and bits.get("fire", 0) == 0):
                return k + 2
    return len(batch)


def turns(batch, i, field, last_line, cited):
    """Return observations and the next pair index, never rescan this stretch."""
    p = batch[i]
    choice, mask = _unique(p, "choice"), _unique(p, "mask")
    pointer = field if _role(field) == "state" else None
    if field == choice:
        pointer = _unique(p, "state")
    channel, ready = offer(p)
    if not (choice or pointer):
        return {}, _after_release(batch, i + 1, channel, last_line)
    tracked = {field, choice, pointer, mask} - {None}
    found = {}
    waits = [p.line]
    accepted = None
    # A repeated selection can precede the first observed state change.
    prior = i - 1
    if prior >= 0 and batch[prior].phase == "post":
        prior -= 1
    if choice and prior >= 0:
        prev = batch[prior]
        if (offer(prev) == (channel, 0) and _unique(prev, "choice") == choice
                and ("cycle" in prev.fields) == ("cycle" in p.fields)
                and _value(prev, choice) == _value(p, choice) is not None
                and all(_known(s, *tracked) and not onset._task_marker(s) and
                        (s.phase != "post" or compatible(channel, s)) for s in batch[prior:i])):
            found["same_choice"] = [prev.line, p.line]
    j = i
    for j in range(i + 1, len(batch)):
        q = batch[j]
        if q.line > last_line or onset._task_marker(q) or not _known(q, *tracked):
            break
        if q.phase == "post":
            if not compatible(channel, q) or (j + 1 < len(batch) and batch[j + 1].phase == "post"):
                break
        else:
            gates = offer(q)
            if (not gates or gates[0] != channel or (ready and not gates[1])
                    or _unique(q, "choice") != choice
                    or ("cycle" in p.fields) != ("cycle" in q.fields)):
                break
        if not ready and pointer and batch[j - 1] is p:
            left, right = _value(p, pointer), _value(q, pointer)
            if left is not None and right is not None and left != right:
                pair = [p.line, q.line]
                if left > right:
                    found.setdefault("decrease", pair)
                if p is not batch[i] and ("later_change" not in found or
                                          right == 0 and found.get("decrease") != pair):
                    found["later_change"] = pair
        if q.phase == "post":
            continue
        if choice and not ready:
            a, b = _value(p, choice), _value(q, choice)
            if a is None or b is None:
                break
            found.setdefault("same_choice" if a == b else "changed_choice", [p.line, q.line])
        if not ready:
            if gates[1]:
                accepted = q.line
            else:
                waits.append(q.line)
        single = False
        if choice and mask and _unique(q, "mask") == mask:
            x, y = _value(p, mask), _value(q, mask)
            if x and y and not x & (x - 1):
                single = not y & (y - 1)
                if not single:
                    found.setdefault("single_to_many", [p.line, q.line])
        # Beyond release only follow consecutive sampled single-bit masks.
        if ready and not single:
            break
        p, ready = q, gates[1]
    resume = j + 1 if ready else _after_release(batch, j, channel, last_line)
    if not found:
        return {}, resume
    missing = sorted({n for pair in found.values() for n in pair if n not in cited})
    if "same_choice" in found or "changed_choice" in found:
        found["choice"] = choice
    if "single_to_many" in found:
        found["mask"] = mask
    if pointer != field and ("later_change" in found or "decrease" in found):
        found["pointer"] = pointer
    # Only explicit pre-edge offers. There may have been unobserved cycles,
    # and the accepted candidate need not be the original stalled choice.
    if len(waits) > 1:
        found["wait_samples"] = waits[:4] + waits[4:][-4:]
        if len(waits) > 8:
            found["omitted_waits"] = len(waits) - 8
    if accepted is not None:
        found["next_accept"] = accepted
    return dict(found, missing=missing), resume


def hint(turns):
    parts = {}
    for key, action in (("same_choice", "候选同值"), ("changed_choice", "候选变化"),
                        ("later_change", "另见指针变化"),
                        ("decrease", "值下降，核对回绕条件"),
                        ("single_to_many", "单置位到多置位，核实是否掩盖偏差")):
        pair = turns.get(key)
        if (isinstance(pair, list) and len(pair) == 2 and all(rev._line(n) for n in pair)
                and pair[0] < pair[1]):
            parts.setdefault(tuple(pair), []).append(action)
    if not parts:
        return ""
    note = "。复查 " + "，".join(f"L{a}/L{b} " + "、".join(parts[a, b]) for a, b in sorted(parts))
    accepted = turns.get("next_accept")
    if rev._line(accepted):
        note += f"，核实 L{accepted} 采到接纳时的选择"
    return note
