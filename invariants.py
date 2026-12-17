"""Suggest one pre-edge ownership check, only for a bounded local allocator pattern."""

import json
import re

from cycle_compare import _BIT, _write
from lex_sv import IDENT, tokenize


_LOOP = re.compile(
    r"(?:int|integer)\s+([A-Za-z_][\w$]*)\s*=\s*0\s*;\s*\1\s*<\s*([1-8])\s*;"
    r"\s*(?:\1\s*\+\+|\+\+\s*\1|\1\s*=\s*\1\s*\+\s*1)"
)
_EXCLUDED = re.compile(r"!\((!?)([A-Za-z_][\w$]*)\)")


def _selector(scope, mask, selected):
    """Require whole-net connections to an input and output of one known instance."""
    db = scope.reader.db
    pins = []
    for net in (mask, selected):
        rows = db.execute(
            "SELECT i.id,i.target,b.target,b.first,b.detail,i.fid FROM wiring w "
            "JOIN fact b ON b.id=w.site JOIN fact i ON b.owner=i.id "
            "WHERE w.scope=? AND w.net=? LIMIT 2",
            (scope.module, net),
        ).fetchall()
        if len(rows) != 1:
            return
        owner, child, pin, line, detail, fid = rows[0]
        if (
            detail != net
            or fid != scope.info["id"]
            or not scope.first <= line <= scope.last
            or (pins and pins[0][0] != owner)
        ):
            return
        pins.append((owner, pin, line))

    definitions = db.execute(
        "SELECT s.id,s.path,s.tier,d.last,d.kind FROM fact d JOIN src s ON s.id=d.fid WHERE d.name=? "
        "AND d.kind IN ('module','interface','program') LIMIT 2",
        (child,),
    ).fetchall()
    if len(definitions) != 1:
        return
    row = definitions[0]
    if row["tier"] != "full" or row["kind"] != "module" or not row["last"]:
        return
    # The selector can live in a different file. Recheck its source even if
    # the caller requested just a local trace, keeping the original trace on failure.
    end = {}
    try:
        scope.reader.snippet(row["path"], row["last"], 0, _capture=end)
    except (OSError, ValueError):
        return
    text, _, clipped = end.get(row["last"], ("", 0, True))
    if clipped or "endmodule" not in tokenize(text)[0]:
        return
    for (_, pin, _), direction in zip(pins, ("input", "output")):
        rows = db.execute(
            "SELECT fid,target FROM fact WHERE scope=? AND kind='port' AND name=? LIMIT 2",
            (child, pin),
        ).fetchall()
        if len(rows) != 1 or tuple(rows[0]) != (definitions[0]["id"], direction):
            return
    return [pin[2] for pin in pins]


def _clocked(rows, name, edge):
    """Do not drop unrecognized writes when checking uniqueness or priority."""
    writes = []
    for row in rows:
        if row["name"] != name:
            continue
        w = _write(row)
        controls = row["controls"]
        if (
            not w
            or w.op != "<="
            or w.edge != edge
            or len(controls) >= 9
            or any(k not in ("event", "if", "else", "for") for k, _ in controls)
            or any(not _EXCLUDED.fullmatch(g) for g in w.leading)
        ):
            return None
        loops = [v for k, v in controls if k == "for"]
        writes.append((w, loops))
    return writes


def _zero(write):
    bit = _BIT.fullmatch(write.rhs)
    return bit and bit[1] == "0"


def _clears(writes, active):
    # Only whole-register clears in earlier, excluded branches are safe to ignore.
    for w, loops in writes:
        i = len(w.leading)
        if (
            loops
            or w.indices
            or not _zero(w)
            or i >= len(active.leading)
            or active.leading[:i] != w.leading
            or active.leading[i] != "!(" + w.condition + ")"
        ):
            return False
    return True


def _lanes(release, loops):
    """Expand only a scalar release or a literal bounded array of valid/ID pairs."""
    valid, saved = release.condition, release.indices[0]
    if not loops:
        if IDENT.fullmatch(valid) and IDENT.fullmatch(saved):
            return [(valid, saved)]
        return
    m = _LOOP.fullmatch(loops[0]) if len(loops) == 1 else None
    if not m:
        return
    suffix = f"[{m[1]}]"
    for term in (valid, saved):
        if not term.endswith(suffix) or not IDENT.fullmatch(term[: -len(suffix)]):
            return
    return [
        (valid.replace(suffix, f"[{n}]"), saved.replace(suffix, f"[{n}]")) for n in range(int(m[2]))
    ]


def _claim(rows, release):
    """Find a unique guarded set on the same clock, allowing excluded resets."""
    writes = _clocked(rows, release.name, release.edge)
    if not writes:
        return
    indexed = [(w, loops) for w, loops in writes if w.indices]
    if len(indexed) != 2:
        return
    (a, la), (b, lb) = indexed
    if b == release:
        a, la, b, lb = b, lb, a, la
    value = _BIT.fullmatch(b.rhs)
    if (
        a != release
        or lb
        or not value
        or value[1] != "1"
        or b.leading != a.leading
        or not IDENT.fullmatch(b.condition)
        or len(b.indices) != 1
        or not IDENT.fullmatch(b.indices[0])
        or not _clears([(w, loops) for w, loops in writes if not w.indices], a)
    ):
        return
    lanes = _lanes(release, la)
    if lanes:
        return b, lanes


def _allocation(rows, claim):
    """A held ID may be selected earlier than the ownership bit is written."""
    slot = claim.indices[0]
    writes = _clocked(rows, slot, claim.edge)
    if writes is None:
        return
    if not writes:
        return claim, slot
    loads = [(w, loops) for w, loops in writes if not _zero(w)]
    if len(loads) != 1:
        return
    load, loops = loads[0]
    if (
        loops
        or load.indices
        or not IDENT.fullmatch(load.rhs)
        or not IDENT.fullmatch(load.condition)
        or not _clears([(w, loops) for w, loops in writes if w != load], load)
        or any(row["name"] == load.rhs for row in rows)
    ):
        return
    return load, load.rhs


def propose(scope, rows, item, base, comb, state):
    """Attach an assertion candidate. Neither ownership nor selector behavior is proven."""
    if (
        state.edge == "unknown"
        or len(state.indices) != 1
        or state.op != "<="
        or not _zero(state)
        or comb.leading
        or "endmodule" not in tokenize(scope.source(scope.last))[0]
    ):
        return
    claim = _claim(rows, state)
    if not claim:
        return
    commit, lanes = claim
    item["check"] += (
        " For a free list, check the chosen ID at allocation. A busy ID needs "
        "matching retirement on some lane that edge."
    )
    allocation = _allocation(rows, commit)
    if not allocation:
        return
    load, selected = allocation
    lines = _selector(scope, base.name, selected)
    if not lines:
        return
    exclusions = dict.fromkeys(state.leading + load.leading)
    terms = []
    for expr in exclusions:
        m = _EXCLUDED.fullmatch(expr)
        terms.append(("" if m[1] else "!") + m[2])
    terms.append(load.condition)
    if any("!" + x in terms for x in terms):
        return
    guard = " && ".join(dict.fromkeys(terms))
    releases = [f"({valid} && {saved} == {selected})" for valid, saved in lanes]
    predicate = " || ".join([f"!{state.name}[{selected}]"] + releases)
    lines.extend((base.line, comb.line, state.line, commit.line, load.line))
    gate = [row for row in rows if row["name"] == load.condition]
    if len(gate) == 1 and gate[0]["source"]:
        lines.append(gate[0]["line"])
    candidate = {
        "kind": "no_live_reuse",
        "edge": state.edge,
        "event": load.condition,
        "chosen": selected,
        "busy": state.name,
        "release": releases,
        "lines": sorted(set(lines)),
        "sv": f"always @({state.edge}) if ({guard}) assert ({predicate});",
        "basis": "Candidate. Verify selector, ID widths, reset/flush, known inputs and priority. "
        "Compare failing and healthy runs. Once ownership is corrupted, track accepted IDs "
        "through retirement independently. A clear busy bit can hide later collisions.",
    }
    if len(json.dumps(candidate)) <= 1000:
        item["invariant"] = candidate
        item["lines"] = sorted(set(item["lines"]).union(lines))
