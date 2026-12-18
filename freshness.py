"""Bounded metadata checks. A match does not establish content identity."""


def changed(root, row):
    p = root / row["path"]
    try:
        p.relative_to(root)
        if p.resolve(strict=True) != p:
            return True
        st = p.stat()
        return (st.st_mtime_ns, st.st_size) != (row["mtime"], row["size"])
    except (ValueError, OSError, RuntimeError):
        return True


def page(reader, offset=0, size=256):
    manifests = (
        "SELECT path,mtime,size FROM manifests UNION ALL " if reader.meta.get("profile") else ""
    )
    rows = reader.db.execute(
        manifests + "SELECT path,mtime,size FROM src LIMIT ? OFFSET ?",
        (size + 1, offset),
    ).fetchall()
    stale = [r["path"] for r in rows[:size] if changed(reader.root, r)]
    more = len(rows) > size
    return {
        "status": "stale"
        if stale
        else "partial"
        if more or offset
        else "verified"
        if rows
        else "unchecked",
        "checked": min(size, len(rows)),
        "offset": offset,
        "next_offset": offset + size if more else None,
        "changed_count": len(stale),
        "examples": [s[:250] for s in stale[:8]],
        "scope": "Known paths on this page only (size and mtime). Refresh to discover additions.",
    }


def evidence(reader, name, args, out, definition_paths):
    if name == "overview" and not args:
        return page(reader, size=8)
    if name == "search_file":
        # _single checks each successfully scanned source against the index.
        scanned = out.get("files_scanned", int(bool(out.get("file"))))
        return {
            "status": "partial" if out.get("skipped") else "verified" if scanned else "unchecked",
            "checked": scanned,
            "scope": "Files scanned on this page (size and mtime).",
        }
    paths = dict(definition_paths)
    for site in out.get("final_checks", {}).get("sites", ()):
        paths[site["file"]] = None
    if out.get("fault_hint"):
        paths[out["fault_hint"]["file"]] = None
    if out.get("cycle_hint"):
        paths[out["cycle_hint"]["file"]] = None
        if out["cycle_hint"].get("via_binding"):
            paths[out["cycle_hint"]["via_binding"]["file"]] = None
    if out.get("file"):
        paths[out["file"]] = None
    for key in (
        "items",
        "steps",
        "edges",
        "definitions",
        "focus_candidates",
        "script_sites",
        "signals",
        "evidence",
    ):
        for row in out.get(key, ()):
            if isinstance(row, dict) and row.get("file"):
                paths[row["file"]] = None
    stale = []
    for path in list(paths)[:8]:
        row = reader.db.execute("SELECT path,size,mtime FROM src WHERE path=?", (path,)).fetchone()
        if row is None or changed(reader.root, row):
            stale.append(path)
    coverage = out.get("coverage")
    if stale:
        out["stale_files"] = stale
    if stale or (isinstance(coverage, dict) and coverage.get("needs_refresh")):
        state = "stale"
    elif len(paths) > 8:
        state = "partial"
    else:
        state = "verified" if paths else "unchecked"
    return {
        "status": state,
        "checked": min(8, len(paths)),
        "available": len(paths),
        "scope": "Referenced source files only (size and mtime).",
    }
