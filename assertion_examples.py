"""Bounded two-state probes. No reachability inference or automatic legal verdict."""

from collections import ChainMap

import assertion_concurrency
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


def _operand(node, at, *, result=False):
    """Find the source field under a cast, zero pad or replicated sign bit."""
    signed = False
    pad = 0
    while True:
        if node[0] == "$past":
            at -= 1
            node = node[1]
        elif node[0] == "cast":
            node = node[2]
        elif result and node[0] == "$unsigned":
            node = node[1]
        elif node[0] == "$signed":
            signed = True
            node = node[1]
        elif node[0] == "concat" and len(node) == 3:
            prefix, node = node[1:]
            if prefix[0] == "literal" and not _literal(prefix).bits:
                pad += _literal(prefix).width
            elif prefix[0] == "concat" and len(prefix) == 2 and prefix[1][0] == "repeat":
                sign = prefix[1][2]
                if sign[0] == "concat" and len(sign) == 2:
                    sign = sign[1]
                if sign[0] != "bit" or node[0] != "slice" or (
                    sign[1] != node[1] or _literal(sign[2]).bits != node[2]
                ):
                    raise ValueError
                signed = True
                pad += prefix[1][1]
            else:
                raise ValueError
        else:
            return node, at, signed, pad


class _Trial:
    """Pack small, explicit vectors. Replay filters conflicting constraints."""

    def __init__(self, shapes, arrays):
        self.shapes = ChainMap({}, shapes)
        self.arrays = arrays
        self.frames = [{}, {}, {}]

    def write(self, at, key, value, width=1, low=0, field=None):
        if not 0 <= at <= 2:
            raise ValueError
        root = key.split("[")[0]
        if self.arrays is not None:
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


def _arithmetic(t, dest, expr, at, checks, negative):
    """Compute the proposed reference in unbounded integers, outside SV sizing."""
    out, width, low = _field(dest, t.shapes)
    if low:
        raise ValueError
    expr, when, _, extra = _operand(expr, at, result=True)
    if expr[0] not in ("+", "-"):
        raise ValueError
    operands = []
    for operand in expr[1:]:
        node, phase, signed, pad = _operand(operand, when)
        key, bits, shift = _field(node, t.shapes)
        if node[0] == "name" and t.shapes.get(key, (None, False))[1]:
            signed = True
        operands.append((phase, key, bits, shift, signed, pad))
    a, b = operands
    if a[1] == b[1] or any(x[1] == out and x[0] == at for x in operands):
        raise ValueError
    if negative != (a[4] or b[4]) or (negative and a[4] and b[4]):
        raise ValueError
    if not negative and expr[0] != "+":
        raise ValueError
    base = a[2] or b[2] or ((width - max(a[5], b[5])) if width else 8)
    natural = max((x[2] or base) + x[5] for x in operands)
    # A split upper-zero/lower-sum check still has a single wide result.
    high = max((x[2] + 1 for check in checks if check[0] in ("==", "===")
                for x in check[1:] if x[0] == "slice" and x[1] == ("name", out)), default=0)
    out_width = sem._checked(max(high, width or natural + extra))
    numbers = []
    for phase, key, bits, shift, signed, _ in operands:
        n = sem._checked(bits or base)
        if negative:
            value = -1 if signed else min(2, (1 << n) - 1)
        else:
            value = (1 << n) - 1 if not numbers else 1
        t.write(phase, key, value, n + shift, shift, n)
        numbers.append(value)
    x, y = numbers
    result = x + y if expr[0] == "+" else x - y
    t.write(at, out, result, out_width)
    return "Assume {} holds {} {} ({}) modulo its width.".format(out, x, expr[0], y)


def _plans(trigger, checks, at):
    guards = list(_terms(trigger))
    for check in checks:
        if check[0] in ("==", "==="):
            for dest, expr in (check[1:], check[:0:-1]):
                if expr[0] == "$past" and expr[1] == dest:
                    yield "hold", (dest,)
                if dest[0] in ("name", "slice") and expr[0] in (
                    "+", "-", "$past", "cast", "concat", "$signed", "$unsigned"
                ):
                    yield "negative_offset", (dest, expr)
                    yield "carry", (dest, expr)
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
    return _arithmetic(t, *args, at, checks, kind == "negative_offset")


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
    for kind, args in _plans(trigger, checks, at):
        if out["tried"] >= 12:
            break
        out["tried"] += 1
        t = _Trial(shapes, arrays)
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
        example = dict(kind=kind, result=result, sample=sample, assumption=assumption)
        if len(str(example)) > 1400:
            out["omitted_result"] = result
            if result == "violated":
                out["status"] = "unsupported"
                out["examples"] = []
                break
            continue
        out["examples"] = [example]
        if result == "violated":
            out["status"] = "candidate"
            break
    return out
