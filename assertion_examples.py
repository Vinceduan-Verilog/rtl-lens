"""Bounded two-state probes. No reachability inference or automatic legal verdict."""

from collections import ChainMap
from typing import NamedTuple, Optional

import assertion_concurrency
import assertion_declarations
import assertion_semantics as sem
import assertion_syntax


def _terms(node):
    if node[0] == "&&":
        yield from _terms(node[1])
        yield from _terms(node[2])
    else:
        yield node


def _literal(node):
    if node[0] != "literal":
        raise ValueError
    return sem._literal(node[1], None)


def _key(node):
    if node[0] == "name":
        return node[1]
    if node[0] == "bit" and node[1][0] == "name":
        return "{}[{}]".format(node[1][1], _literal(node[2]).bits)
    raise ValueError


def _operand(node, at, shapes):
    """Find the source field under a cast, zero pad or replicated sign bit."""
    signed = False
    before_sign = 0
    pad = 0
    while True:
        if node[0] == "$past":
            at -= 1
            node = node[1]
        elif node[0] == "cast":
            if signed and not before_sign:
                before_sign = node[1]
            node = node[2]
        elif node[0] == "$unsigned":
            node = node[1]
        elif node[0] == "$signed":
            signed = True
            before_sign = 0
            node = node[1]
        elif node[0] == "concat" and len(node) == 3:
            prefix, node = node[1:]
            if prefix[0] == "literal" and not _literal(prefix).bits:
                # An outer signed cast of an explicitly zero-padded count does
                # not, on its own, identify the inner count as signed.
                signed = False
                pad += _literal(prefix).width
            elif prefix[0] == "concat" and len(prefix) == 2 and prefix[1][0] == "repeat":
                sign = prefix[1][2]
                if sign[0] == "concat" and len(sign) == 2:
                    sign = sign[1]
                if node[0] == "slice":
                    base, high = node[1:3]
                else:
                    base = node
                    high = _field(node, shapes)[1]
                    if not high:
                        raise ValueError
                    high -= 1
                if sign[0] != "bit" or sign[1] != base or _literal(sign[2]).bits != high:
                    raise ValueError
                signed = True
                pad += prefix[1][1]
            else:
                raise ValueError
        else:
            return node, at, signed, pad, before_sign


class _Trial:
    """Pack small, explicit vectors. Replay filters conflicting constraints."""

    def __init__(self, shapes, arrays, declared=None):
        self.shapes = ChainMap({}, shapes)
        self.arrays = arrays
        self.declared = declared
        self.frames = [{}, {}, {}]

    def write(self, at, key, value, width=1, low=0, field=None):
        if not 0 <= at <= 2:
            raise ValueError
        root = key.split("[")[0]
        if self.arrays is not None:
            if root in getattr(self.arrays, "inner", {}):
                raise ValueError
            bounds = self.arrays.get(root)
            if bounds and (
                root == key or not bounds[0] <= int(key[len(root) + 1:-1]) <= bounds[1]
            ):
                raise ValueError
            if not bounds and root != key and root in self.shapes:
                raise ValueError
        shape = self.shapes.get(root, (width, False, None))
        if root != key and root in self.shapes:
            self.shapes[key] = shape
        width, _, const = self.shapes.setdefault(key, shape)
        sem._checked(width)
        field = width if field is None else sem._checked(field)
        if not 0 <= low <= width - field:
            raise ValueError
        mask = ((1 << field) - 1) << low
        old = self.frames[at].get(key, const or 0)
        new = (old & ~mask) | ((value << low) & mask)
        if const is not None and new != const:
            raise ValueError
        self.frames[at][key] = new

    def gate(self, node, at, value=1):
        op = node[0]
        if op == "literal":
            return
        if op == "not":
            self.gate(node[1], at, int(not value))
        elif op in ("&&", "||"):
            self.gate(node[1], at, value)
            self.gate(node[2], at, value)
        elif op in ("==", "===", "!=", "!=="):
            ref, c = node[1:]

            def constant(n):
                if n[0] == "name":
                    return self.shapes.get(n[1], (None, None, None))[2]
                return _literal(n).bits if n[0] == "literal" else None

            if constant(ref) is not None:
                ref, c = c, ref
            x = constant(c)
            if x is None:
                raise ValueError
            if c[0] == "name":
                self.write(at, c[1], x)
            self.gate(ref, at, x if bool(value) == op.startswith("=") else x ^ 1)
        elif op == "bit":
            index = node[2]
            if index[0] == "name":
                self.write(at, _key(index), 1, 2)
                i = 1
            else:
                i = _literal(index).bits
            self.write(at, _key(node[1]), value, max(4, i + 1), i, 1)
        elif op == "slice":
            self.write(at, _key(node[1]), value, node[2] + 1, node[3], node[2] - node[3] + 1)
        else:
            self.write(at, _key(node), value, max(1, value.bit_length()))

    def sample(self):
        def vector(key, value):
            w, signed, _ = self.shapes[key]
            return "{}'{}h{:x}".format(w, "s" if signed else "", value)

        return {phase: {k: vector(k, v) for k, v in frame.items()}
                for phase, frame in zip(("past", "pre", "next"), self.frames) if frame}


def _field(node, shapes):
    if node[0] == "slice":
        return _key(node[1]), sem._checked(node[2] - node[3] + 1), node[3]
    key = _key(node)
    return key, shapes.get(key.split("[")[0], shapes.get(key, (None,)))[0], 0


class _Input(NamedTuple):
    phase: int
    key: Optional[str]
    width: Optional[int]
    low: int
    signed: bool
    pad: int
    fixed: Optional[int]
    widened: bool = False


def _source(node, phase, shapes):
    """Track the sign of the source field separately from the SVA cast order."""
    node, phase, signed, pad, before_sign = _operand(node, phase, shapes)
    if node[0] == "neg":
        # A unary minus may itself be sized by the enclosing comparison.
        # Keep the mathematical offset here and let replay apply that sizing.
        word = _literal(node[1])
        return _Input(phase, None, word.width, 0, True, pad, -word.number(word.signed))
    if node[0] == "literal":
        word = _literal(node)
        signed = word.signed or (signed and before_sign <= word.width)
        value = word._replace(signed=signed).number(signed)
        return _Input(phase, None, word.width, 0, signed, pad, value)
    key, width, low = _field(node, shapes)
    _, sign, fixed = shapes.get(key.split("[")[0], shapes.get(key, (None, False, None)))
    native = node[0] != "slice" and sign
    widened = signed and not native and before_sign > (width or 0)
    signed = native or (signed and not (fixed is not None and widened))
    if fixed is not None:
        sem._checked(low + width)
        fixed = sem._Word(width, signed, (fixed >> low) % (1 << width)).number(signed)
    return _Input(phase, key, width, low, signed, pad, fixed, widened)


def _numbers(inputs, op, variant):
    """Try -1, a second negative boundary, or a positive carry. Keep constants fixed."""
    numbers = [x.fixed for x in inputs]
    maxima = [(1 << (x.width - int(x.signed))) - 1 for x in inputs]
    if variant == "carry":
        if op != "+" or any(v is not None and v < 0 for v in numbers):
            raise ValueError
        for i in (0, 1):
            if numbers[i] is None:
                numbers[i] = maxima[i] if i == 0 or inputs[0].fixed is not None else 1
                if not 0 < numbers[i] <= maxima[i]:
                    raise ValueError
        return numbers
    # A narrow source is most likely to change when context supplies the width.
    signs = sorted((i for i in (1, 0) if inputs[i].signed and numbers[i] is None),
                   key=lambda i: inputs[i].width)
    if any(n is not None and n < 0 for n in numbers):
        if variant != "negative":
            raise ValueError
    elif signs:
        if variant == "negative":
            numbers[signs[0]] = -1
        else:
            if variant == "other" and len(signs) < 2:
                raise ValueError
            i = signs[1 if variant == "other" else 0]
            magnitude = 1 << (inputs[i].width - 1)
            if magnitude <= 1 and variant != "other":
                raise ValueError
            numbers[i] = -magnitude
    else:
        raise ValueError
    for i, n in enumerate(numbers):
        if n is None:
            # Avoid manufacturing an unsigned address underflow if a larger
            # legal base can exercise the same sign boundary.
            n = max(2, 1 - numbers[1 - i]) if op == "+" else 2
            numbers[i] = min(n, maxima[i])
    return numbers


def _arithmetic(t, dest, expr, variant, at, checks):
    """Form a modular reference independently, then replay the original SV expression."""
    out, width, low = _field(dest, t.shapes)
    if low:
        raise ValueError
    original = expr
    expr, when, _, extra, _ = _operand(expr, at, t.shapes)
    if expr[0] not in ("+", "-"):
        raise ValueError
    operands = [_source(node, when, t.shapes) for node in expr[1:]]
    if all(x.key is None or x.fixed is not None for x in operands):
        raise ValueError
    if any(x.key == out and x.phase == at for x in operands):
        raise ValueError
    if t.declared is not None and any(
        key and key.split("[")[0] not in t.declared for key in (out, *(x.key for x in operands))
    ):
        raise ValueError  # An unresolved RTL parameter must not acquire a guessed width.
    a, b = operands
    base = a.width or b.width or ((width - max(a.pad, b.pad)) if width else 8)
    operands = [x._replace(width=sem._checked(x.width or base)) for x in operands]
    # Next to an explicitly signed offset, $signed(W'(count)) may legitimately
    # convert a zero-extended unsigned count. Do not invent a second offset.
    if any(x.signed and x.fixed is None and not x.widened for x in operands):
        operands = [x._replace(signed=False) if x.widened else x for x in operands]
    a, b = operands
    if (a.key == b.key and a.phase == b.phase
            and max(a.low, b.low) < min(a.low + a.width, b.low + b.width)):
        raise ValueError
    natural = max(x.width + x.pad for x in operands)
    # A split upper-zero/lower-sum check still has a single wide result.
    high = max((x[2] + 1 for check in checks if check[0] in ("==", "===")
                for x in check[1:] if x[0] == "slice" and x[1] == ("name", out)), default=0)
    out_width = sem._checked(max(high, width or natural + extra))
    numbers = _numbers(operands, expr[0], variant)
    for x, value in zip(operands, numbers):
        if x.key is not None:
            storage = max(y.low + y.width for y in operands if y.key == x.key)
            t.write(x.phase, x.key, value, storage, x.low, x.width)
    if not width:
        # A declared cast may widen the RHS beyond the guessed field widths.
        # Never manufacture a failed carry by guessing a narrower destination.
        rhs = sem._Replay(sem._frames(t.sample())).word(original, at)
        out_width = sem._checked(max(out_width, rhs.lower_bound))
    x, y = numbers
    result = x + y if expr[0] == "+" else x - y
    t.write(at, out, result, out_width)
    return "Assume {} holds {} {} ({}) modulo its width.".format(out, x, expr[0], y)


def _attributed(sample, at, checks, args):
    """Do not attribute a different failed conjunct to an arithmetic probe."""
    dest, expr, _ = args
    replay = sem._Replay(sem._frames(sample))
    if replay.word(("==", dest, expr), at).bits == 0:
        return True
    if dest[0] != "slice":
        return False
    # A separate expected-zero high slice can be the actual point of carry loss.
    for term in checks:
        if term[0] not in ("==", "==="):
            continue
        for upper, zero in (term[1:], term[:0:-1]):
            if (upper[0] == "slice" and upper[1] == dest[1] and upper[3] == dest[2] + 1
                    and zero[0] == "literal" and not _literal(zero).bits
                    and replay.word(term, at).bits == 0):
                return True
    return False


def _plans(trigger, checks, at, shapes):
    guards = list(_terms(trigger))
    for check in checks:
        if check[0] in ("==", "==="):
            for dest, expr in (check[1:], check[:0:-1]):
                if expr[0] == "$past" and expr[1] == dest:
                    yield "hold", (dest,)
                if dest[0] not in ("name", "slice"):
                    continue
                try:
                    inner, when, _, _, _ = _operand(expr, at, shapes)
                    if inner[0] not in ("+", "-"):
                        continue
                    inputs = [_source(x, when, shapes) for x in inner[1:]]
                except ValueError:
                    continue
                # Reserve attempts for independent boundaries, without spending
                # the bounded budget on negative probes of unsigned-only sums.
                variables = sum(x.signed and x.fixed is None for x in inputs)
                if variables or any(x.fixed is not None and x.fixed < 0 for x in inputs):
                    yield "negative_offset", (dest, expr, "negative")
                if variables:
                    yield "negative_offset", (dest, expr, "boundary")
                if variables > 1:
                    yield "negative_offset", (dest, expr, "other")
                if inner[0] == "+":
                    yield "carry", (dest, expr, "carry")
        elif check[0] == "$stable":
            yield "hold", (check[1],)
        elif check[0] == "bit" and at == 1 and any(
            g[0] == "bit" and g[1] != check[1] and g[2] == check[2] for g in guards
        ):
            yield "independent_masks", (check,)
    if at == 1 and len(guards) >= 2 and len(set(checks)) == len(checks) == 2 and all(
        c[0] == "name" and c not in guards for c in checks
    ):
        yield "independent_transfers", tuple(checks)


def _apply(t, kind, args, at, checks):
    if kind == "hold":
        for when in (at - 1, at):
            t.write(when, _key(args[0]), 3, 8)
        return "Assume the sampled state holds across the two edges."
    if kind == "independent_masks":
        t.gate(args[0], at, 0)
        mask = _key(args[0][1])
        index = args[0][2]
        i = 1 if index[0] == "name" else _literal(index).bits
        if t.shapes[mask][0] > 1:
            t.write(at, mask, 1, low=int(i == 0), field=1)
        return "Assume a transaction outside the second mask is legal."
    if kind == "independent_transfers":
        t.gate(args[0], at, 1)
        t.gate(args[1], at, 0)
        return "Assume independent channels, with one stalled while the other transfers."
    return _arithmetic(t, *args, at, checks)


def review(property_text, healthy=None, declarations=None, *, scope=None):
    """Probe boundary hypotheses. Only membership probes reuse sampled gates."""
    out = dict(status="unsupported", synthetic=True, tried=0, triggered=0, examples=[],
               scope="Hypothetical only. Confirm widths, reachability and assumptions "
                     "against the spec before treating a failure as a false alarm.")
    arrays = None
    if isinstance(declarations, tuple):
        declarations, arrays = declarations
    shapes = ChainMap({}, declarations or {})
    try:
        disable, trigger, op, check = assertion_syntax.parse(property_text)
        if healthy is not None:
            for frame in sem._frames(healthy):
                for key, word in frame.items():
                    if word.width:
                        shapes.setdefault(key, (word.width, word.signed, None))
            out["supplied_result"] = sem.review(property_text, healthy)["healthy"]
    except ValueError:
        return out
    at = 1 if op == "|->" else 2
    checks = list(_terms(check))
    if at == 1 and (healthy is None or out["supplied_result"] in ("violated", "satisfied")):
        pair = assertion_concurrency.probe(
            property_text, list(_terms(trigger)), checks, disable, _Trial(shapes, arrays),
            healthy, scope or {}, declarations,
        )
        if pair:
            out.update(status="candidate", scenario=pair["kind"], tried=2, triggered=2,
                       examples=[pair])
            return out
    facts = declarations if isinstance(declarations, assertion_declarations.ModuleFacts) else None
    for kind, args in _plans(trigger, checks, at, shapes):
        if out["tried"] >= 12:
            break
        out["tried"] += 1
        t = _Trial(shapes, arrays, facts)
        try:
            t.gate(trigger, 1)
            if disable:
                t.gate(disable, 1, 0)
                t.gate(disable, at, 0)
            assumption = _apply(t, kind, args, at, checks)
            sample = t.sample()
            sem.validate(sample)
        except ValueError:
            continue
        result = sem.review(property_text, sample)["healthy"]
        if result == "unknown":
            continue
        if out["status"] == "unsupported":
            out["status"] = "no_witness"
        if result not in ("satisfied", "violated"):
            continue
        out["triggered"] += 1
        if result == "violated" and kind in ("negative_offset", "carry"):
            try:
                if not _attributed(sample, at, checks, args):
                    continue
            except ValueError:
                continue
        example = dict(kind=kind, result=result, sample=sample, assumption=assumption)
        if len(str(example)) > 1400:
            out["omitted_result"] = result
            if result == "violated":
                out["status"] = "unsupported"
                out["examples"] = []
                break
            continue
        if result == "violated" or not out["examples"]:
            out["examples"] = [example]
        if result == "violated":
            out["status"] = "candidate"
            break
    return out
