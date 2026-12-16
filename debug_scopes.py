"""Locate candidate declarations by indexed signals outside the preview set."""

from collections import defaultdict


def probe(db, pins, aliases, file):
    """Bound every name range *before* filtering by file, scope and row kind.

    Return scores keyed by (file id, module type). No attempt to join across
    different declarations, or to select an active preprocessor branch.
    """
    wanted = None
    if file:
        row = db.execute("SELECT id FROM src WHERE path=?", (file,)).fetchone()
        if not row:
            return {}
        wanted = row[0]

    hits = defaultdict(dict)
    names = list(dict.fromkeys(pins[:16] + [t for t in aliases if len(t) >= 3][:12]))
    for term in names:
        if term in pins:
            for fid, scope in db.execute(
                "SELECT fid,scope FROM fact INDEXED BY ix_name "
                "WHERE name=? AND kind IN ('driver','port') LIMIT 12",
                (term,),
            ):
                if scope and (wanted is None or wanted == fid):
                    hits[fid, scope][term] = 69
        for spelling in dict.fromkeys((term, term.upper())):
            rows = db.execute(
                "SELECT fid,scope,kind,name FROM fact INDEXED BY ix_name "
                "WHERE name>=? AND name<? ORDER BY name,kind LIMIT 12",
                (spelling, spelling + "\uffff"),
            )
            for fid, scope, kind, name in rows:
                if not scope or kind not in ("port", "driver"):
                    continue
                if wanted is not None and fid != wanted:
                    continue
                if name == spelling or name.startswith(spelling + "_"):
                    points = 24
                else:
                    points = 9
                scores = hits[fid, scope]
                scores[term] = max(scores.get(term, 0), points + 4 * (kind == "driver"))

    # Many writes of the same net are still a single hint.
    return {key: max(found.values()) + 5 * min(len(found) - 1, 3) for key, found in hits.items()}
