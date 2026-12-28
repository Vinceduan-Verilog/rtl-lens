"""Disk-backed, per-file index. Source files are never executed or changed."""

import collections
from contextlib import closing
import hashlib
import json
from fnmatch import fnmatchcase
from functools import lru_cache
import os
import re
import shlex
import sqlite3
import sys
import time
from pathlib import Path

import lex_sv
import script_scan
import stream_sv
import sv_semantics
from input_paths import lang_of, validate_input_dirs

SKIP = {
    ".git",
    ".svn",
    ".hg",
    ".venv",
    "node_modules",
    "__pycache__",
    ".hdl-kgraph",
    "simv.daidir",
    "csrc",
    "INCA_libs",
    "xcelium.d",
    "work.lib++",
}
SCHEMA = "7"
# Restrict the index to the two capability probes. A general (lang, tier)
# index can make SQLite sort every HDL path before returning the first page.
_CAPABILITY_INDEX = (
    "CREATE INDEX IF NOT EXISTS ix_src_capabilities ON src(lang,tier) "
    "WHERE lang IN ('ruby','perl') OR tier IN ('units','map')"
)
_WIRE_GROUPS = (
    # Old schema-7 writers did not distinguish exactly 500 from truncated
    # actuals. Index only these exceptional sites, including existing rows.
    "CREATE INDEX IF NOT EXISTS ix_wide_actual ON fact(scope) "
    "WHERE kind='bind' AND length(detail)=500",
    "CREATE TABLE IF NOT EXISTS wire_groups(fid INTEGER, scope TEXT, net TEXT, "
    "child TEXT, formal TEXT, hits INTEGER)",
    "CREATE INDEX IF NOT EXISTS ix_wire_net ON wire_groups(scope,net)",
    "CREATE INDEX IF NOT EXISTS ix_wire_file ON wire_groups(fid)",
    "CREATE TRIGGER IF NOT EXISTS wire_drop AFTER DELETE ON src "
    "BEGIN DELETE FROM wire_groups WHERE fid=OLD.id; END",
)
HEADER_INDEX = """CREATE INDEX IF NOT EXISTS ix_header_outline ON fact(fid,first)
    WHERE kind IN ('module','interface','program','package','class','method','script_def','define',
                   'typedef','enum_member','parameter','localparam','include','type_ref','macro_ref','undef','ifdef','ifndef','elsif','else','endif','undefineall','dynamic_include')"""
TABLES = (
    """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS src(id INTEGER PRIMARY KEY, path TEXT UNIQUE, lang TEXT,
                                mtime INTEGER, size INTEGER, lines INTEGER, digest TEXT, tier TEXT);
CREATE TABLE IF NOT EXISTS loc(fid INTEGER, line INTEGER, pos INTEGER, PRIMARY KEY(fid,line)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS diagnostics(fid INTEGER, reason TEXT);
CREATE INDEX IF NOT EXISTS ix_diagnostics ON diagnostics(fid);
CREATE TABLE IF NOT EXISTS fact(id INTEGER PRIMARY KEY, fid INTEGER, kind TEXT, scope TEXT, name TEXT,
                                target TEXT, detail TEXT, first INTEGER, last INTEGER, owner INTEGER, controls TEXT);
CREATE TABLE IF NOT EXISTS wiring(scope TEXT, net TEXT, site INTEGER, PRIMARY KEY(scope,net,site)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_site ON wiring(site);
CREATE INDEX IF NOT EXISTS ix_formal ON fact(owner,target) WHERE kind='bind';
CREATE INDEX IF NOT EXISTS ix_headers ON fact(fid,name) WHERE kind='include';
CREATE INDEX IF NOT EXISTS ix_file ON fact(fid);
CREATE INDEX IF NOT EXISTS ix_outline ON fact(fid,first)
    WHERE kind IN ('module','interface','program','package','class','method','script_def','define');
"""
    + HEADER_INDEX
    + """;
CREATE INDEX IF NOT EXISTS ix_name ON fact(name,kind);
CREATE INDEX IF NOT EXISTS ix_scope ON fact(scope,kind,name);
CREATE INDEX IF NOT EXISTS ix_inst ON fact(target) WHERE kind='instance';
CREATE INDEX IF NOT EXISTS ix_special ON fact(kind) WHERE kind NOT IN ('bind','driver','guard','port');
CREATE TABLE IF NOT EXISTS issue(path TEXT, reason TEXT);
CREATE TABLE IF NOT EXISTS listing(child TEXT, parent TEXT, line INTEGER);
CREATE INDEX IF NOT EXISTS ix_list ON listing(child);
CREATE TABLE IF NOT EXISTS repeat_sites(fid INTEGER, parent TEXT, child TEXT, exemplar INTEGER, sites INTEGER);
CREATE INDEX IF NOT EXISTS ix_parent ON repeat_sites(parent);
CREATE INDEX IF NOT EXISTS ix_child ON repeat_sites(child);
CREATE INDEX IF NOT EXISTS ix_sites_file ON repeat_sites(fid);
"""
    + ";\n".join(_WIRE_GROUPS) + ";\n"
)


def contained(path, root):
    try:
        return path.resolve().relative_to(root)
    except (ValueError, OSError, RuntimeError):
        return None


def emit(text, lang, warn=None):
    if lang != "sv":
        yield from script_scan.extract(text, lang)
        return
    yield from stream_sv.small_file(text, warn)


def drop_source(db, fid):
    db.execute("DELETE FROM repeat_sites WHERE fid=?", (fid,))
    db.execute("DELETE FROM loc WHERE fid=?", (fid,))
    db.execute("DELETE FROM diagnostics WHERE fid=?", (fid,))
    db.execute(
        "DELETE FROM wiring WHERE site IN (SELECT id FROM fact WHERE fid=? AND kind='bind')", (fid,)
    )
    db.execute("DELETE FROM fact WHERE fid=?", (fid,))
    db.execute("DELETE FROM src WHERE id=?", (fid,))


@lru_cache(maxsize=4096)
def encode_controls(seq):
    return json.dumps(seq, ensure_ascii=False, separators=(",", ":"))


def write_facts(db, fid, source):
    # Link each binding to its specific instance, each guard to the actual assignment.
    # Flush in small batches so even a very broad port list has bounded insert buffers.
    serial = db.execute("SELECT coalesce(max(id),0) FROM fact").fetchone()[0]
    parent = None
    child = None
    fanout = {}
    rows, wires, guards, groups = [], [], [], {}

    def flush():
        db.executemany("INSERT INTO fact VALUES(?,?,?,?,?,?,?,?,?,?,?)", rows)
        if groups:
            db.executemany(
                "INSERT INTO repeat_sites VALUES(?,?,?,?,?)",
                ((fid, key[0], key[1], rep[0], rep[1]) for key, rep in groups.items()),
            )
            groups.clear()
        if wires:
            db.executemany("INSERT INTO wiring VALUES(?,?,?)", wires)
            wires.clear()
        rows.clear()

    branches = None
    for k, s, n, t, d, a, b in source:
        if k in sv_semantics.EVENTS:
            if branches is None:
                branches = sv_semantics.Branches(db, fid)
            branches.record(k, n, a)
        if k == "guard":
            guards.append((t, d))
            continue
        if guards:
            rows[-1][-1] = encode_controls(tuple(guards))
            guards.clear()
        if len(rows) >= 2048:
            flush()
        serial += 1
        if k == "instance":
            parent = serial
            child = t[:256]
            groups.setdefault((s[:256], t[:256]), [serial, 0])[1] += 1
        if k == "bind":
            if len(d) > 500:
                d = d[:497] + "..."
            nets = set(lex_sv.identifiers(d)) if t != "*" else {"*"}
            for net in nets:
                wires.append((s[:256], net, serial))
                # A bounded accelerator for repeated formals. Rare and late
                # groups may be omitted. Readers always check the total.
                key = (s[:256], net, child, t[:256])
                if child and (len(fanout) < 4096 or key in fanout):
                    fanout[key] = fanout.get(key, 0) + 1
        rows.append(
            [
                serial,
                fid,
                k,
                s[:256],
                n[:256],
                t[:256],
                d[:500],
                a,
                b,
                parent if k == "bind" else None,
                None,
            ]
        )
    if guards:
        rows[-1][-1] = encode_controls(tuple(guards))
    flush()
    if fanout:
        db.executemany(
            "INSERT INTO wire_groups VALUES(?,?,?,?,?,?)",
            ((fid, *key, count) for key, count in fanout.items() if count >= 64),
        )


_INPUT_OPTIONS = {"-f", "-F", "-v", "-I", "-D", "-y"}
# These simulator options take one value that is not a compiler input.
_VALUE_OPTIONS = {
    "-timescale",
    "--timescale",
    "-override_timescale",
    "-o",
    "-l",
    "-log",
    "-logfile",
    "-top",
    "--top-module",
    "-s",
    "-work",
    "-L",
    "-Mdir",
    "--Mdir",
    "-xmlibdirname",
    "-ntb_opts",
    "-uvmhome",
    "-access",
    "-j",
}
_SWITCHES = {
    "-sverilog",
    "-sv",
    "-full64",
    "-64bit",
    "-q",
    "-quiet",
    "-v2001",
    "-kdb",
    "+v2k",
    "-compile",
    "-elaborate",
    "-R",
    "+acc",
    "+nospecify",
}
_PLUS_OPTIONS = {"+incdir+": "-I", "+define+": "-D"}


def _filelist_statements(raw, warn):
    """Join split tokens, preserving physical line numbers for separate operands."""
    parts = []
    start = 0
    continued = False
    for number, physical in enumerate(raw.splitlines(), 1):
        line = re.split(r"(?:^|\s)//", physical, 1)[0].strip()
        if not line or line.startswith("#"):
            continue
        if parts and physical[0].isspace() and not parts[-1].endswith("+"):
            yield start, "".join(parts), True
            parts.clear()
        if not parts:
            start = number
        continued = line.endswith("\\")
        if continued:
            line = line[:-1]
            # A trailing '+' explicitly expects another directory or define.
            if line.rstrip().endswith("+"):
                line = line.rstrip()
        parts.append(line)
        if (
            continued
            and line
            and not line[-1].isspace()
            and line not in _INPUT_OPTIONS
            and line not in _VALUE_OPTIONS
        ):
            continue
        yield start, "".join(parts), continued
        parts.clear()
    if continued:
        warn(start, "dangling line continuation")
        if parts:
            yield start, "".join(parts), False


def _filelist_tokens(raw, warn):
    extend = None
    for start, statement, continued in _filelist_statements(raw, warn):
        prefix, extend = extend, None
        if "$(" in statement or "\x60" in statement:
            warn(start, "shell expression skipped")
            continue
        try:
            words = shlex.split(statement, comments=True)
        except ValueError:
            warn(start, "invalid quoting")
            continue
        if not words:
            continue
        # A spaced continuation of +incdir+a can start with +b. Keep a new
        # explicit option such as +define+FOO independent of the previous list.
        first = words[0]
        if (
            prefix
            and first.startswith("+")
            and first not in _SWITCHES
            and not first.startswith((*_PLUS_OPTIONS, "+libext+"))
        ):
            words[0] = prefix + first[1:]
        if continued:
            extend = next((p for p in _PLUS_OPTIONS if words[-1].startswith(p)), None)
        for word in words:
            yield start, word


def _filelist_entries(raw, warn):
    """Yield the line, input option and operand. Never execute a command line."""
    pending = None
    for number, word in _filelist_tokens(raw, warn):
        if pending:
            line, option = pending
            pending = None
            # Recover from a missing value without hiding another switch or source.
            new_option = word.startswith(("-", "+"))
            if option == "-access" and re.fullmatch(r"\+[rwc]+", word):
                continue
            source = lang_of(Path(word)) and not (option == "-D" and "=" in word)
            if word and not new_option and (option == "-v" or not source):
                if option in _INPUT_OPTIONS:
                    yield number, option, word
                continue
            warn(line, "missing argument for " + option)
            if not word:
                continue

        option, sep, value = word.partition("=")
        if word in _INPUT_OPTIONS or word in _VALUE_OPTIONS:
            pending = number, word
        elif word in _SWITCHES or word.startswith("-debug_access+"):
            continue
        elif sep and option in _VALUE_OPTIONS:
            if not value:
                warn(number, "missing argument for " + option)
        elif word.startswith(("-I", "-D", *_PLUS_OPTIONS)):
            prefix = word[:8] if word.startswith("+") else word[:2]
            values = [v for v in word[len(prefix) :].split("+") if v]
            if not values:
                warn(number, "missing argument for " + prefix)
            for value in values:
                yield number, _PLUS_OPTIONS.get(prefix, prefix), value
        elif word.startswith(("-", "+")):
            warn(number, "unmodeled flag: " + word)
        else:
            yield number, None, word
    if pending:
        warn(pending[0], "missing argument for " + pending[1])


def _record_extension(counts, path):
    # Includes can have arbitrary suffixes. Bound both extension length and
    # cardinality on mixed trees, without retaining unselected paths.
    ext = path.suffix.lower()
    if not ext:
        ext = "(none)"
    elif len(ext) > 20 or not ext[1:].isascii() or not ext[1:].isalnum():
        ext = "(other)"
    if len(counts) >= 24 and ext not in counts:
        ext = "(other)"
    counts[ext] += 1


class Sources:
    def __init__(self, db, root, args, progress=None):
        self.db, self.root, self.args = db, root, args
        self.progress = progress
        self.paths, self.inc, self.lists, self.defs = {}, [], set(), set()
        self.queue = collections.deque()
        self.issues = 0
        self.ignored_extensions = collections.Counter()
        self.indexed_extensions = collections.Counter()
        self.skipped_extensions = collections.Counter()

    def warn(self, path, why):
        self.issues += 1
        self.db.execute("INSERT INTO issue VALUES(?,?)", (str(path)[:500], str(why)[:400]))
        if self.issues <= 8:
            print("warning:", str(path)[:200], str(why)[:200], file=sys.stderr)

    def safe(self, p, directory=False):
        rel = contained(p, self.root)
        if rel is None:
            self.warn(p, "outside root or invalid symlink")
            return None
        actual = self.root / rel
        if not (actual.is_dir() if directory else actual.is_file()):
            self.warn(rel, "missing directory" if directory else "missing file")
            return None
        return actual

    def add(self, p, lang=None):
        p = self.safe(p)
        if p is None:
            return
        rel = p.relative_to(self.root).as_posix()
        lang = lang or lang_of(p)
        if not lang:
            self.warn(rel, "unsupported extension")
        elif rel not in self.paths:
            self.paths[rel] = lang
            self.queue.append(rel)
            if self.progress and len(self.paths) % 100 == 0:
                self.progress(discovered=len(self.paths))

    def scan(self, p, only_scripts=False):
        if p.is_file():
            self.add(p)
            return
        p = self.safe(p, True)
        if not p:
            return
        for base, dirs, files in os.walk(str(p), onerror=lambda e: self.warn(e.filename, e)):
            dirs[:] = sorted(d for d in dirs if d not in SKIP and d not in self.args.exclude)
            for f in sorted(files):
                x = Path(base) / f
                lang = lang_of(x)
                if lang and (not only_scripts or lang != "sv"):
                    self.add(x, lang)
                elif not lang:
                    _record_extension(self.ignored_extensions, x)

    def record(self, child, parent, ln):
        rel = contained(child, self.root)
        if rel is not None:
            self.db.execute(
                "INSERT INTO listing VALUES(?,?,?)",
                (rel.as_posix(), parent.relative_to(self.root).as_posix(), ln),
            )

    def filelist(self, p, depth=0):
        p = self.safe(p)
        if not p or p in self.lists:
            return
        if depth > 40 or p.stat().st_size > 32 * 1024**2:
            self.warn(p, "filelist exceeds depth or size budget")
            return
        self.lists.add(p)
        base = p.parent if self.args.paths == "list" else self.root
        raw = p.read_text("utf-8-sig", errors="replace")
        manifest = p.relative_to(self.root).as_posix()

        def warn(line, message):
            self.warn(f"{manifest}:{line}", message)

        for line, option, token in _filelist_entries(raw, warn):
            if option == "-D":
                name, _, value = token.partition("=")
                self.defs.add(name)
                if len(name) <= 256 and lex_sv.IDENT.fullmatch(name):
                    self.db.execute(
                        "INSERT INTO config_define VALUES(?,?,?,?)",
                        (name, value[:500], manifest, line),
                    )
                continue
            if option == "-y":
                warn(line, "library lookup not simulated; use --source to include explicitly")
                continue
            # Never log failed expansions or persist them in the listing table.
            nested = option in ("-f", "-F")
            try:
                path = (base / os.path.expandvars(token)).resolve(strict=True)
                path.relative_to(self.root)
                valid = (
                    path.is_dir()
                    if option == "-I"
                    else path.is_file() and (nested or lang_of(path))
                )
            except FileNotFoundError:
                # Unknown simulator flags often have opaque operands. Retain
                # explicit paths, variables and missing source diagnostics.
                if (
                    option is None
                    and not lang_of(Path(token))
                    and not any(char in token for char in "$%\\/")
                ):
                    continue
                valid = False
            except (OSError, ValueError, RuntimeError):
                valid = False
            if not valid:
                warn(line, "missing, unsupported or out-of-root filelist target")
                continue
            if option == "-I":
                self.inc.append(path)
                continue
            self.record(path, p, line)
            if nested:
                self.filelist(path, depth + 1)
            else:
                self.add(path)

    def includes(self, p, fid, tier):
        for (name,) in self.db.execute(
            "SELECT name FROM fact WHERE fid=? AND kind='include'", (fid,)
        ):
            # The quick pass only adds literal HDL header dependencies. Retain the
            # existing map/full rules for project-specific include suffixes.
            if tier == "units" and Path(name).suffix.lower() not in stream_sv.HEADERS:
                continue
            for d in [p.parent] + self.inc:
                dest = d / name
                rel = contained(dest, self.root)
                if rel is None or (tier == "units" and rel.suffix.lower() not in stream_sv.HEADERS):
                    continue
                if dest.is_file():
                    self.add(dest, "sv")
                    break
            else:
                self.warn(p, "unresolved include: " + name)


LEVEL = {"units": 0, "map": 1, "full": 2}


def index(args, profile=None, focus=None, progress=None, cancelled=None):
    root = Path(args.root).resolve(strict=True)
    if not root.is_dir() or (args.max_mib is not None and args.max_mib < 1) or args.checkpoint < 0:
        raise ValueError("Expected directory root, positive file size and nonnegative checkpoint")
    validate_input_dirs(root, args.scripts, args.incdir, args.filelist, args.source)
    dbpath = Path(args.db).resolve()
    if dbpath.suffix not in (".db", ".sqlite", ".sqlite3"):
        raise ValueError("Choose a new .db, .sqlite or .sqlite3 file")
    dbpath.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(str(dbpath))) as db:
        if cancelled:
            db.set_progress_handler(cancelled, 10000)
        return _build(db, dbpath, root, args, profile, focus, progress)


def _prepare_index(db, root, profile, focus):
    db.execute("PRAGMA cache_size=-32768")
    db.execute("PRAGMA temp_store=FILE")
    if db.execute("PRAGMA user_version").fetchone()[0] != 9021:
        if db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
            raise ValueError("Existing database is not an RTL Lens index")
        db.executescript("BEGIN IMMEDIATE;\n" + TABLES + "PRAGMA user_version=9021; COMMIT;")
    meta = dict(db.execute("SELECT * FROM meta"))
    if meta.get("root", str(root)) != str(root) or meta.get("schema", SCHEMA) != SCHEMA:
        raise ValueError("Root/schema differs. Use another index path.")
    if meta and meta.get("profile") != profile:
        raise ValueError(
            "This index belongs to a different project selection or mode. Choose a new database."
        )
    if focus and meta.get("state") != "ready":
        raise ValueError("Run index_refresh before selecting files.")
    sv_semantics.prepare(db)
    for statement in _WIRE_GROUPS:
        db.execute(statement)
    prior = db.execute("SELECT sql FROM sqlite_master WHERE name='ix_header_outline'").fetchone()
    if not prior or "macro_ref" not in prior[0]:
        db.execute("DROP INDEX IF EXISTS ix_header_outline")
        db.execute(HEADER_INDEX)
    # Schema 7 readers can continue to use existing databases. Only mark
    # sources actually parsed with support for parameter and process facts.
    db.execute("CREATE TABLE IF NOT EXISTS card_sources(fid INTEGER PRIMARY KEY)")
    # An old units entry may have no record of its included headers. Upgrade
    # those entries once on refresh without invalidating unrelated full RTL.
    db.execute("CREATE TABLE IF NOT EXISTS header_sources(fid INTEGER PRIMARY KEY)")
    db.execute(
        "CREATE TRIGGER IF NOT EXISTS header_drop AFTER DELETE ON src "
        "BEGIN DELETE FROM header_sources WHERE fid=OLD.id; END"
    )
    # Older schema 7 writers also delete and reinsert sources, reusing rowids.
    # Invalidate optional data even when such a writer performs the refresh.
    db.execute(
        "CREATE TRIGGER IF NOT EXISTS card_drop AFTER DELETE ON src "
        "BEGIN DELETE FROM card_sources WHERE fid=OLD.id; END"
    )
    db.execute(
        "CREATE TRIGGER IF NOT EXISTS summary_reset BEFORE INSERT ON meta "
        "WHEN NEW.k IN ('built_utc','focused_utc') BEGIN "
        "DELETE FROM meta WHERE k='unresolved_instances' OR (k='coverage' AND NEW.k='built_utc'); END"
    )
    # Rotate even for two builds in the same second. Older format-7 writers
    # publish these keys too, so they cannot silently reuse a cursor.
    db.execute(
        "CREATE TRIGGER IF NOT EXISTS search_generation AFTER INSERT ON meta "
        "WHEN NEW.k IN ('built_utc','focused_utc') BEGIN "
        "INSERT OR REPLACE INTO meta VALUES('search_generation',lower(hex(randomblob(16)))); END"
    )
    identity = [("root", str(root)), ("schema", SCHEMA)]
    if profile:
        identity.append(("profile", profile))
    return identity


def _discover_project(src, profile):
    db, root, args = src.db, src.root, src.args
    db.execute("DELETE FROM issue")
    db.execute("DELETE FROM listing")
    db.execute("DELETE FROM config_define")
    for entry in args.filelist:
        path = root / entry
        src.filelist(path)
        if path.resolve() not in src.lists:
            raise ValueError("Configured filelist is unavailable: " + str(entry))
    for entry in args.source or ([] if args.filelist else ["."]):
        src.scan(root / entry)
    for entry in args.scripts:
        src.scan(root / entry, only_scripts=True)
    src.inc.extend(root / d for d in args.incdir)
    src.inc = list(dict.fromkeys(filter(None, (src.safe(d, True) for d in src.inc))))
    if profile:
        db.execute(
            "CREATE TABLE IF NOT EXISTS manifests(path TEXT PRIMARY KEY, mtime INTEGER, size INTEGER)"
        )
        db.execute("DELETE FROM manifests")
        for path in src.lists:
            stat = path.stat()
            db.execute(
                "INSERT INTO manifests VALUES(?,?,?)",
                (path.relative_to(root).as_posix(), stat.st_mtime_ns, stat.st_size),
            )


def _discover_focus(src, focus):
    # Only existing HDL entries. No project walk or recursive include expansion.
    src.db.execute("BEGIN IMMEDIATE")
    for rel in focus:
        if not src.db.execute("SELECT 1 FROM src WHERE path=? AND lang='sv'", (rel,)).fetchone():
            raise ValueError("Target is outside the current HDL index.")
        src.add(src.root / rel, "sv")
        if rel not in src.paths:
            raise ValueError("Target missing or redirected. Run index_refresh.")
        src.db.execute("DELETE FROM issue WHERE path=?", (rel,))


def _matches(rel, patterns, matched):
    hit = False
    for pattern in patterns:
        if fnmatchcase(rel, pattern) or rel.startswith(pattern.rstrip("/") + "/"):
            matched.add(pattern)
            hit = True
    return hit


_Stored = collections.namedtuple("_Stored", "id mtime size digest lang tier")


def _fresh(src, path, stat, lang, tier, old):
    if not old or old.lang != lang or old.tier != tier or src.args.rebuild:
        return False
    if stat.st_size != old.size:
        return False
    if stat.st_mtime_ns == old.mtime and not src.args.verify:
        return True
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for part in iter(lambda: handle.read(1024**2), b""):
            hasher.update(part)
            if src.progress:
                src.progress(file_bytes=handle.tell())
    return old.digest == hasher.hexdigest()


def _extract_file(src, fid, path, size, lang, tier):
    def warn(message):
        src.db.execute("INSERT INTO diagnostics VALUES(?,?)", (fid, message))

    if lang == "sv" and (
        tier == "units" or size > 1024**2 or path.suffix.lower() in stream_sv.HEADERS
    ):
        stream = stream_sv.Blocks(path, warn, src.progress)
        write_facts(src.db, fid, stream_sv.extract(stream, tier))
        src.db.executemany(
            "INSERT INTO loc VALUES(?,?,?)", ((fid, line, pos) for line, pos in stream.offsets)
        )
        return stream.lines, stream.hash.hexdigest()

    data = path.read_bytes()
    if b"\0" in data[:4096]:
        raise stream_sv.InputTooLong("binary file")
    text = data.decode("utf-8-sig", errors="replace")
    if "\ufffd" in text:
        warn("invalid UTF-8 characters replaced")
    nlines = text.count("\n") + int(bool(text) and not text.endswith("\n"))
    source = emit(text, lang, warn)
    if tier == "map":
        source = (item for item in source if item[0] in stream_sv.KEEP or item[0] == "include")
    write_facts(src.db, fid, source)
    return nlines, hashlib.sha256(data).hexdigest()


def _store_file(src, rel, stat, tier, old):
    db, path, lang = src.db, src.root / rel, src.paths[rel]
    header_pass = lang == "sv" and (tier == "units" or path.suffix.lower() in stream_sv.HEADERS)
    if (
        _fresh(src, path, stat, lang, tier, old)
        and (
            lang != "sv" or db.execute("SELECT 1 FROM sv_sources WHERE fid=?", (old.id,)).fetchone()
        )
        and (
            not header_pass
            or db.execute("SELECT 1 FROM header_sources WHERE fid=?", (old.id,)).fetchone()
        )
    ):
        if old.mtime != stat.st_mtime_ns:
            db.execute("UPDATE src SET mtime=? WHERE id=?", (stat.st_mtime_ns, old.id))
        return old.id, True

    if old:
        drop_source(db, old.id)
    fid = db.execute(
        "INSERT INTO src VALUES(NULL,?,?,?,?,0,'',?)",
        (rel, lang, stat.st_mtime_ns, stat.st_size, tier),
    ).lastrowid
    nlines, digest = _extract_file(src, fid, path, stat.st_size, lang, tier)
    if lang == "sv":
        db.execute("INSERT INTO sv_sources VALUES(?)", (fid,))
    if header_pass:
        db.execute("INSERT INTO header_sources VALUES(?)", (fid,))
    if lang == "sv" and tier != "units":
        db.execute("INSERT INTO card_sources VALUES(?)", (fid,))
    check = path.stat()
    if (check.st_mtime_ns, check.st_size) != (stat.st_mtime_ns, stat.st_size):
        raise ValueError("Source changed while indexing: " + rel)
    db.execute("UPDATE src SET lines=?,digest=? WHERE id=?", (nlines, digest, fid))
    return fid, False


def _coverage(src):
    return {
        "status": "recorded",
        "selected_files": len(src.paths),
        "skipped_files": sum(src.skipped_extensions.values()),
        "indexed_extensions": src.indexed_extensions,
        "skipped_extensions": src.skipped_extensions,
        "ignored_extensions": src.ignored_extensions,
        "scope": "Selected files only. Ignored extensions count unsupported directory entries seen during scans, including overlapping roots.",
    }


def _unresolved_instances(db):
    # repeat_sites groups all textual instances by parent and child per batch.
    # Check each type once, avoiding a second walk of the raw connection facts.
    sql = """
        SELECT r.child, sum(r.sites), min(r.exemplar)
        FROM repeat_sites r GROUP BY r.child
        HAVING NOT EXISTS (
            SELECT 1 FROM fact f WHERE f.name=r.child
            AND f.kind IN ('module','interface','program')
        )
    """
    count = types = 0
    examples = []
    for target, sites, exemplar in db.execute(sql):
        count += sites
        types += 1
        if types <= 4:
            scope, name, path, line = db.execute(
                "SELECT f.scope,f.name,s.path,f.first FROM fact f "
                "JOIN src s ON s.id=f.fid WHERE f.id=?",
                (exemplar,),
            ).fetchone()
            sample = dict(target=target, sites=sites, scope=scope, name=name, file=path, line=line)
            if len(json.dumps(examples + [sample]).encode("utf-8")) <= 3000:
                examples.append(sample)
    return {
        "status": "counted",
        "count": count,
        "types": types,
        "examples": examples,
        "basis": "Indexed source sites (map/full) lacking a module, interface or program definition. Includes inactive branches and external types.",
    }


class _IndexWork:
    """State shared across files in a single refresh or focus transaction."""

    def __init__(self, src, profile, focus):
        self.src = src
        self.profile = profile
        self.focus = focus
        self.checkpoint = 0 if focus else src.args.checkpoint
        self.matched = set()
        self.done = self.kept = self.pending_bytes = self.progress_at = 0

    def _tier(self, rel, old):
        args = self.src.args
        detail = _matches(rel, args.detail, self.matched)
        structure = _matches(rel, args.structure, self.matched)
        tier = "full" if self.src.paths[rel] != "sv" or detail else args.mode
        if tier == "units" and structure:
            tier = "map"
        if self.profile and old:
            tier = max(tier, old.tier, key=LEVEL.get)
        if self.focus:
            tier = max(tier, self.focus[rel], key=LEVEL.get)
        return tier

    def _inspect(self, rel, old, tier):
        src = self.src
        path = src.root / rel
        if path.is_symlink():
            raise OSError("Input changed to a symlink")
        stat = path.stat()
        changed = not old or (stat.st_mtime_ns, stat.st_size) != (old.mtime, old.size)
        if self.focus and changed:
            raise ValueError("Source changed. Run index_refresh before focusing.")
        cap = src.args.max_mib or (None if src.paths[rel] == "sv" else 12)
        if cap and stat.st_size > cap * 1024**2:
            raise stream_sv.InputTooLong("over file budget, skipped")
        if (
            self.profile
            and not self.focus
            and not src.args.no_uvm_auto
            and tier != "full"
            and (changed or src.args.verify)
        ):
            import uvm_hint

            if uvm_hint.likely(path, stat.st_size):
                tier = "full"
        if src.progress:
            src.progress(file_size=stat.st_size, tier=tier)
        return stat, tier

    def _process(self, rel):
        src, db = self.src, self.src.db
        row = db.execute(
            "SELECT id,mtime,size,digest,lang,tier FROM src WHERE path=?", (rel,)
        ).fetchone()
        old = _Stored(*row) if row else None
        tier = self._tier(rel, old)
        if src.progress:
            src.progress(
                file=rel,
                file_bytes=0,
                file_size=None,
                tier=tier,
                discovered=len(src.paths),
                indexed=self.done,
                reused=self.kept,
                issues=src.issues,
            )
        db.execute("SAVEPOINT file_work")
        try:
            stat, tier = self._inspect(rel, old, tier)
            fid, reused = _store_file(src, rel, stat, tier, old)
            db.execute("INSERT INTO touched VALUES(?)", (fid,))
            for (why,) in db.execute("SELECT reason FROM diagnostics WHERE fid=?", (fid,)):
                src.warn(rel, why)
            if src.paths[rel] == "sv" and not self.focus:
                src.includes(src.root / rel, fid, tier)
            db.execute("RELEASE file_work")
        except (OSError, stream_sv.InputTooLong) as exc:
            if self.focus:
                raise
            db.execute("ROLLBACK TO file_work")
            db.execute("RELEASE file_work")
            _record_extension(src.skipped_extensions, Path(rel))
            src.warn(rel, exc)
            return False

        _record_extension(src.indexed_extensions, Path(rel))
        if reused:
            self.kept += 1
        else:
            self.done += 1
            self.pending_bytes += stat.st_size
        return True

    def run(self):
        src = self.src
        src.db.execute("CREATE TEMP TABLE touched(id INTEGER PRIMARY KEY)")
        while src.queue:
            if not self._process(src.queue.popleft()):
                continue
            count = self.done + self.kept
            if self.checkpoint and (
                count - self.progress_at >= self.checkpoint
                or (self.profile and self.pending_bytes >= 256 * 1024**2)
            ):
                src.db.commit()
                self.progress_at, self.pending_bytes = count, 0
                src.db.execute("BEGIN")
                if src.progress:
                    src.progress(committed=count)
                else:
                    print(f"checkpoint: {count} file(s)", file=sys.stderr, flush=True)
            if not src.progress and count % 250 == 0:
                print(f"{count} files processed", file=sys.stderr, flush=True)
        if not self.done + self.kept:
            raise ValueError(
                "No source files indexed. Check root and filelist paths. Previous index retained."
            )

    def finish(self, identity):
        src, db = self.src, self.src.db
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        if self.focus:
            db.execute("INSERT OR REPLACE INTO meta VALUES('focused_utc',?)", (stamp,))
        else:
            for pattern in sorted(set(src.args.detail + src.args.structure) - self.matched):
                src.warn(
                    pattern, "selection did not match any input. Use paths relative to --root."
                )
            for (stale,) in list(
                db.execute("SELECT id FROM src WHERE id NOT IN (SELECT id FROM touched)")
            ):
                drop_source(db, stale)
            db.executemany(
                "INSERT OR REPLACE INTO meta VALUES(?,?)",
                identity
                + [
                    ("state", "ready"),
                    ("mode", src.args.mode),
                    ("built_utc", stamp),
                    ("lists", str(len(src.lists))),
                    ("defines_seen", ",".join(sorted(src.defs))[:500]),
                    ("conditional_mode", "source only; all branches retained"),
                    ("coverage", json.dumps(_coverage(src))),
                ],
            )
        # Build once after initial loading, outside per-file savepoints.
        db.execute(_CAPABILITY_INDEX)
        db.execute(
            "INSERT OR REPLACE INTO meta VALUES('unresolved_instances',?)",
            (json.dumps(_unresolved_instances(db)),),
        )
        if src.progress:
            src.progress(indexed=self.done, reused=self.kept, issues=src.issues, stage="committing")


def _build(db, dbpath, root, args, profile, focus, progress):
    identity = _prepare_index(db, root, profile, focus)
    start = time.monotonic()
    src = Sources(db, root, args, progress)
    work = _IndexWork(src, profile, focus)
    with db:
        if work.checkpoint:
            db.executemany(
                "INSERT OR REPLACE INTO meta VALUES(?,?)", identity + [("state", "building")]
            )
        if focus:
            _discover_focus(src, focus)
        else:
            _discover_project(src, profile)
        work.run()
        work.finish(identity)
    if not progress:
        print(
            "indexed=%d reused=%d issues=%d time=%.2fs database=%.1f MiB"
            % (
                work.done,
                work.kept,
                src.issues,
                time.monotonic() - start,
                dbpath.stat().st_size / 1024**2,
            )
        )
    return dict(
        indexed=work.done, reused=work.kept, issues=src.issues, committed=work.done + work.kept
    )
