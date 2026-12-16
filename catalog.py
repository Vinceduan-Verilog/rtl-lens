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
import rtl_scan
import script_scan
import uvm_scan
import stream_sv

HDL = {".v", ".sv", ".svh", ".vh", ".svi", ".vinc"}
RUBY = {".rb", ".rake", ".erb", ".gemspec", ".ru"}
PERL = {".pl", ".pm", ".t", ".plx", ".perl"}
SKIP = {".git", ".svn", ".hg", ".venv", "node_modules", "__pycache__", ".hdl-kgraph",
        "simv.daidir", "csrc", "INCA_libs", "xcelium.d", "work.lib++"}
SCHEMA = "6"
TABLES = """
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


def lang_of(p):
    ext = p.suffix.lower()
    if ext in HDL:
        return "sv"
    if ext in RUBY or p.name in ("Rakefile", "Gemfile"):
        return "ruby"
    if ext in PERL:
        return "perl"
    return None


def contained(path, root):
    try:
        return path.resolve().relative_to(root)
    except (ValueError, OSError, RuntimeError):
        return None


def emit(text, lang):
    if lang != "sv":
        yield from script_scan.extract(text, lang)
        return
    tokens, lines = lex_sv.tokenize(text)
    for results in (rtl_scan.extract(tokens, lines), uvm_scan.extract(tokens)):
        for k, s, n, t, d, i, j in results:
            yield k, s, n, t, d, lines[i], lines[j]
    for i, v in enumerate(tokens):
        if i+1==len(tokens):
            break
        if v in ("`include", "`define", "`ifdef", "`ifndef", "`elsif"):
            n = tokens[i+1].strip('"')
            yield v[1:], "", n, "", "", lines[i], lines[i+1]


def drop_source(db, fid):
    db.execute("DELETE FROM repeat_sites WHERE fid=?",(fid,))
    db.execute("DELETE FROM loc WHERE fid=?",(fid,))
    db.execute("DELETE FROM diagnostics WHERE fid=?",(fid,))
    db.execute("DELETE FROM wiring WHERE site IN (SELECT id FROM fact WHERE fid=? AND kind='bind')",(fid,))
    db.execute("DELETE FROM fact WHERE fid=?",(fid,))
    db.execute("DELETE FROM src WHERE id=?",(fid,))


_word = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")


@lru_cache(maxsize=4096)
def encode_controls(seq):
    return json.dumps(seq,ensure_ascii=False,separators=(",",":"))


def write_facts(db, fid, source):
    # Link each binding to its specific instance, each guard to the actual assignment.
    # Flush in small batches so even a very broad port list has bounded insert buffers.
    serial = db.execute("SELECT coalesce(max(id),0) FROM fact").fetchone()[0]
    parent = None
    rows, wires, guards, groups = [], [], [], {}
    def flush():
        db.executemany("INSERT INTO fact VALUES(?,?,?,?,?,?,?,?,?,?,?)",rows)
        if groups:
            db.executemany("INSERT INTO repeat_sites VALUES(?,?,?,?,?)",
                           ((fid,key[0],key[1],rep[0],rep[1]) for key,rep in groups.items()))
            groups.clear()
        if wires:
            db.executemany("INSERT INTO wiring VALUES(?,?,?)",wires)
            wires.clear()
        rows.clear()
    for k,s,n,t,d,a,b in source:
        if k=="guard":
            guards.append((t,d))
            continue
        if guards:
            rows[-1][-1]=encode_controls(tuple(guards))
            guards.clear()
        if len(rows)>=2048:
            flush()
        serial+=1
        if k=="instance":
            parent=serial
            groups.setdefault((s[:256],t[:256]),[serial,0])[1]+=1
        if k=="bind":
            nets = set(_word.findall(d[:500])) if t!="*" else {"*"}
            wires.extend((s[:256],net,serial) for net in nets)
        rows.append([serial,fid,k,s[:256],n[:256],t[:256],d[:500],a,b,
                     parent if k=="bind" else None,None])
    if guards:
        rows[-1][-1]=encode_controls(tuple(guards))
    flush()


class Sources:
    def __init__(self, db, root, args, progress=None):
        self.db, self.root, self.args = db, root, args
        self.progress=progress
        self.paths, self.inc, self.lists, self.defs = {}, [], set(), set()
        self.queue = collections.deque()
        self.issues = 0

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
            if self.progress and len(self.paths)%100==0:
                self.progress(discovered=len(self.paths))

    def scan(self, p, only_scripts=False):
        if p.is_file():
            self.add(p)
            return
        p = self.safe(p, True)
        if not p:
            return
        for base, dirs, files in os.walk(str(p), onerror=lambda e:self.warn(e.filename, e)):
            dirs[:] = sorted(d for d in dirs if d not in SKIP and d not in self.args.exclude)
            for f in sorted(files):
                x = Path(base)/f
                lang = lang_of(x)
                if lang and (not only_scripts or lang != "sv"):
                    self.add(x, lang)

    def record(self, child, parent, ln):
        rel = contained(child, self.root)
        if rel is not None:
            self.db.execute("INSERT INTO listing VALUES(?,?,?)",
                            (rel.as_posix(),parent.relative_to(self.root).as_posix(),ln))

    def filelist(self, p, depth=0):
        p = self.safe(p)
        if not p or p in self.lists:
            return
        if depth > 40 or p.stat().st_size > 32*1024**2:
            self.warn(p, "filelist exceeds depth or size budget")
            return
        self.lists.add(p)
        base = p.parent if self.args.paths == "list" else self.root
        raw = p.read_text("utf-8-sig", errors="replace")
        manifest = p.relative_to(self.root).as_posix()

        def reference(token, option, line_no):
            # Never log failed expansions or persist them in the listing table.
            site = "%s:%d" % (manifest, line_no)
            if option == "-D":
                self.defs.add(token.split("=")[0])
                return
            if option == "-y":
                self.warn(site, "library lookup not simulated; use --source to include explicitly")
                return
            nested = option in ("-f", "-F")
            try:
                path = (base / os.path.expandvars(token)).resolve(strict=True)
                path.relative_to(self.root)
                valid = path.is_dir() if option == "-I" else path.is_file() and (nested or lang_of(path))
            except (OSError, ValueError, RuntimeError):
                valid = False
            if not valid:
                self.warn(site, "missing, unsupported or out-of-root filelist target")
                return
            if option == "-I":
                self.inc.append(path)
                return
            self.record(path, p, line_no)
            if nested:
                self.filelist(path, depth+1)
            else:
                self.add(path)

        pending = None
        for ln, line in enumerate(raw.splitlines(), 1):
            line = re.split(r"(?:^|\s)//", line, 1)[0].strip()
            if line.endswith("\\"):
                line = line[:-1].rstrip()
            if not line or line.startswith("#"):
                continue
            if "$(" in line or "`" in line:
                self.warn(p, "shell expression skipped at line %d" % ln)
                continue
            try:
                words = shlex.split(line)
            except ValueError:
                self.warn(p, "invalid quoting at line %d" % ln)
                continue
            for w in words:
                if pending:
                    opt, pending = pending, None
                    reference(w, opt, ln)
                elif w in ("-v", "-f", "-F", "-I", "-D", "-y"):
                    pending = w
                elif w.startswith("+incdir+") or w.startswith("-I"):
                    for s in (w[8:] if w.startswith("+") else w[2:]).split("+"):
                        if s:
                            reference(s, "-I", ln)
                elif w.startswith("+define+") or w.startswith("-D"):
                    self.defs.update(s.split("=")[0] for s in
                                     (w[8:] if w.startswith("+") else w[2:]).split("+") if s)
                elif w.startswith(("-", "+")):
                    self.warn(p, "unmodeled flag at line %d: %s" % (ln,w))
                else:
                    reference(w, None, ln)
        if pending:
            self.warn(p, "missing argument for " + pending)

    def includes(self, p, fid):
        for (name,) in self.db.execute("SELECT name FROM fact WHERE fid=? AND kind='include'", (fid,)):
            for d in [p.parent]+self.inc:
                dest = d/name
                if contained(dest,self.root) is not None and dest.is_file():
                    self.add(dest,"sv")
                    break
            else:
                self.warn(p, "unresolved include: "+name)


LEVEL={"units":0,"map":1,"full":2}


def index(args, profile=None, focus=None, progress=None, cancelled=None):
    root = Path(args.root).resolve(strict=True)
    if not root.is_dir() or (args.max_mib is not None and args.max_mib<1) or args.checkpoint<0:
        raise ValueError("Expected directory root, positive file size and nonnegative checkpoint")
    dbpath = Path(args.db).resolve()
    if dbpath.suffix not in (".db",".sqlite",".sqlite3"):
        raise ValueError("Choose a new .db, .sqlite or .sqlite3 file")
    dbpath.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(str(dbpath))) as db:
        if cancelled:
            db.set_progress_handler(cancelled,10000)
        return _build(db,dbpath,root,args,profile,focus,progress)


def _build(db,dbpath,root,args,profile,focus,progress):
    db.execute("PRAGMA cache_size=-32768")
    db.execute("PRAGMA temp_store=FILE")
    if db.execute("PRAGMA user_version").fetchone()[0] != 9021:
        if db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
            raise ValueError("Existing database is not an RTL Lens index")
        db.executescript("BEGIN IMMEDIATE;\n"+TABLES+"PRAGMA user_version=9021; COMMIT;")
    meta = dict(db.execute("SELECT * FROM meta"))
    if meta.get("root", str(root)) != str(root) or meta.get("schema",SCHEMA) != SCHEMA:
        raise ValueError("Root/schema differs. Use another index path.")
    if meta and meta.get("profile")!=profile:
        raise ValueError("This index belongs to a different project selection or mode. Choose a new database.")
    if focus and meta.get("state")!="ready":
        raise ValueError("Run index_refresh before selecting files.")
    if profile:
        import uvm_hint
    checkpoint=0 if focus else args.checkpoint
    identity=[("root",str(root)),("schema",SCHEMA)]
    if profile:
        identity.append(("profile",profile))
    start = time.monotonic()
    done = kept = pending_bytes = progress_at = 0
    matched=set()
    def selected(rel,filters):
        hit=False
        for pat in filters:
            if fnmatchcase(rel,pat) or rel.startswith(pat.rstrip("/")+"/"):
                matched.add(pat)
                hit=True
        return hit
    with db:
        if checkpoint:
            db.executemany("INSERT OR REPLACE INTO meta VALUES(?,?)",
                           identity+[("state","building")])
        src = Sources(db,root,args,progress)
        if focus:
            # One exact, already indexed file. No root walk or implicit include expansion.
            db.execute("BEGIN IMMEDIATE")
            for rel in focus:
                if not db.execute("SELECT 1 FROM src WHERE path=? AND lang='sv'",(rel,)).fetchone():
                    raise ValueError("Target is outside the current HDL index.")
                src.add(root/rel,"sv")
                if rel not in src.paths:
                    raise ValueError("Target missing or redirected. Run index_refresh.")
                db.execute("DELETE FROM issue WHERE path=?",(rel,))
        else:
            db.execute("DELETE FROM issue")
            db.execute("DELETE FROM listing")
            for f in args.filelist:
                src.filelist(root/f)
                if profile and (root/f).resolve() not in src.lists:
                    raise ValueError("Configured filelist is unavailable: "+str(f))
            for entry in args.source or ([] if args.filelist else ["."]):
                if profile and (not (root/entry).exists() or contained(root/entry,root) is None):
                    raise ValueError("Configured source path is unavailable: "+str(entry))
                src.scan(root/entry)
            for entry in args.scripts:
                src.scan(root/entry, True)
            if profile:
                db.execute("CREATE TABLE IF NOT EXISTS manifests(path TEXT PRIMARY KEY, mtime INTEGER, size INTEGER)")
                db.execute("DELETE FROM manifests")
                for path in src.lists:
                    stat=path.stat()
                    db.execute("INSERT INTO manifests VALUES(?,?,?)",
                               (path.relative_to(root).as_posix(),stat.st_mtime_ns,stat.st_size))
        src.inc.extend(root/d for d in args.incdir)
        src.inc = list(dict.fromkeys(p for d in src.inc for p in [src.safe(d, True)] if p))
        db.execute("CREATE TEMP TABLE touched(id INTEGER PRIMARY KEY)")
        while src.queue:
            rel = src.queue.popleft()
            lang = src.paths[rel]
            p = root/rel
            old = db.execute("SELECT id,mtime,size,digest,lang,tier FROM src WHERE path=?", (rel,)).fetchone()
            use_detail=selected(rel,args.detail)
            use_structure=selected(rel,args.structure)
            tier = "full" if lang!="sv" or use_detail else args.mode
            if tier=="units" and use_structure:
                tier="map"
            if profile and old:
                tier=max(tier,old[5],key=LEVEL.get)
            if focus:
                tier=max(tier,focus[rel],key=LEVEL.get)
            if progress:
                progress(file=rel,file_bytes=0,file_size=None,tier=tier,discovered=len(src.paths),
                         indexed=done,reused=kept,issues=src.issues)
            db.execute("SAVEPOINT file_work")
            try:
                if p.is_symlink():
                    raise OSError("Input changed to a symlink")
                st = p.stat()
                if focus and (st.st_size!=old[2] or st.st_mtime_ns!=old[1]):
                    raise ValueError("Source changed. Run index_refresh before focusing.")
                cap = args.max_mib or (None if lang=="sv" else 12)
                if cap and st.st_size > cap*1024**2:
                    raise stream_sv.InputTooLong("over file budget, skipped")
                if (profile and not focus and not args.no_uvm_auto and tier!="full"
                        and (not old or (st.st_mtime_ns,st.st_size)!=old[1:3] or args.verify)
                        and uvm_hint.likely(p,st.st_size)):
                    tier="full"
                if progress:
                    progress(file_size=st.st_size,tier=tier)
                same = old and old[4:] == (lang,tier) and not args.rebuild
                fresh = same and (st.st_mtime_ns,st.st_size)==old[1:3] and not args.verify
                if same and not fresh and st.st_size==old[2]:
                    hasher=hashlib.sha256()
                    with p.open("rb") as handle:
                        for part in iter(lambda:handle.read(1024**2),b""):
                            hasher.update(part)
                            if progress:
                                progress(file_bytes=handle.tell())
                    fresh = old[3] == hasher.hexdigest()
                if fresh:
                    kept += 1
                    fid = old[0]
                    if old[1]!=st.st_mtime_ns:
                        db.execute("UPDATE src SET mtime=? WHERE id=?", (st.st_mtime_ns,fid))
                else:
                    if old:
                        drop_source(db,old[0])
                    fid = db.execute("INSERT INTO src VALUES(NULL,?,?,?,?,0,'',?)",
                                     (rel,lang,st.st_mtime_ns,st.st_size,tier)).lastrowid
                    def warn(message):
                        db.execute("INSERT INTO diagnostics VALUES(?,?)",(fid,message))
                    if lang=="sv" and (tier=="units" or st.st_size>1024**2):
                        stream=stream_sv.Blocks(p,warn,progress)
                        write_facts(db,fid,stream_sv.extract(stream,tier))
                        nlines=stream.lines
                        digest=stream.hash.hexdigest()
                        db.executemany("INSERT INTO loc VALUES(?,?,?)",((fid,line,pos) for line,pos in stream.offsets))
                    else:
                        data=p.read_bytes()
                        if b"\0" in data[:4096]:
                            raise stream_sv.InputTooLong("binary file")
                        digest=hashlib.sha256(data).hexdigest()
                        text=data.decode("utf-8-sig",errors="replace")
                        if "\ufffd" in text:
                            warn("invalid UTF-8 characters replaced")
                        nlines=text.count("\n")+int(bool(text) and not text.endswith("\n"))
                        source=emit(text,lang)
                        if tier=="map":
                            source=(item for item in source if item[0] in stream_sv.KEEP or item[0]=="include")
                        write_facts(db,fid,source)
                    check=p.stat()
                    if (check.st_mtime_ns,check.st_size)!=(st.st_mtime_ns,st.st_size):
                        raise ValueError("Source changed while indexing: "+rel)
                    db.execute("UPDATE src SET lines=?,digest=? WHERE id=?",(nlines,digest,fid))
                    done += 1
                    pending_bytes+=st.st_size
                db.execute("INSERT INTO touched VALUES(?)",(fid,))
                for (why,) in db.execute("SELECT reason FROM diagnostics WHERE fid=?",(fid,)):
                    src.warn(rel,why)
                if lang == "sv" and not focus:
                    src.includes(p,fid)
                db.execute("RELEASE file_work")
            except (OSError,stream_sv.InputTooLong) as e:
                if focus:
                    raise
                db.execute("ROLLBACK TO file_work")
                db.execute("RELEASE file_work")
                src.warn(rel,e)
                continue
            if checkpoint and (done+kept-progress_at>=checkpoint or
                               (profile and pending_bytes>=256*1024**2)):
                db.commit()
                progress_at=done+kept
                pending_bytes=0
                db.execute("BEGIN")
                if progress:
                    progress(committed=done+kept)
                else:
                    print("checkpoint: %d file(s)"%(done+kept),file=sys.stderr,flush=True)
            if not progress and (done+kept)%250==0 and done+kept:
                print("%s files processed" % (done+kept),file=sys.stderr,flush=True)
        if not done+kept:
            raise ValueError("No source files indexed. Check root and filelist paths. Previous index retained.")
        stamp=time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime())
        if not focus:
            for pat in sorted(set(args.detail+args.structure)-matched):
                src.warn(pat,"selection did not match any input. Use paths relative to --root.")
            for (stale,) in list(db.execute("SELECT id FROM src WHERE id NOT IN (SELECT id FROM touched)")):
                drop_source(db,stale)
            db.executemany("INSERT OR REPLACE INTO meta VALUES(?,?)",identity+[
                ("state","ready"),("mode",args.mode),("built_utc",stamp),
                ("lists",str(len(src.lists))),("defines_seen",",".join(sorted(src.defs))[:500]),
                ("conditional_mode","source only; all branches retained")])
        else:
            db.execute("INSERT OR REPLACE INTO meta VALUES('focused_utc',?)",(stamp,))
        if progress:
            progress(indexed=done,reused=kept,issues=src.issues,stage="committing")
    if not progress:
        print("indexed=%d reused=%d issues=%d time=%.2fs database=%.1f MiB" %
              (done, kept,src.issues,time.monotonic()-start,dbpath.stat().st_size/1024**2))
    return dict(indexed=done,reused=kept,issues=src.issues,committed=done+kept)
