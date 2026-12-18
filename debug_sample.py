"""Bounded local evidence from schema 7. No source reads or substring scans in SQL."""

import re
import string
from collections import Counter
from os.path import commonprefix

_SELECT = (
    "SELECT f.id,f.scope,f.kind,f.name,f.target,f.detail,f.first,f.controls,"
    "s.path,s.tier FROM fact AS f {} CROSS JOIN src AS s ON s.id=f.fid "
)
_NAMES = (
    "SELECT name FROM fact INDEXED BY ix_scope "
    "WHERE scope=? AND kind=? AND name>? AND name<? ORDER BY name {} LIMIT ?"
)
_NETS = "SELECT net FROM wiring WHERE scope=? AND net>? AND net<? ORDER BY net {} LIMIT ?"
_SITES = (
    "SELECT site FROM wiring WHERE scope=? AND net=? AND site BETWEEN ? AND ? "
    "ORDER BY site {} LIMIT ?"
)
_CAMEL = re.compile(r"([a-z0-9])([A-Z])")
_NUMBER = re.compile("[0-9]+")
_FIELDS = re.compile("[a-z][a-z0-9]*")


def _interior(db, module, kind, low, high):
    """Keyset pages from both directions. Skip long runs of numbered replicas."""
    if kind == "bind":
        sql, args = _NETS, (module,)
    else:
        sql, args = _NAMES, (module, kind)
    size = 256 if kind == "driver" else 64
    for i in range(6):
        if low >= high:
            return
        order = "DESC" if i % 2 else "ASC"
        page = [r[0] for r in db.execute(sql.format(order), (*args, low, high, size))]
        yield from page
        if len(page) < size:
            return
        # Index seeks, never DISTINCT or OFFSET. An equal-key run cannot
        # consume the next page. Skip a dense numeric range heuristically.
        bound = page[-1]
        other = page[-16]
        if bound != other and _NUMBER.sub("#", bound) == _NUMBER.sub("#", other):
            for a, b in zip(_NUMBER.finditer(bound), _NUMBER.finditer(other)):
                if a[0] != b[0]:
                    bound = bound[: a.start()] + ("/" if i % 2 else ":")
                    break
        if i % 2:
            high = bound
        else:
            low = bound
    # Very large unrelated prefixes can hide an entire letter range.
    # Probe inside the common stem, e.g. "lane_a..." to "lane_z...".
    stem = commonprefix((low, high))
    for letter in string.ascii_letters:
        pivot = stem + letter
        if low < pivot < high:
            for row in db.execute(
                sql.format("ASC"), (*args, pivot, min(high, pivot + "\uffff"), 8)
            ):
                yield row[0]


def _choose(names, terms, topics, pins, count, replica):
    """Prefer whole words, specific compounds and varied signal families."""
    for pin in pins:
        yield pin
        count -= 1
    if not count or not terms:
        return
    positions = {word: i for i, word in enumerate(terms)}
    focus = set(topics)
    compact = {t.replace("_", ""): t for t in terms if t.replace("_", "")}
    if not compact:
        return
    pieces = re.compile("|".join(map(re.escape, sorted(compact, key=len, reverse=True))))
    ranked = []
    for name in names:
        lower = name.lower()
        tokens = pieces.findall(lower.replace("_", ""))
        numbered = bool(replica and replica.matches(name))
        if not (tokens or numbered) or name in pins:
            continue
        text = lower if name.islower() else _CAMEL.sub(r"\1_\2", name).lower()
        fields = set(_FIELDS.findall(text))
        fields.update(v.rstrip("0123456789") for v in tuple(fields) if v[-1].isdigit())
        whole = positions.keys() & (fields | {lower})
        hits = set(whole)
        hits.update(compact[v] for v in tokens if len(v) >= 3)
        if hits or numbered:
            score = (
                numbered,
                lower in positions,
                len(hits & focus),
                len(whole),
                len(hits),
                -min((positions[v] for v in hits), default=len(positions)),
            )
            ranked.append((score, name))
    families = Counter()
    for _, name in sorted(ranked, key=lambda pair: pair[0], reverse=True):
        family = _NUMBER.sub("#", name)
        families[family] += 1
        if families[family] <= 2:
            yield name
            count -= 1
            if not count:
                return


def sample(db, module, terms, file, topics, coverage=None, *, pins=(), replica=None):
    """Force bounded index slices. Never apply a rare file filter before LIMIT."""
    found = {}

    def fetch(index, where, args, count, order):
        sql = (
            _SELECT.format("INDEXED BY " + index if index else "")
            + "WHERE "
            + where
            + " ORDER BY "
            + order
            + " LIMIT ?"
        )
        rows = db.execute(sql, (*args, count)).fetchall()
        for r in rows:
            if (
                r["scope"] == module
                and r["tier"] in ("map", "full")
                and (not file or r["path"] == file)
                and r["kind"] in ("port", "driver", "bind")
            ):
                found[r["id"]] = r
        return rows

    # At most 224 edge rows, 208 name-prefix rows and 64 file rows.
    gaps = {}
    where = "f.scope=? AND f.kind=?"
    for kind, n in (("port", 32), ("driver", 56), ("bind", 24)):
        left = fetch("ix_scope", where, (module, kind), n, "f.name ASC")
        if len(left) < n:
            continue
        right = fetch("ix_scope", where, (module, kind), n, "f.name DESC")
        if {r["id"] for r in left}.intersection(r["id"] for r in right):
            continue
        gaps[kind] = left[-1]["name"], right[-1]["name"]
        if kind != "bind":
            for term in terms[:8]:
                for prefix in dict.fromkeys((term, term.upper())):
                    fetch(
                        "ix_scope",
                        where + " AND f.name>=? AND f.name<?",
                        (module, kind, prefix, prefix + "\uffff"),
                        10 if term in topics and kind == "driver" else 3,
                        "f.name ASC",
                    )
    bounds = (0, 2**63 - 1)
    if file and gaps:
        fid = db.execute("SELECT id FROM src WHERE path=?", (file,)).fetchone()
        if fid:
            first = fetch("ix_file", "f.fid=?", (fid[0],), 32, "f.id ASC")
            last = fetch("ix_file", "f.fid=?", (fid[0],), 32, "f.id DESC")
            if first:
                bounds = (first[0]["id"], last[0]["id"])

    # At most 1536 + 416 driver keys and 384 + 416 each for port and
    # wiring. Reserve all driver and binding details. Use spare rows from
    # overlapping slices for wider port sampling, within the 912-site cap.
    if gaps and (terms or topics or pins):
        port_room = 912 - len(found) - (24 * 14 if "driver" in gaps else 0)
        if "bind" in gaps:
            port_room -= 16 * 3
        pins = list(dict.fromkeys(pins[:16]))
        words = list(dict.fromkeys([*terms[:48], *sorted(topics)]))[:64]
        for kind in ("port", "bind", "driver"):
            if kind not in gaps:
                continue
            low, high = gaps[kind]
            if kind == "bind":
                # A bind fact is keyed by instance. Search actual nets instead.
                low, high = "", "\uffff"
                names = {}
            else:
                names = dict.fromkeys(r["name"] for r in found.values() if r["kind"] == kind)
            names.update(dict.fromkeys(_interior(db, module, kind, low, high)))
            if kind == "driver":
                # A visible output can have a writer hidden in a skipped family.
                for row in found.values():
                    if row["kind"] == "port" and row["target"] in ("output", "inout"):
                        names[row["name"]] = None
            for name in _choose(
                names, words, topics, pins, 24 if kind == "driver" else 16, replica
            ):
                if kind == "bind":
                    for order, n in (("ASC", 2), ("DESC", 1)):
                        sites = db.execute(
                            _SITES.format(order), (module, name, *bounds, n)
                        ).fetchall()
                        for (site,) in sites:
                            fetch("", "f.id=?", (site,), 1, "f.id ASC")
                        if len(sites) < n:
                            break
                    continue
                query = where + " AND f.name=? AND f.id BETWEEN ? AND ?"
                args = (module, kind, name, *bounds)
                side = 6 if kind == "driver" else (2 if port_room >= 16 * 6 else 1)
                head = fetch("ix_scope", query, args, side, "f.id ASC")
                if len(head) < side:
                    continue
                tail = fetch("ix_scope", query, args, side, "f.id DESC")
                lo, hi = head[-1]["id"], tail[-1]["id"]
                if side > 1 and hi - lo > 1:
                    mid = (lo + hi) // 2
                    fetch("ix_scope", query, (module, kind, name, mid, hi - 1), 1, "f.id ASC")
                    fetch("ix_scope", query, (module, kind, name, lo + 1, mid - 1), 1, "f.id DESC")
    if coverage is not None:
        coverage["driver_rows_sampled"] = coverage.get("driver_rows_sampled", 0) + sum(
            r["kind"] == "driver" for r in found.values()
        )
        coverage["driver_scopes_sliced"] = coverage.get("driver_scopes_sliced", 0) + int(
            "driver" in gaps
        )
    return found.values()
