"""Differential probes for same-edge membership checks under concurrent work.

These are hypotheses. Passing the member control while rejecting the otherwise
identical nonmember is useful only if the design permits that other completion.
"""
import re

from assertion_declarations import ModuleFacts
import assertion_inputs
import assertion_semantics as sem


_ACTIVE = {"active", "busy", "pending", "running", "inflight", "occupied"}
_EVENT = {"fire", "done", "complete", "completed", "completion", "retire",
          "response", "accepted", "received", "finish", "finished"}
_MEMBERS = {"member", "members", "owners", "participants", "membership"}


def _canonical(name):
    return re.sub("([a-z])([A-Z])", r"\1_\2", name).lower().replace("in_flight", "inflight")


def _positive(term):
    """Normalize only positive atoms and exact bit comparisons."""
    if term[0] in ("==", "===", "!=", "!=="):
        for target, value in (term[1:], term[:0:-1]):
            if value[0] == "literal":
                if sem._literal(value[1], None).bits == int(term[0].startswith("=")):
                    return target
                break
    return term


def _membership(term):
    term = _positive(term)
    if term[0] != "bit" or term[1][0] != "name" or term[2][0] != "name":
        return None
    mask, index = term[1][1], term[2][1]
    words = set(re.findall("[a-z]+", _canonical(mask)))
    if words & (_ACTIVE | _EVENT | {"ready", "valid", "id", "index"}):
        return None
    if words & _MEMBERS or (
        words & {"mask", "bits"} and words & {"owner", "group", "batch", "team"}
    ):
        return mask, index


def _roles(guards, scope, index):
    """Require distinct activity and completion cues before proposing a test."""
    active, events, valid, ready = set(), set(), set(), set()
    busy_maps = set()
    for term in guards:
        atom = _positive(term)
        if atom[0] == "bit":
            if atom[2] != ("name", index) or atom[1][0] != "name":
                return None
            name = atom[1][1]
            if set(_canonical(name).split("_")) & _ACTIVE:
                busy_maps.add(name)
                active.add(name)
            continue
        if atom[0] != "name":
            continue
        name = atom[1]
        key = _canonical(name)
        words = set(re.findall("[a-z]+", key))
        if words & (_MEMBERS | {"owned"}):
            return None
        handshake = re.fullmatch(r"(.*?)(valid|ready)(?:_[io])?", key)
        if handshake:
            signals = valid if handshake[2] == "valid" else ready
            signals.add(handshake[1])
            continue
        if words & _ACTIVE:
            active.add(name)
        if words & _EVENT:
            events.add(name)
    if scope.get("active"):
        active = {scope["active"]}
    if active and (events - active or valid & ready):
        return busy_maps


def _seed(t, guards, disable):
    """Boolean gates and known constants use the regular example generator."""
    assumed = []
    for guard in guards:
        if guard[0] in ("==", "===") and all(x[0] == "name" for x in guard[1:]):
            left, right = (x[1] for x in guard[1:])
            if all(t.shapes.get(k, (None, None, None))[2] is None for k in (left, right)):
                # No module context, e.g. review of an answer by itself. An
                # unresolved symbolic comparison is an explicit assumption.
                if left.isupper() == right.isupper() or assumed:
                    raise ValueError
                t.write(1, left, 0)
                t.write(1, right, 0)
                assumed.append(left + "==" + right)
                continue
        t.gate(guard, 1)
    if disable:
        t.gate(disable, 1, 0)
    return assumed


def _pre(t, guards, disable, healthy, scope):
    assumed = []
    if healthy is not None:
        # Never override gate, event, index or reset values on a supplied row.
        # A disabled or vacuous row cannot witness a false alarm.
        pre = dict(healthy["pre"] if isinstance(healthy.get("pre"), dict) else healthy)
    else:
        assumed = _seed(t, guards, disable)
        pre = t.sample().get("pre", {})
    for key, value in (("active", scope.get("active_value", 1)), ("enable", 1),
                       ("reset", 1 - scope.get("reset_active", 0))):
        if key not in scope:
            continue
        name = scope[key]
        if name in (t.arrays or {}) or t.shapes.get(name, (1, False, None)) != (1, False, None):
            raise ValueError
        if name not in pre and healthy is None:
            pre[name] = "1'b" + str(value)
        if name not in pre or sem._observation(pre[name]).bits != value:
            raise ValueError
    return pre, assumed


def _pair(pre, t, mask, index):
    """Construct a paired control differing only in membership of the returner."""
    arrays = t.arrays or {}
    width, signed_mask, constant = t.shapes.get(mask, (None, False, None))
    if (index in arrays or mask == index or constant is not None
            or t.shapes.get(index, (None, None, None))[2] is not None):
        raise ValueError
    bounds = arrays.get(mask)
    if bounds:
        lo, hi, _ = bounds
        if mask in pre or width != 1:
            raise ValueError
    else:
        lo = 0
        prior = sem._observation(pre.get(mask, 0))
        hi = sem._checked(width or max(4, prior.lower_bound)) - 1
        if any(k.startswith(mask + "[") for k in pre):
            # A supplied element alone gives no evidence of other indices.
            if not width:
                raise ValueError
            bounds = (lo, hi, False)
    if lo >= hi:
        raise ValueError
    if index not in pre:
        size, signed, _ = t.shapes.get(index, (max(1, hi.bit_length()), False, None))
        sem._checked(size)
        chosen = lo + 1
        if chosen.bit_length() > size - int(signed):
            raise ValueError
        pre[index] = "{}'{}h{:x}".format(size, "s" if signed else "", chosen)
    word = sem._observation(pre[index])
    i = word.number(word.signed)
    if i is not None and not bounds and not width:
        hi = sem._checked(max(hi, i) + 1) - 1
    if i is None or not lo <= i <= hi:
        raise ValueError
    # Leave a different transaction active even if the caller supplied only
    # the current member. This change is also made to the passing control.
    other = lo if lo != i else lo + 1
    if bounds:
        key = "{}[{}]".format(mask, i)
        value = "1'sh" if mask in arrays and signed_mask else "1'h"
        pre["{}[{}]".format(mask, other)] = value + "1"
        pre[key] = value + "0"
        control = value + "1"
    else:
        n = hi + 1
        bits = prior.bits & ~(1 << i)
        if bits:
            other = (bits & -bits).bit_length() - 1
        else:
            bits = 1 << other
        key = mask
        prefix = "{}'{}h".format(n, "s" if signed_mask else "")
        pre[key] = prefix + format(bits, "x")
        control = prefix + format(bits | (1 << i), "x")
    return i, other, {key: control}


def _activate_other(t, pre, name, other):
    """Also retain activity at the other member in an indexed busy guard."""
    if name not in pre:
        array = (t.arrays or {}).get(name)
        lo, hi, _ = array or (0, t.shapes.get(name, (0,))[0] - 1, False)
        if not lo <= other <= hi or (array and t.shapes[name][0] != 1):
            raise ValueError
        pre["{}[{}]".format(name, other)] = "1'sh1" if array and t.shapes[name][1] else "1'h1"
        return
    word = sem._observation(pre[name])
    width, signed, const = t.shapes.get(name, (word.width, word.signed, None))
    if const is not None or other >= (width or 256):
        raise ValueError
    bits = word.bits | (1 << other)
    pre[name] = "{}'{}h{:x}".format(width or bits.bit_length(), "s" if signed else "", bits)


def probe(text, guards, checks, disable, trial, healthy, scope, declarations):
    """Require a nonvacuous failing sample AND an otherwise identical pass."""
    try:
        if len(checks) != 1:
            return None
        selection = _membership(checks[0])
        if not selection:
            return None
        mask, index = selection
        if isinstance(declarations, ModuleFacts) and mask not in declarations:
            return None
        busy_maps = _roles(guards, scope, index)
        if busy_maps is None:
            return None
        pre, assumed = _pre(trial, guards, disable, healthy, scope)
        i, other, delta = _pair(pre, trial, mask, index)
        for name in sorted(busy_maps):
            _activate_other(trial, pre, name, other)
        fail = {"pre": pre}
        if isinstance(declarations, ModuleFacts):
            # Recheck all dynamic selects, including the antecedent. Checking
            # only the member vector would miss ambiguous busy-map layouts.
            fail, info = assertion_inputs.complete(
                text, fail, scanned=(declarations, trial.arrays or {}))
            if info["status"] != "complete" or info.get("unresolved_layout"):
                return None
        passed = {"pre": dict(fail["pre"], **delta)}
        if sem.review(text, fail)["healthy"] != "violated":
            return None
        if sem.review(text, passed)["healthy"] != "satisfied":
            return None
        pair = dict(
            kind="concurrent_nonmember", result="violated", sample=fail,
            basis="caller_pre" if healthy is not None else "constructed",
            index=i, other_member=other,
            counterfactual={"replace_pre": delta, "result": "satisfied"},
            assumption="Assume an unrelated completion is legal while other members remain. "
                       "Verify reachability. For a nonmember test the protected state's "
                       "next-edge stability instead of requiring membership.",
        )
        if assumed:
            pair["assumed_equal"] = assumed
        if len(str(pair)) <= 1400:
            return pair
    except ValueError:
        return None
