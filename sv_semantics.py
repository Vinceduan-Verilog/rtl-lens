"""Bounded textual preprocessor context and reference candidates. No source reads."""

import json

BRANCH = {"ifdef", "ifndef", "elsif", "else", "endif"}
EVENTS = BRANCH | {"include", "define", "undef", "undefineall", "dynamic_include"}
DIRECTIONS = {"ifdef", "ifndef", "elsif", "macro_ref", "undef"}
IGNORE = EVENTS | set(
    "resetall timescale default_nettype unconnected_drive nounconnected_drive celldefine "
    "endcelldefine pragma line begin_keywords end_keywords __FILE__ __LINE__ "
    "delay_mode_distributed delay_mode_path delay_mode_unit delay_mode_zero default_decay_time "
    "default_trireg_strength protect endprotect protected endprotected".split()
)


def prepare(db):
    for sql in (
        "CREATE TABLE IF NOT EXISTS sv_sources(fid INTEGER PRIMARY KEY)",
        "CREATE TABLE IF NOT EXISTS sv_conditions(fid INTEGER,line INTEGER,terms TEXT,"
        "PRIMARY KEY(fid,line)) WITHOUT ROWID",
        "CREATE TRIGGER IF NOT EXISTS sv_drop AFTER DELETE ON src BEGIN "
        "DELETE FROM sv_sources WHERE fid=OLD.id; DELETE FROM sv_conditions WHERE fid=OLD.id; END",
        "CREATE TABLE IF NOT EXISTS config_define(name TEXT,detail TEXT,path TEXT,line INTEGER)",
        "CREATE INDEX IF NOT EXISTS ix_config ON config_define(name)",
    ):
        db.execute(sql)


class Branches:
    """Store the source of each test, leaving filelist-dependent values late bound."""

    def __init__(self, db, fid):
        self.db, self.fid = db, fid
        self.stack = []
        self.default = "config"
        self.local = {}
        self.invalid = False
        self.line = 0

    def record(self, kind, name, line):
        if kind not in BRANCH:
            if kind in ("define", "undef") and len(name) <= 256:
                if len(self.local) >= 4096:
                    self.local.clear()
                    self.default = "unknown"
                self.local[name] = "unknown" if self.stack else kind
            else:
                self.local.clear()
                self.default = "undef" if kind == "undefineall" and not self.stack else "unknown"
            return
        if self.invalid:
            return

        # Each frame is a conjunction. An elsif negates the previous test.
        test = [name, kind != "ifndef", line, self.local.get(name, self.default)]
        if len(name) > 256 or not name:
            test = ["?", True, line, "unknown"]
        if kind in ("ifdef", "ifndef"):
            self.stack.append(([test], False))
        elif not self.stack:
            self.invalid = True
        elif kind == "endif":
            self.stack.pop()
        else:
            terms, seen_else = self.stack[-1]
            if seen_else:
                self.invalid = True
            terms[-1][1] = not terms[-1][1]
            if kind == "elsif":
                terms.append(test)
            self.stack[-1] = (terms, kind == "else")
        current = [term for terms, _ in self.stack for term in terms]
        if len(current) > 32 or self.line == line:
            self.invalid = True
        self.line = line
        self.db.execute(
            "INSERT OR REPLACE INTO sv_conditions VALUES(?,?,?)",
            (self.fid, line, json.dumps(None if self.invalid else current)),
        )


def configured(reader, name, scope, contains, file, limit, offset):
    if scope or not available(reader.db):
        return {"items": [], "next_offset": None}
    test = "name_matches(name,?)" if "*" in name else "name=?"
    rows = reader.db.execute(
        "SELECT name,detail,path AS file,line FROM config_define WHERE "
        + (test if name else "1")
        + " AND instr(path,?) AND instr(name||' '||detail,?) ORDER BY rowid LIMIT ? OFFSET ?",
        ((name,) if name else ()) + (file, contains, limit + 1, offset),
    ).fetchall()
    return {
        "items": [dict(row, kind="config_define") for row in rows[:limit]],
        "next_offset": offset + limit if len(rows) > limit else None,
    }


def available(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE name='sv_sources'").fetchone()


def _conditions(db, row, path):
    start = row["line"]
    hit = db.execute(
        "SELECT line,terms FROM sv_conditions WHERE fid=(SELECT id FROM src WHERE path=?) "
        "AND line<=? ORDER BY line DESC LIMIT 1",
        (path, start),
    ).fetchone()
    if not hit:
        return
    terms = json.loads(hit[1])
    if terms is None or hit[0] == start:
        row["config_state"] = "unknown"
        return
    if not terms:
        return
    state = "enabled"
    conditions = []
    for name, positive, line, source in terms:
        conditions.append({"name": name, "defined": positive, "line": line, "source": source})
        if source == "config":
            hit = db.execute("SELECT 1 FROM config_define WHERE name=? LIMIT 1", (name,)).fetchone()
            source = "define" if hit else "unknown"
        if source == "unknown":
            if state != "disabled":
                state = "unknown"
        elif (source == "define") != positive:
            state = "disabled"
    # Preserve a pageable result even with long chains of elsif tests.
    if len(conditions) > 8 or sum(len(t["name"]) for t in conditions) > 768:
        row["conditions_truncated"] = True
        conditions = conditions[-3:]
    row.update(conditions=conditions, config_state=state)


def _candidates(db, row):
    typed = row["kind"] == "type_ref"
    scope = row.get("target") if typed else ""
    sql = (
        "SELECT f.kind,s.path AS file,f.first AS line,f.scope FROM fact f "
        "JOIN src s ON f.fid=s.id WHERE f.name=? AND "
        + ("f.kind IN ('typedef','class')" if typed else "f.kind='define'")
    )
    args = (row["name"],)
    if scope:
        sql += " AND f.scope=?"
        args += (scope,)
    if not typed:
        sql += " UNION ALL SELECT 'config_define',path,line,'' FROM config_define WHERE name=?"
        args += args
    hits = list(db.execute(sql + " LIMIT 4", args))
    row["resolution"] = ("unresolved", "candidate", "ambiguous")[min(len(hits), 2)]
    if hits:
        row["candidates"] = []
        for hit in hits[:3]:
            candidate = {k: v for k, v in dict(hit).items() if v}
            if candidate["kind"] != "config_define":
                _conditions(db, candidate, candidate["file"])
                # Query the definition directly to inspect its complete condition preview.
                candidate.pop("conditions", None)
                candidate.pop("conditions_truncated", None)
            row["candidates"].append(candidate)
    if len(hits) > 3:
        row["more_candidates"] = True


def enrich(reader, items, file=None):
    db = reader.db
    if not items or not available(db):
        return
    for row in items:
        _conditions(db, row, file or row["file"])
        if row["kind"] in DIRECTIONS | {"type_ref"} and row.get("name"):
            _candidates(db, row)
