"""Small design views backed by the index, without opening source files."""

import json
import re
import sv_semantics


# Keep these predicates identical to their partial indexes. Older databases
# still work using ix_file and a sort.
_DEFS = "kind IN ('module','interface','program','package','class','method','script_def','define')"
_HEADER_DEFS = (
    "kind IN ('module','interface','program','package','class','method','script_def','define',"
    "'typedef','enum_member','parameter','localparam','include','type_ref','macro_ref','undef','ifdef','ifndef','elsif','else','endif','undefineall','dynamic_include')"
)
_SAMPLE = 256
_HANDSHAKE = re.compile(r"(.*?)(valid|ready)(?:_(?:i|o|in|out))?$", re.I)


def _cost(value):
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))


def _file_outline(reader, file, limit, offset):
    src = reader.db.execute("SELECT id,lang,tier,lines FROM src WHERE path=?", (file,)).fetchone()
    if src is None:
        raise ValueError("Expected an exact indexed file path")
    header = file.lower().endswith((".svh", ".vh"))
    columns = "kind,scope,name,target,first AS line,last AS end"
    predicate = _DEFS
    meaning = (
        "Indexed definitions in source order. Class, method and script ranges cover headers only."
    )
    if header:
        columns += ",substr(detail,1,120) AS detail"
        predicate = _HEADER_DEFS
        meaning = (
            "Indexed declarations and directives in source order. Detail previews have at most "
            "120 characters. Includes are not expanded. Class and method ranges cover headers only."
        )
    rows = reader.db.execute(
        f"SELECT {columns} FROM fact WHERE fid=? AND {predicate} ORDER BY first,id LIMIT ? OFFSET ?",
        (src["id"], limit + 1, offset),
    )
    items = [{k: v for k, v in dict(row).items() if v not in ("", None)} for row in rows]
    sv_semantics.enrich(reader, items[:limit], file)
    return {
        "view": "file_outline",
        "file": file,
        "lang": src["lang"],
        "tier": src["tier"],
        "lines": src["lines"],
        "items": items[:limit],
        "next_offset": offset + limit if len(items) > limit else None,
        "meaning": meaning,
    }


def _definitions(reader, module):
    return reader.facts("f.kind IN ('module','interface','program') AND f.name=?", [module], 7)


def _hints(basis, sample, candidates):
    """Cap both the scanned rows and the bytes kept from very wide identifiers."""
    items = []
    more = len(sample) > _SAMPLE
    for item in candidates:
        if len(items) == 6 or _cost(items + [item]) > 2000:
            more = True
            break
        items.append(item)
    return {
        "basis": basis,
        "sampled": min(len(sample), _SAMPLE),
        "possibly_more": more,
        "items": items,
    }


def _events(drivers):
    seen = set()
    for name, line, controls in drivers[:_SAMPLE]:
        for kind, value in json.loads(controls) if controls else ():
            if kind == "event" and value not in seen:
                seen.add(value)
                yield {"event": value, "example_driver": name, "line": line}


def _pairs(ports):
    groups = {}
    for name, line, direction in ports[:_SAMPLE]:
        match = _HANDSHAKE.fullmatch(name)
        if not match or direction not in ("input", "output"):
            continue
        prefix, role = match.groups()
        if (prefix + role).lower().endswith("invalid"):
            continue
        group = groups.setdefault(prefix, {})
        role = role.lower()
        # Do not choose between two similarly named valid or ready ports.
        group[role] = None if role in group else (name, line, direction)
    for group in groups.values():
        valid, ready = group.get("valid"), group.get("ready")
        if valid and ready and valid[2] != ready[2]:
            yield {
                "valid": valid[0],
                "valid_line": valid[1],
                "valid_direction": valid[2],
                "ready": ready[0],
                "ready_line": ready[1],
                "ready_direction": ready[2],
            }


def _module_card(reader, module, limit, offset):
    defs = _definitions(reader, module)
    out = {
        "view": "module_card",
        "module": module,
        "definitions": defs[:6],
        "possibly_more": len(defs) > 6,
    }
    if len(defs) != 1:
        # Scope keys alone do not disambiguate declarations.
        out["status"] = "ambiguous" if defs else "not_found"
        return out

    definition = defs[0]
    tier = definition["tier"]
    counts = dict(ports=None, instances=None, assertions=None, parameters=None, always_blocks=None)
    out.update(
        status="ok",
        tier=tier,
        counts=counts,
        not_indexed=["parameters", "always_blocks"],
        items=[],
        next_offset=None,
        meaning="Items are indexed ports ordered by name. Counts are textual sites. Null indicates insufficient detail. Samples are heuristic.",
    )
    if tier == "units":
        return out

    db = reader.db
    if (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='card_sources' AND type='table'"
        ).fetchone()
        and db.execute(
            "SELECT 1 FROM card_sources c JOIN src s ON s.id=c.fid WHERE s.path=?",
            (definition["file"],),
        ).fetchone()
    ):
        scope = (module,)
        counts["parameters"] = db.execute(
            "SELECT count(*) FROM fact WHERE scope=? AND kind IN ('parameter','localparam')", scope
        ).fetchone()[0]
        out["parameters"] = [
            dict(row)
            for row in db.execute(
                "SELECT name,kind,substr(detail,1,100) AS expression_preview,first AS line FROM fact "
                "WHERE scope=? AND kind IN ('parameter','localparam') ORDER BY first,id LIMIT 6",
                scope,
            )
        ]
        out["not_indexed"].remove("parameters")
        if tier == "full":
            counts["always_blocks"] = db.execute(
                "SELECT count(*) FROM fact WHERE scope=? AND kind='always_block'", scope
            ).fetchone()[0]
            out["not_indexed"].remove("always_blocks")
    counts["instances"] = db.execute(
        "SELECT coalesce(sum(sites),0) FROM repeat_sites WHERE parent=?", (module,)
    ).fetchone()[0]
    counts["ports"] = db.execute(
        "SELECT count(*) FROM fact WHERE scope=? AND kind='port'", (module,)
    ).fetchone()[0]
    sql = (
        "SELECT name,first,target FROM fact WHERE scope=? AND kind='port' ORDER BY name,id LIMIT ?"
    )
    ports = list(db.execute(sql, (module, _SAMPLE + 1)))
    page = (
        ports[offset : offset + limit]
        if counts["ports"] == len(ports) or offset + limit <= len(ports)
        else db.execute(sql + " OFFSET ?", (module, limit, offset))
    )
    out["items"] = [dict(name=n, direction=d, line=i) for n, i, d in page]
    if offset + limit < counts["ports"]:
        out["next_offset"] = offset + limit
    out["interfaces"] = _hints(
        "Valid/ready names with opposite directions in a port sample", ports, _pairs(ports)
    )

    if tier == "full":
        counts["assertions"] = db.execute(
            "SELECT count(*) FROM fact WHERE scope=? AND kind='assertion' "
            "AND fid=(SELECT id FROM src WHERE path=?) AND first BETWEEN ? AND ?",
            (
                module,
                definition["file"],
                definition["line"],
                definition.get("end", definition["line"]),
            ),
        ).fetchone()[0]
        drivers = list(
            db.execute(
                "SELECT name,first,controls FROM fact WHERE scope=? AND kind='driver' "
                "ORDER BY name,id LIMIT ?",
                (module, _SAMPLE + 1),
            )
        )
        out["domains"] = _hints(
            "Distinct edge event expressions in a driver sample. Clock and reset roles unverified",
            drivers,
            _events(drivers),
        )
    return out


def _label(text):
    # Keep each untrusted identifier or path inside one line of the code fence.
    return "".join(c if c.isprintable() and c != "`" else "\\u%04x" % ord(c) for c in text)


def _tree(reader, top, limit, depth):
    lines = [
        "# RTL hierarchy",
        "",
        "Textual sites by type, before elaboration. Inactive branches may appear. "
        "Check index freshness before relying on this snapshot.",
        "",
        "```text",
    ]
    expanded = {}
    files = {}
    edges = 0
    cost = 0
    metadata = 0

    def visit(module, level, edge=None):
        nonlocal edges, cost, metadata
        if edge and edges >= limit:
            return False
        row = "  " * level + _label(module)
        if edge:
            row += " x%d (e.g. %s at line %d)" % (
                edge["source_sites"],
                _label(edge["name"]),
                edge["line"],
            )
        defs = _definitions(reader, module)
        expand = False
        file = None
        if len(defs) != 1:
            row += " [ambiguous]" if defs else " [unresolved]"
        else:
            d = defs[0]
            file = d["file"]
            row += "  %s:%d" % (_label(file), d["line"])
            if d["tier"] == "units":
                row += " [units only]"
            elif expanded.get(module, depth + 1) <= level:
                row += " [already shown]"
            elif level == depth:
                row += " [depth limit]"
            else:
                expand = True
        cost += _cost(row)
        if file and file not in files:
            metadata += _cost({"file": file}) + 1
        # Leave room for protocol metadata, the heading and the closing fence.
        if cost > 9900 or cost + metadata > 11300:
            return False
        if file:
            files[file] = {"file": file}
        lines.append(row)
        edges += int(edge is not None)
        if expand:
            expanded[module] = level
            group = reader.hierarchy(module, depth=1, limit=limit - edges + 1, grouped=True)
            for child in group["edges"]:
                if not visit(child["target"], level + 1, child):
                    return False
        return True

    complete = visit(top, 0)
    if not complete:
        lines.append("... [output limit]")
    lines.append("```")
    return {
        "view": "design_tree",
        "top": top,
        "depth": depth,
        "edge_count": edges,
        "truncated": not complete,
        "definitions": list(files.values()),
        "markdown": "\n".join(lines) + "\n",
    }


def view(reader, module=None, file=None, top=None, limit=20, offset=None, depth=None, format=None):
    """One selector per overview view. The caller validates scalar bounds."""
    selectors = [x for x in (module, file, top) if x is not None]
    if len(selectors) != 1 or not selectors[0].strip():
        raise ValueError("Choose exactly one nonempty module, file or top")
    if top is not None:
        if offset is not None or format not in (None, "markdown"):
            raise ValueError("A tree takes top and optional limit, depth and format=markdown")
        return _tree(reader, top, limit, depth if depth is not None else 2)
    if depth is not None or format is not None:
        raise ValueError("depth and format require top")
    if module is not None:
        return _module_card(reader, module, limit, offset or 0)
    return _file_outline(reader, file, limit, offset or 0)
