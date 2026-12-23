"""Read-only, bounded source queries. Never execute or import project files."""

import collections
import json
import re
import sqlite3
import sv_semantics
from pathlib import Path
from catalog import SCHEMA
from lex_sv import IDENT, identifiers

UVM = (
    "class",
    "method",
    "field",
    "create",
    "connect",
    "config_get",
    "config_set",
    "start",
    "start_item",
    "finish_item",
    "run_test",
    "override",
    "send",
    "receive",
    "report",
    "assertion",
    "bind_directive",
)
SCRIPTS = ("script_def", "script_dep", "script_file", "script_call")
DEFS = (
    "module",
    "program",
    "interface",
    "package",
    "class",
    "define",
    "method",
    "script_def",
    "typedef",
    "enum_member",
)
COLUMNS = "f.kind,f.scope,f.name,f.target,f.detail,s.path AS file,s.tier,f.first AS line,f.last AS end,f.controls"
NOTE = "Static source candidates only. Includes inactive branches. Verify configuration, generates, indices, macros and runtime behavior."


def short(row):
    result = {
        k: v
        for k, v in dict(row).items()
        if v not in ("", None) and not (k == "end" and v == row["line"])
    }
    if "controls" in result:
        result["controls"] = json.loads(result["controls"])
    return result


def names(expr):
    return list(
        dict.fromkeys(
            w
            for w in identifiers(expr)
            if w
            not in ("if", "else", "default", "for", "case", "begin", "end", "signed", "unsigned")
        )
    )


def _name_matches(value, pattern):
    """Bounded, case-sensitive wildcard matching with only '*' special."""
    parts = pattern.split("*")
    start, end = len(parts[0]), len(value) - len(parts[-1])
    if start > end or not value.startswith(parts[0]) or not value.endswith(parts[-1]):
        return False
    for part in parts[1:-1]:
        hit = value.find(part, start, end)
        if hit < 0:
            return False
        start = hit + len(part)
    return True


class Reader:
    def __init__(self, db):
        self.db = sqlite3.connect(Path(db).resolve(strict=True).as_uri() + "?mode=ro", uri=True)
        try:
            self._load_index()
        except Exception:
            self.db.close()
            raise

    def _load_index(self):
        self.db.row_factory = sqlite3.Row
        self.db.create_function("has_net", 2, lambda expr, key: int(key in identifiers(expr)))
        self.db.create_function("name_matches", 2, _name_matches)
        self.db.create_function(
            "uses_control",
            2,
            lambda data, key: int(any(key in identifiers(v) for _, v in json.loads(data))),
        )
        self.db.execute("PRAGMA query_only=ON")
        if self.db.execute("PRAGMA user_version").fetchone()[0] != 9021:
            raise ValueError("Not an RTL Lens database")
        self.meta = dict(self.db.execute("SELECT * FROM meta"))
        if self.meta.get("schema") != SCHEMA:
            raise ValueError("Index missing or outdated. Rebuild to a new database.")
        self.root = Path(self.meta.pop("root"))
        self.check_ready()

    def check_ready(self):
        status = self.db.execute("SELECT v FROM meta WHERE k='state'").fetchone()
        if not status or status[0] != "ready":
            raise ValueError(
                "Incomplete checkpoint build. Rerun the index command before querying."
            )

    def facts(self, where, args, limit=20, offset=0, numbered=False):
        # The SQL fragments come exclusively from this module. Parameters bind user data.
        sql = (
            "SELECT "
            + ("f.id AS seq,f.owner AS owner," if numbered else "")
            + COLUMNS
            + " FROM fact f JOIN src s ON s.id=f.fid WHERE "
            + where
            + " LIMIT ? OFFSET ?"
        )
        return [short(r) for r in self.db.execute(sql, (*args, limit, offset))]

    def overview(self):
        meta = dict(self.db.execute(
            "SELECT k,v FROM meta WHERE k NOT IN ('root','profile','search_generation')"
        ))
        sources = [
            dict(r)
            for r in self.db.execute(
                "SELECT lang,tier,count(*) files,sum(lines) lines FROM src GROUP BY lang,tier"
            )
        ]
        # Schema 7 databases built before these summaries remain queryable.
        unknown = '{"status":"unavailable","hint":"Refresh to record this summary."}'
        coverage = json.loads(meta.pop("coverage", unknown))
        tiers = {r["tier"]: r["files"] for r in sources if r["lang"] == "sv"}
        coverage.update(
            indexed_files=sum(r["files"] for r in sources),
            hdl_files=sum(tiers.values()),
            hierarchy_files=tiers.get("map", 0) + tiers.get("full", 0),
            signal_files=tiers.get("full", 0),
        )
        unresolved = json.loads(meta.pop("unresolved_instances", unknown))
        return dict(
            meta,
            sources=sources,
            coverage=coverage,
            unresolved_instances=unresolved,
            issues=self.db.execute("SELECT count(*) FROM issue").fetchone()[0],
            examples=[dict(r) for r in self.db.execute("SELECT * FROM issue LIMIT 10")],
        )

    def project_files(self, contains="", tier="", limit=15, offset=0):
        rows = list(
            self.db.execute(
                "SELECT path AS file, lang, tier, lines, size AS bytes FROM src "
                "WHERE instr(path,?) AND (?='' OR tier=?) ORDER BY path LIMIT ? OFFSET ?",
                (contains, tier, tier, limit + 1, offset),
            )
        )
        return {
            "items": [dict(r) for r in rows[:limit]],
            "next_offset": offset + limit if len(rows) > limit else None,
        }

    def find(
        self, name="", kind="", scope="", contains="", file="", limit=15, offset=0, category=None
    ):
        kinds = UVM if category == "uvm" else SCRIPTS if category == "scripts" else ()
        if kind and kinds and kind not in kinds:
            raise ValueError("Allowed: " + ", ".join(kinds))
        if kind == "config_define":
            return sv_semantics.configured(self, name, scope, contains, file, limit, offset)
        kinds = (kind,) if kind else kinds
        tests, params = [], []
        if kind == "guard":
            tests.append("f.controls IS NOT NULL")
            kinds = ("driver",)
        if "*" in name:
            name = re.sub(r"\*+", "*", name)
            if name == "*":
                name = ""
            prefix = name.partition("*")[0]
            if prefix:
                tests.append("f.name>=? AND f.name<?")
                params.extend((prefix, prefix + chr(0x10FFFF)))
            if name.startswith("*") and name.endswith("*") and name.count("*") == 2:
                # The sole interior literal can be checked inside SQLite.
                # instr keeps case and treats ?, [], % and _ as ordinary text.
                tests.append("instr(f.name,?)>0")
                params.append(name[1:-1])
            elif name and name != prefix + "*":
                tests.append("name_matches(f.name,?)")
                params.append(name)
        elif name:
            tests.append("f.name=?")
            params.append(name)
        if scope:
            tests.append("f.scope=?")
            params.append(scope)
        if not kinds and not (scope or name or contains or file):
            kinds = DEFS
        if kinds:
            if set(kinds).isdisjoint(("bind", "driver", "guard", "port")):
                tests.append("f.kind NOT IN ('bind','driver','guard','port')")
            tests.append("f.kind IN (" + ",".join("?" * len(kinds)) + ")")
            params.extend(kinds)
        if file:
            tests.append("instr(s.path,?)>0")
            params.append(file)
        if contains:
            tests.append(
                "instr(f.name||' '||f.target||' '||f.scope||' '||f.detail||' '||coalesce(f.controls,''),?)>0"
            )
            params.append(contains)
        rows = self.facts(" AND ".join(tests), params, limit + 1, offset)
        sv_semantics.enrich(self, rows[:limit])
        return {"items": rows[:limit], "next_offset": offset + limit if len(rows) > limit else None}

    def origin(self, module):
        defs = self.facts(
            "f.kind IN ('module','interface','package','class') AND f.name=?", [module], 6
        )
        q = collections.deque(r["file"] for r in defs)
        seen, links, hints = set(), [], []
        while q and len(seen) < 12 and len(links) < 18 and len(hints) < 18:
            path = q.popleft()
            if path in seen:
                continue
            seen.add(path)
            for row in self.db.execute("SELECT * FROM listing WHERE child=? LIMIT 8", (path,)):
                links.append(dict(row))
                q.append(row["parent"])
            matches = self.facts("f.kind='script_file' AND f.name=?", [Path(path).name], 8)
            for m in matches:
                hints.append(dict(m, match_basename_for=path))
        return {
            "definitions": defs,
            "filelists": links[:18],
            "script_sites": hints[:18],
            "meaning": "Filelist paths are resolved. Script matches are basename hints, not proven generation or execution.",
            "possibly_more": bool(q) or len(defs) >= 6 or len(links) >= 8 or len(hints) >= 8,
        }

    def hierarchy(self, module, depth=2, limit=20, parents=False, grouped=False):
        out, q, seen, notes = [], collections.deque([(module, 0)]), set(), set()
        while q and len(out) < limit:
            unit, d = q.popleft()
            if unit in seen or d >= depth:
                continue
            seen.add(unit)
            definitions = self.facts("f.kind IN ('module','interface') AND f.name=?", [unit], 2)
            if not definitions:
                notes.add("No definition found for " + unit)
            if any(r["tier"] == "units" for r in definitions):
                notes.add(
                    "Units-only source for " + unit + ". Add --structure <file> to see instances."
                )
            if grouped:
                sql = (
                    "SELECT min(exemplar),sum(sites) FROM repeat_sites WHERE "
                    + ("child=? GROUP BY parent" if parents else "parent=? GROUP BY child")
                    + " ORDER BY sum(sites) DESC, min(exemplar) LIMIT ?"
                )
                rows = []
                for exemplar, count in self.db.execute(sql, (unit, limit + 1 - len(out))):
                    for row in self.facts("f.id=?", [exemplar], 1):
                        rows.append(dict(row, source_sites=count))
            else:
                rows = self.facts(
                    "f.kind='instance' AND f." + ("target" if parents else "scope") + "=?",
                    [unit],
                    limit + 1 - len(out),
                )
            for r in rows:
                child = r["scope" if parents else "target"]
                out.append(dict(r, level=d + 1))
                q.append((child, d + 1))
        return {
            "root": module,
            "direction": "parents" if parents else "children",
            "edges": out[:limit],
            "possibly_more": len(out) >= limit,
            "notes": sorted(notes),
            "meaning": "Definitions visited once. source_sites counts textual instances by type, before generate expansion.",
        }

    def snippet(self, file, line, context=3, also=None, _capture=None):
        import os
        from source_search import _path_stat, _check

        if type(line) is not int or line < 1 or type(context) is not int or not 0 <= context <= 512:
            raise ValueError("Expected a positive line and context in 0..512")
        row = self.db.execute("SELECT * FROM src WHERE path=?", (file,)).fetchone()
        if not row or Path(file).anchor or ".." in Path(file).parts:
            raise ValueError("Path is not in the source index")
        p = self.root / file
        before = _path_stat(p, self.root)
        _check(before, row)
        if also is not None:
            from source_windows import combine

            result = combine(self, file, line, context, also, row["lines"], row["lang"])
            _check(_path_stat(p, self.root), row, before)
            return result
        low, high = max(1, line - context), min(row["lines"], line + context)
        if low > high:
            return dict(
                file=file, text="", start_line=None, end_line=None, truncated=True, clipped_lines=0
            )
        start = self.db.execute(
            "SELECT line,pos FROM loc WHERE fid=? AND line<=? ORDER BY line DESC LIMIT 1",
            (row["id"], low),
        ).fetchone()
        first, pos = start if start else (1, 0)
        if not (1 <= first <= low and 0 <= pos < row["size"]):
            raise ValueError("Invalid source offset. Refresh the index.")
        # A huge physical line may span multiple blocks. Skip directly to the
        # next known line where possible, otherwise discard its tail in chunks.
        offsets = dict(
            self.db.execute(
                "SELECT line,pos FROM loc WHERE fid=? AND line BETWEEN ? AND ?",
                (row["id"], low, high),
            )
        )

        def cost(value):
            return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))

        # A quoted line's two quote bytes also account for the escaped newline.
        budget = 11000 - cost(file) - cost(NOTE) - 180
        rows = {}
        with p.open("rb") as f:
            _check(os.fstat(f.fileno()), row, before)
            f.seek(pos)
            for number in range(first, high + 1):
                prefix = f.readline(1800)
                if not prefix:
                    raise ValueError("Unexpected EOF. Refresh the index.")
                more = not prefix.endswith(b"\n") and f.tell() < row["size"]
                if number >= low:
                    raw = prefix.decode("utf-8-sig" if number == 1 else "utf-8", "replace").rstrip()
                    rendered = "%d  %s" % (number, raw[:400])
                    rows[number] = rendered, cost(rendered), more or len(raw) > 400
                if more and number < high:
                    if number + 1 in offsets:
                        f.seek(offsets[number + 1])
                    else:
                        while True:
                            tail = f.readline(64 * 1024)
                            if not tail or tail.endswith(b"\n"):
                                break
            _check(os.fstat(f.fileno()), row, before)
        _check(_path_stat(p, self.root), row, before)
        if _capture is not None:
            _capture.update(rows)
            return
        # Keep the requested line first, then grow a contiguous interval on
        # both sides. Never jump over a long line to fit a shorter one.
        left = right = min(line, high)
        budget -= rows[left][1]
        while True:
            previous = left, right
            if left > low and rows[left - 1][1] <= budget:
                left -= 1
                budget -= rows[left][1]
            if right < high and rows[right + 1][1] <= budget:
                right += 1
                budget -= rows[right][1]
            if previous == (left, right):
                break
        clipped = sum(rows[n][2] for n in range(left, right + 1))
        result = dict(
            file=file,
            text="\n".join(rows[n][0] for n in range(left, right + 1)),
            start_line=left,
            end_line=right,
            clipped_lines=clipped,
            truncated=bool(clipped or left > low or right < high or line > high),
        )

        if row["lang"] == "sv":
            from source_windows import add_width_hint

            add_width_hint(result, rows, range(left, right + 1))
        return result

    def _check_module(self, m, notes, definition_paths):
        defs = self.facts("f.kind IN ('module','interface','program') AND f.name=?", [m], 2)
        definition_paths.update((r["file"], None) for r in defs)
        if not defs:
            notes.add("No definition found for " + m)
            return "missing", False
        full = all(r["tier"] == "full" for r in defs)
        if not full:
            notes.add(
                "No full connectivity for "
                + m
                + ". Reindex with --detail <relative-file> for the module and its connected modules."
            )
        if len(defs) > 1:
            notes.add("Multiple definitions of " + m)
            return "multiple", full
        return "unique", full

    def _drivers(self, m, s, readers, limit, probe_clips=False):
        if readers:
            # Check the whole local scope before capping the matches.
            # A clipped RHS or guard may hide the requested name entirely.
            extra = (
                " OR substr(f.detail,-3)='...' OR instr(f.controls,'...\"')>0"
                if probe_clips
                else ""
            )
            drivers = self.facts(
                "f.scope=? AND f.kind='driver' AND "
                "((instr(f.detail,?)>0 AND has_net(f.detail,?)) OR (f.controls IS NOT NULL "
                "AND instr(f.controls,?)>0 AND uses_control(f.controls,?))" + extra + ")",
                [m, s, s, s, s],
                limit + 1,
            )
        else:
            drivers = self.facts("f.scope=? AND f.kind='driver' AND f.name=?", [m, s], limit + 1)
        return drivers

    def _opposite_fanout(self, m, s, readers, direction):
        """Skip the per-site joins only for a complete, entirely opposite fanout."""
        if not self.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='wire_groups'"
        ).fetchone():
            return False
        groups = self.db.execute(
            "SELECT child,formal,hits FROM wire_groups WHERE scope=? AND net=? LIMIT 17", (m, s)
        ).fetchall()
        if not groups or len(groups) > 16:
            return False
        opposite = {"output" if readers else "input"}
        if not all(direction(child, formal) == opposite for child, formal, _ in groups):
            return False
        # Even one unsummarized site could be the only driver. Read the live
        # port directions above, since a child file may have changed alone.
        total = self.db.execute(
            "SELECT count(*) FROM wiring WHERE scope=? AND net=?", (m, s)
        ).fetchone()[0]
        return total == sum(hits for _, _, hits in groups)

    def _child_ports(self, m, s, readers, limit, notes, direction):
        """Follow local nets to child formals, retaining the actual instance."""
        if self.db.execute(
            "SELECT 1 FROM wiring WHERE scope=? AND net='*' LIMIT 1", (m,)
        ).fetchone():
            notes.add("Wildcard ports in " + m + " need manual review")
        if self._opposite_fanout(m, s, readers, direction):
            return
        refs = self.facts(
            "f.id IN (SELECT w.site FROM wiring w JOIN fact b ON b.id=w.site "
            "JOIN fact i ON i.id=b.owner WHERE w.scope=? AND w.net=? AND "
            "(EXISTS (SELECT 1 FROM fact p WHERE p.scope=i.target AND p.kind='port' "
            "AND p.name=b.target AND p.target IN (?,'ref','inout')) OR NOT EXISTS "
            "(SELECT 1 FROM fact p WHERE p.scope=i.target AND p.kind='port' AND p.name=b.target)) "
            "LIMIT ?)",
            [m, s, "input" if readers else "output", limit + 1],
            limit + 1,
            numbered=True,
        )
        if len(refs) > limit:
            notes.add("Further bindings omitted in " + m)
        for b in refs:
            port = b["target"]
            if port.startswith("#"):
                notes.add("Positional port at %s:%s" % (b["file"], b["line"]))
                continue
            owner = b.pop("owner")
            b.pop("seq")
            for inst in self.facts("f.id=? AND f.kind='instance'", [owner], 1):
                child = inst["target"]
                dirs = direction(child, port)
                if dirs and not dirs.intersection(
                    {"inout", "ref", "input" if readers else "output"}
                ):
                    continue
                if not dirs:
                    notes.add("Unknown port direction for " + child + "." + port)
                yield b, inst, owner, dirs

    def _parent_ports(self, m, s, stack, notes):
        """Only return through the entered instance if the traversal started above it."""
        if stack:
            sites = self.facts("f.id=? AND f.kind='instance'", [stack[-1][-1]], 1, numbered=True)
        else:
            sites = self.facts(
                "f.kind='instance' AND f.target=? AND EXISTS (SELECT 1 FROM "
                "fact b WHERE b.owner=f.id AND b.kind='bind' AND b.target=?)",
                [m, s],
                101,
                numbered=True,
            )
        if len(sites) > 100:
            notes.add("Only first 100 parent sites examined for " + m)
        for inst in sites[:100]:
            parent = inst["scope"]
            for b in self.facts("f.kind='bind' AND f.owner=? AND f.target=?", [inst["seq"], s], 8):
                yield b, inst, parent

    def signal(
        self,
        module,
        signal,
        depth=3,
        limit=22,
        readers=False,
        to_signal=None,
        to_module=None,
        _definition_paths=None,
    ):
        """Walk source assignments and cross named ports in both directions."""
        if not IDENT.fullmatch(signal):
            raise ValueError("Use a local base identifier, without an index or hierarchy")
        walk = _SignalWalk(self, depth, limit, readers)
        if to_signal is not None or to_module is not None:
            from signal_path import find_path

            result = find_path(walk, module, signal, to_module, to_signal)
        else:
            result = walk.run(module, signal)
        if _definition_paths is not None:
            _definition_paths.update(walk.definition_paths)
        return result

    def query(self, tool, kwargs):
        self.check_ready()
        definition_paths = {}
        if tool == "signal":
            kwargs = dict(kwargs, _definition_paths=definition_paths)
        if tool == "overview" and kwargs:
            from outlines import view

            result = view(self, **kwargs)
        elif tool == "debug_start":
            from debug_start import investigate

            result = investigate(self, **kwargs)
        elif tool == "cycle_trace":
            from cycles import trace

            result = trace(self, **kwargs)
        elif tool == "fault_trace":
            from faults import trace

            result = trace(self, **kwargs)
        elif tool == "search_file":
            from source_search import search

            result = search(self, **kwargs)
        elif tool == "uvm" and ("test" in kwargs or "view" in kwargs):
            from uvm_views import view

            if not {"test", "view"}.issubset(kwargs) or set(kwargs) - {"view", "test", "limit"}:
                raise ValueError("Supply test, view and optional limit only")
            result = view(self, **kwargs)
        elif tool in ("uvm", "scripts"):
            result = self.find(category=tool, **kwargs)
        else:
            result = {
                "signal": self.signal,
                "hierarchy": self.hierarchy,
                "find": self.find,
                "origin": self.origin,
                "snippet": self.snippet,
                "overview": self.overview,
                "project_files": self.project_files,
            }[tool](**kwargs)
        from freshness import evidence

        if tool in ("snippet", "debug_start"):
            from cycles import hint
            from faults import hint as fault_hint

            try:
                candidate = hint(self, tool, kwargs, result)
            except (OSError, ValueError):
                # A secondary source check cannot invalidate the primary excerpt.
                candidate = None
            if candidate:
                field = "cycle_context" if candidate.get("outside_excerpt") else "cycle_hint"
                result[field] = candidate
            try:
                fault = fault_hint(self, tool, kwargs, result)
            except (OSError, ValueError):
                fault = None
            if fault:
                result["fault_hint"] = fault
                if tool == "debug_start" and not (result["signals"] or result["evidence"]):
                    result["next"] = (
                        "Inspect the sampled status writes with fault_trace and check the "
                        "first failing observation. No direct symptom matches were found."
                    )
        if tool == "find" and kwargs.get("kind") == "config_define":
            result["freshness"] = {
                "status": "unchecked",
                "checked": 0,
                "scope": "Indexed filelist options. Refresh after editing the filelist.",
            }
        else:
            if tool in ("overview", "find"):
                for item in result.get("items", ()):
                    for candidate in item.get("candidates", ()):
                        if candidate["kind"] != "config_define":
                            definition_paths[candidate["file"]] = None
            result["freshness"] = evidence(self, tool, kwargs, result, definition_paths)
        if result["freshness"]["status"] == "stale":
            result.pop("width_hint", None)
            result.pop("final_checks", None)
            result.pop("cycle_hint", None)
            result.pop("cycle_context", None)
            result.pop("fault_hint", None)
            if tool == "cycle_trace":
                result.update(steps=[], checks=[], status="stale")
            if tool == "fault_trace":
                result.update(routes=[], evidence=[], status="stale", partial=True)
                result.pop("destination", None)
                result.pop("write_lines", None)
            result["next"] = (
                "Source metadata changed. Rebuild or refresh the index before relying on this answer."
            )
        result["caution"] = NOTE
        return result


_LITERAL = re.compile(
    r"(?:[0-9][0-9_]*|(?:[0-9][0-9_]*\s*)?'\s*[sS]?[bBoOhHdD]\s*[0-9a-fA-FxXzZ_?]+|'[01xXzZ])"
)


class _SignalWalk:
    """Query-local limits and caches. No definition or port survives a refresh."""

    def __init__(self, reader, depth, limit, readers):
        self.r, self.depth, self.limit, self.readers = reader, depth, limit, readers
        self.queue = collections.deque()
        self.notes, self.steps = set(), []
        self.modules, self.directions = {}, {}
        self.definition_paths = {}
        self.stops, self.branches = set(), {}
        self.wide_index = self.r.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='index' AND name='ix_wide_actual'"
        ).fetchone()

    def _active(self, row, inst=None):
        """Use the same filelist state as find(), keeping unknown arms visible."""
        states = set()
        for site in (row, inst) if inst else (row,):
            key = site["file"], site["line"]
            if key not in self.branches:
                item = dict(kind=site["kind"], file=key[0], line=key[1])
                sv_semantics.enrich(self.r, [item])
                self.branches[key] = item.get("config_state")
            states.add(self.branches[key])
        if "disabled" in states:
            self.stops.add("disabled_branch")
            self.notes.add("Skipped disabled preprocessor branches per indexed configuration.")
            return False
        if "unknown" in states:
            row["config_state"] = "unknown"
            self.notes.add("Conditional source has unresolved defines. Verify the active branch.")
        elif "enabled" in states:
            row["config_state"] = "enabled"
        return True

    def _drivers(self, m, s, limit):
        # Probe inside the scoped search. Once disclosed, the walk can use
        # ordinary exact lookups for all remaining nodes.
        if "clipped_expression" in self.stops:
            return self.r._drivers(m, s, self.readers, limit)
        rows = self.r._drivers(m, s, self.readers, limit, probe_clips=self.readers)
        matches = []
        for row in rows:
            exprs = [row.get("detail", "")] + [v for _, v in row.get("controls", ())]
            if any(expr.endswith("...") for expr in exprs):
                if "clipped_expression" not in self.stops:
                    self.stops.add("clipped_expression")
                    self.notes.add(
                        "Driver at %s:%d has a clipped RHS or guard. Check search_file for omissions."
                        % (row["file"][-100:], row["line"])
                    )
                if self.readers:
                    # A probe must never become a fabricated edge or crowd out
                    # a real match. Retry once only when the page filled up.
                    if len(rows) > limit:
                        return self.r._drivers(m, s, True, limit)
                    if not any(s in identifiers(expr) for expr in exprs):
                        continue
            matches.append(row)
        return matches

    def _fan_in(self, expr, cap, depth):
        refs = names(expr)
        if len(refs) > cap and depth + 1 < self.depth:
            self.stops.add("fan_in_limit")
            self.notes.add("Only the first %d names in an expression were followed." % cap)
        return refs[:cap]

    def _module(self, name):
        if name not in self.modules:
            self.modules[name] = self.r._check_module(name, self.notes, self.definition_paths)
            if self.wide_index:
                # With no ANALYZE statistics SQLite can prefer ix_scope,
                # scanning every binding in a generated million-site module.
                wide = self.r.db.execute(
                    "SELECT s.path, f.first FROM fact AS f INDEXED BY ix_wide_actual "
                    "JOIN src s ON s.id=f.fid WHERE f.scope=? AND f.kind='bind' "
                    "AND length(f.detail)=500 LIMIT 1", (name,)
                ).fetchone()
                if wide:
                    self.stops.add("clipped_binding")
                    self.notes.add(
                        "Port expression at %s:%d reached the 500-character limit. "
                        "Check the original connection." % (wide[0][-100:], wide[1])
                    )
            else:
                self.notes.add("Refresh this older index to detect clipped port expressions.")
        return self.modules[name]

    def _direction(self, m, n):
        if (m, n) not in self.directions:
            # A direction used only to exclude a high fanout must still
            # contribute its source path to the freshness check.
            self._module(m)
            self.directions[m, n] = {
                r[0]
                for r in self.r.db.execute(
                    "SELECT DISTINCT target FROM fact WHERE scope=? AND kind='port' AND name=?",
                    (m, n),
                )
            }
        return self.directions[m, n]

    def _next(self, m, s, d, stack):
        if d + 1 >= self.depth:
            return
        if len(self.queue) < 128:
            self.queue.append((m, s, d + 1, stack))
        else:
            self.notes.add("Traversal queue limited")

    def _record(self, row, point, inst=None, dirs=None):
        m, s, d, stack = point
        definition, _ = self._module(m)
        basis = {"definition": definition}
        row.update(at=m + "." + s, hop=d + 1, basis=basis)
        self.steps.append(row)
        # LHS for assignments, child formal for bindings. The root is a type,
        # since no testbench instance path can be inferred from a type query.
        name = row["name"]
        simple = definition == "unique"
        if inst:
            peer = row.get("child") or row["parent"]
            basis["peer_definition"] = self._module(peer)[0]
            basis["direction"] = ("unknown", "known", "conflicting")[min(2, len(dirs))]
            context = inst.get("detail", "")
            row.update(port_direction=sorted(dirs), instance_context=context)
            if "parent" in row:
                stack = stack[:-1]
            # Suppress generated, array, escaped or ambiguous instance paths.
            simple = (
                simple
                and basis["peer_definition"] == "unique"
                and len(dirs) == 1
                and (not context or (context.startswith("#(") and context.endswith(")")))
                and IDENT.fullmatch(inst["name"]) is not None
            )
            stack += ((inst["scope"], inst["name"], simple, None),)
            name = row["target"]
        if simple and all(f[2] for f in stack) and IDENT.fullmatch(name):
            path = ".".join([f[1] for f in stack] + [name])
            if len(path) <= 512:
                row.update(wave_root=stack[0][0] if stack else m, wave_path=path)
        return simple

    def _visit(self, point):
        m, s, d, stack = point
        self._module(m)
        drivers = self._drivers(m, s, self.limit)
        if len(drivers) > self.limit:
            self.stops.add("limit")
            self.notes.add("Source walk capped; narrow the query")
        for row in drivers:
            if not self._active(row):
                continue
            controls, clock = [], []
            for kind, value in row.pop("controls", ()):
                (clock if kind == "event" else controls).append(value)
            row.update(
                conditions=controls[:8], clock_events=clock, path=".".join(f[1] for f in stack)
            )
            self._record(row, point)
            if len(self.steps) >= self.limit:
                return
            if self.readers:
                self._next(m, row["name"], d, stack)
            elif not clock and row.get("target") not in ("always_ff", "initial"):
                for sig in self._fan_in(row.get("detail", ""), 8, d):
                    if sig != s:
                        self._next(m, sig, d, stack)

        for b, inst, owner, dirs in self.r._child_ports(
            m, s, self.readers, self.limit, self.notes, self._direction
        ):
            if not self._active(b, inst):
                continue
            b["child"] = inst["target"]
            simple = self._record(b, point, inst, dirs)
            if dirs:
                frame = (m, inst["name"], simple, owner)
                self._next(b["child"], b["target"], d, stack + (frame,))
            if len(self.steps) >= self.limit:
                return

        dirs = self._direction(m, s)
        if dirs.intersection({"inout", "ref", "output" if self.readers else "input"}):
            for b, inst, parent in self.r._parent_ports(m, s, stack, self.notes):
                if not self._active(b, inst):
                    continue
                b["parent"] = parent
                self._record(b, point, inst, dirs)
                for sig in self._fan_in(re.sub(r"\[[^]]*\]", "", b.get("detail", "")), 6, d):
                    self._next(parent, sig, d, stack[:-1])
                if len(self.steps) >= self.limit:
                    return

    def _status(self, module, signal):
        definition, full = self._module(module)
        if definition == "missing":
            return "missing_module"
        if definition == "multiple":
            return "ambiguous_module"
        if not full:
            return "needs_full"
        if not self.steps:
            if self._direction(module, signal):
                return "port_only"
            return "no_readers" if self.readers else "no_drivers"
        first = [r for r in self.steps if r["hop"] == 1]
        if all(r["basis"].get("direction") in ("unknown", "conflicting") for r in first):
            return "unknown_direction"
        # A lone, unconditional literal at the seed. Never fold arbitrary SV.
        if not self.readers and len(first) == 1 and not self.notes:
            row = first[0]
            if (
                row["kind"] == "driver"
                and row["target"] == "assign"
                and not row["conditions"]
                or "parent" in row
                and row["port_direction"] == ["input"]
            ) and _LITERAL.fullmatch(row.get("detail", "")):
                return "constant"
        return "ok"

    def run(self, module, signal):
        self.queue.append((module, signal, 0, ()))
        seen = set()
        while self.queue and len(self.steps) < self.limit and len(seen) < 48:
            point = self.queue.popleft()
            m, s, d, stack = point
            key = (m, s, stack)
            if key in seen:
                continue
            seen.add(key)
            self._visit(point)
        if len(self.steps) >= self.limit or len(seen) >= 48:
            self.notes.add("Source walk capped; narrow the query")
            self.stops.add("limit")
        if any(n.startswith(("Further bindings", "Only first 100 parent sites",
                             "Traversal queue limited")) for n in self.notes):
            self.stops.add("limit")
        return {
            "direction": "readers" if self.readers else "drivers",
            "status": self._status(module, signal),
            "steps": self.steps,
            "notes": sorted(self.notes),
            "truncated": bool(self.stops - {"disabled_branch"}),
            "depth": self.depth,
            "boundary": "Status describes the seed in indexed sources. Named ports, base signals, no bit resolution. Upstream stops at explicit clock edges and always_ff. Absence is inconclusive. wave_path is an LHS or child formal relative to a wave_root type. Verify actual hierarchy and indices.",
        }
