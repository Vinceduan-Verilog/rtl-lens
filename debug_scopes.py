"""Locate candidate declarations by indexed signals outside the preview set."""

from collections import defaultdict

from debug_lookup import _BOUNDS


def _spellings(db, prefix, nearby):
    """Probe a bounded set of distinct keys, skipping arbitrarily long runs."""
    keys = {prefix}
    # Check local spellings too. A global prefix can span millions of other
    # files' names even when the requested file has only a few declarations.
    for name in nearby:
        if name.startswith(prefix):
            keys.add(name)
            if len(keys) == 12:
                return keys
    low, high = prefix, prefix + "\uffff"
    for _ in range(12):
        row = db.execute(
            "SELECT name FROM fact INDEXED BY ix_name "
            "WHERE name>? AND name<? ORDER BY name LIMIT 1",
            (low, high),
        ).fetchone()
        if not row:
            break
        low = row[0]
        keys.add(low)
        if len(keys) == 12:
            break
    return keys


def _nearby(db, fid):
    names = {}
    for order in ("ASC", "DESC"):
        rows = db.execute(
            "SELECT kind,name FROM fact INDEXED BY ix_file WHERE fid=? "
            f"ORDER BY id {order} LIMIT 128",
            (fid,),
        ).fetchall()
        for kind, name in rows:
            if name and kind in ("port", "driver"):
                names[name] = None
        if len(rows) < 128:
            break
    return names


def _local(db, bounds, keys):
    # A file is written as a single run of fact ids. Exact (name,kind)
    # enables range seeks on the trailing rowid of ix_name. Recheck fid
    # even for external indexes with interleaved writes.
    fid, first, last = bounds
    return db.execute(
        "SELECT fid,scope,kind,name FROM fact INDEXED BY ix_name "
        "WHERE name IN (" + ",".join("?" * len(keys)) + ") "
        "AND kind IN ('driver','port') AND id BETWEEN ? AND ? AND fid=? "
        "ORDER BY name,kind,id LIMIT 12",
        (*sorted(keys), first, last, fid),
    )


def probe(db, pins, aliases, file):
    """Seek inside the requested file before limiting candidate sites.

    Return scores keyed by (file id, module type). No attempt to join across
    different declarations, or to select an active preprocessor branch.
    """
    bounds = None
    if file:
        bounds = db.execute(_BOUNDS, (file,)).fetchone()
        if not bounds or bounds[1] is None:
            return {}
        nearby = _nearby(db, bounds[0])

    hits = defaultdict(dict)
    names = list(dict.fromkeys(pins[:16] + [t for t in aliases if len(t) >= 3][:12]))
    for term in names:
        if term in pins and not bounds:
            for fid, scope in db.execute(
                "SELECT fid,scope FROM fact INDEXED BY ix_name "
                "WHERE name=? AND kind IN ('driver','port') LIMIT 12",
                (term,),
            ):
                if scope:
                    hits[fid, scope][term] = 69
        for spelling in dict.fromkeys((term, term.upper())):
            if bounds:
                rows = _local(db, bounds, _spellings(db, spelling, nearby))
            else:
                rows = db.execute(
                    "SELECT fid,scope,kind,name FROM fact INDEXED BY ix_name "
                    "WHERE name>=? AND name<? ORDER BY name,kind LIMIT 12",
                    (spelling, spelling + "\uffff"),
                )
            for fid, scope, kind, name in rows:
                if not scope or kind not in ("port", "driver"):
                    continue
                if name == term and term in pins:
                    hits[fid, scope][term] = 69
                    continue
                if name == spelling or name.startswith(spelling + "_"):
                    points = 24
                else:
                    points = 9
                scores = hits[fid, scope]
                scores[term] = max(scores.get(term, 0), points + 4 * (kind == "driver"))

    # Many writes of the same net are still a single hint.
    return {key: max(found.values()) + 5 * min(len(found) - 1, 3) for key, found in hits.items()}
