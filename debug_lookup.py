"""Bounded declaration and verification facts for symptom-first retrieval."""

_SPECIAL = "f.kind NOT IN ('bind','driver','guard','port')"
_BOUNDS = (
    "SELECT s.id,"
    "(SELECT id FROM fact INDEXED BY ix_file WHERE fid=s.id ORDER BY id LIMIT 1),"
    "(SELECT id FROM fact INDEXED BY ix_file WHERE fid=s.id ORDER BY id DESC LIMIT 1) "
    "FROM src s WHERE s.path=?"
)


def facts(reader, kinds, count, names=(), file=""):
    """Use exact index keys followed by a rowid range for file-local queries."""
    if not kinds or count <= 0:
        return []
    index = "ix_name" if names else "ix_special"
    where = ["f.kind IN (" + ",".join("?" * len(kinds)) + ")"]
    params = list(kinds)
    if names:
        where.append("f.name IN (" + ",".join("?" * len(names)) + ")")
        params.extend(names)
    else:
        where.append(_SPECIAL)
    fid = None
    if file:
        # catalog writes each file in a single consecutive run, including on
        # refresh. Both secondary indexes end in the implicit integer rowid.
        bounds = reader.db.execute(_BOUNDS, (file,)).fetchone()
        if not bounds or bounds[1] is None:
            return []
        fid, first, last = bounds
        where.append("f.id BETWEEN ? AND ?")
        params.extend((first, last))
    sql = (
        "SELECT f.kind,f.name,f.scope,f.target,substr(f.detail,1,200) AS detail,"
        "f.first AS line,f.last AS end,s.path AS file,s.tier,s.size,s.id,s.mtime,s.lines "
        "FROM fact AS f INDEXED BY "
        + index
        + " CROSS JOIN src s ON s.id=f.fid WHERE "
        + " AND ".join(where)
        + " LIMIT ?"
    )
    # Recheck ownership after LIMIT even for a non-contiguous external index.
    rows = reader.db.execute(sql, (*params, count))
    return [dict(row) for row in rows if fid is None or row["id"] == fid]
