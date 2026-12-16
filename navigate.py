"""Read-only, bounded source queries. Never execute or import project files."""
import collections
import json
import re
import sqlite3
from pathlib import Path
from catalog import contained, SCHEMA

UVM = ("class","method","field","create","connect","config_get","config_set","start",
       "start_item","finish_item","run_test","override","send","receive","report","assertion")
SCRIPTS = ("script_def","script_dep","script_file","script_call")
DEFS = ("module","program","interface","package","class","define","method","script_def")
COLUMNS = "f.kind,f.scope,f.name,f.target,f.detail,s.path AS file,s.tier,f.first AS line,f.last AS end,f.controls"
IDENT = re.compile(r"[a-zA-Z_][a-zA-Z_0-9$]*")
NOTE = "Static source candidates only. Includes inactive branches. Verify configuration, generates, indices, macros and runtime behavior."


def short(row):
    result = {k:v for k,v in dict(row).items() if v not in ("",None) and not (k=="end" and v==row["line"])}
    if "controls" in result:
        result["controls"]=json.loads(result["controls"])
    return result


def names(expr):
    return list(dict.fromkeys(w for w in IDENT.findall(expr) if w not in
                             ("if","else","default","for","case","begin","end","signed","unsigned")))


class Reader:
    def __init__(self, db):
        self.db = sqlite3.connect(Path(db).resolve(strict=True).as_uri()+"?mode=ro",uri=True)
        self.db.row_factory = sqlite3.Row
        self.db.create_function("has_net",2,lambda expr,key:int(key in IDENT.findall(expr)))
        self.db.create_function("uses_control",2,lambda data,key:
                                int(any(key in IDENT.findall(v) for _,v in json.loads(data))))
        self.db.execute("PRAGMA query_only=ON")
        if self.db.execute("PRAGMA user_version").fetchone()[0] != 9021:
            raise ValueError("Not an RTL Lens database")
        self.meta = dict(self.db.execute("SELECT * FROM meta"))
        if self.meta.get("schema")!=SCHEMA:
            raise ValueError("Index missing or outdated. Rebuild to a new database.")
        self.root = Path(self.meta.pop("root"))
        self.check_ready()

    def check_ready(self):
        status=self.db.execute("SELECT v FROM meta WHERE k='state'").fetchone()
        if not status or status[0]!="ready":
            raise ValueError("Incomplete checkpoint build. Rerun the index command before querying.")

    def facts(self, where, args, limit=20, offset=0, numbered=False):
        # The SQL fragments come exclusively from this module. Parameters bind user data.
        sql = ("SELECT "+("f.id AS seq,f.owner AS owner," if numbered else "")+COLUMNS+" FROM fact f JOIN src s ON s.id=f.fid WHERE "+where+
               " LIMIT ? OFFSET ?")
        return [short(r) for r in self.db.execute(sql,(*args,limit,offset))]

    def overview(self):
        meta=dict(self.db.execute("SELECT k,v FROM meta WHERE k NOT IN ('root','profile')"))
        return dict(meta, sources=[dict(r) for r in self.db.execute(
            "SELECT lang,tier,count(*) files,sum(lines) lines FROM src GROUP BY lang,tier")],
            issues=self.db.execute("SELECT count(*) FROM issue").fetchone()[0],
            examples=[dict(r) for r in self.db.execute("SELECT * FROM issue LIMIT 10")])

    def project_files(self,contains="",tier="",limit=15,offset=0):
        rows=list(self.db.execute("SELECT path AS file, lang, tier, lines, size AS bytes FROM src "
                     "WHERE instr(path,?) AND (?='' OR tier=?) ORDER BY path LIMIT ? OFFSET ?",
                     (contains,tier,tier,limit+1,offset)))
        return {"items":[dict(r) for r in rows[:limit]],
                "next_offset":offset+limit if len(rows)>limit else None}

    def find(self, name="", kind="", scope="", contains="", file="", limit=15, offset=0,
             category=None):
        kinds = UVM if category=="uvm" else SCRIPTS if category=="scripts" else ()
        if kind and kinds and kind not in kinds:
            raise ValueError("Allowed: "+", ".join(kinds))
        kinds = (kind,) if kind else kinds
        tests, params = [], []
        if kind=="guard":
            tests.append("f.controls IS NOT NULL")
            kinds=("driver",)
        if name:
            if name.endswith("*"):
                prefix = name[:-1]
                if not prefix:
                    raise ValueError("Use a nonempty name prefix")
                tests.append("f.name>=? AND f.name<?")
                params.extend((prefix,prefix+chr(0x10ffff)))
            else:
                tests.append("f.name=?")
                params.append(name)
        if scope:
            tests.append("f.scope=?")
            params.append(scope)
        if not kinds and not (scope or name or contains or file):
            kinds = DEFS
        if kinds:
            if set(kinds).isdisjoint(("bind","driver","guard","port")):
                tests.append("f.kind NOT IN ('bind','driver','guard','port')")
            tests.append("f.kind IN ("+",".join("?"*len(kinds))+")")
            params.extend(kinds)
        if file:
            tests.append("instr(s.path,?)>0")
            params.append(file)
        if contains:
            tests.append("instr(f.name||' '||f.target||' '||f.scope||' '||f.detail||' '||coalesce(f.controls,''),?)>0")
            params.append(contains)
        rows = self.facts(" AND ".join(tests),params,limit+1,offset)
        return {"items":rows[:limit],"next_offset":offset+limit if len(rows)>limit else None}

    def origin(self,module):
        defs = self.facts("f.kind IN ('module','interface','package','class') AND f.name=?",[module],6)
        q = collections.deque(r["file"] for r in defs)
        seen, links, hints = set(), [], []
        while q and len(seen)<12 and len(links)<18 and len(hints)<18:
            path = q.popleft()
            if path in seen:
                continue
            seen.add(path)
            for row in self.db.execute("SELECT * FROM listing WHERE child=? LIMIT 8",(path,)):
                links.append(dict(row))
                q.append(row["parent"])
            matches = self.facts("f.kind='script_file' AND f.name=?",[Path(path).name],8)
            for m in matches:
                hints.append(dict(m,match_basename_for=path))
        return {"definitions":defs,"filelists":links[:18],"script_sites":hints[:18],
                "meaning":"Filelist paths are resolved. Script matches are basename hints, not proven generation or execution.",
                "possibly_more":bool(q) or len(defs)>=6 or len(links)>=8 or len(hints)>=8}

    def hierarchy(self, module, depth=2, limit=20, parents=False, grouped=False):
        out, q, seen, notes = [],collections.deque([(module,0)]),set(),set()
        while q and len(out)<limit:
            unit,d = q.popleft()
            if unit in seen or d>=depth:
                continue
            seen.add(unit)
            definitions=self.facts("f.kind IN ('module','interface') AND f.name=?",[unit],2)
            if not definitions:
                notes.add("No definition found for "+unit)
            if any(r["tier"]=="units" for r in definitions):
                notes.add("Units-only source for "+unit+". Add --structure <file> to see instances.")
            if grouped:
                sql=("SELECT min(exemplar),sum(sites) FROM repeat_sites WHERE "+
                     ("child=? GROUP BY parent" if parents else "parent=? GROUP BY child")+
                     " ORDER BY sum(sites) DESC, min(exemplar) LIMIT ?")
                rows=[]
                for exemplar,count in self.db.execute(sql,(unit,limit+1-len(out))):
                    for row in self.facts("f.id=?",[exemplar],1):
                        rows.append(dict(row,source_sites=count))
            else:
                rows = self.facts("f.kind='instance' AND f."+("target" if parents else "scope")+"=?",
                                  [unit],limit+1-len(out))
            for r in rows:
                child = r["scope" if parents else "target"]
                out.append(dict(r,level=d+1))
                q.append((child,d+1))
        return {"root":module,"direction":"parents" if parents else "children",
                "edges":out[:limit],"possibly_more":len(out)>=limit,"notes":sorted(notes),
                "meaning":"Definitions visited once. source_sites counts textual instances by type, before generate expansion."}

    def snippet(self,file,line,context=3):
        row = self.db.execute("SELECT * FROM src WHERE path=?", (file,)).fetchone()
        if not row:
            raise ValueError("Path is not in the source index")
        p = self.root/file
        if contained(p,self.root) is None or not p.is_file():
            raise ValueError("File missing or outside root")
        st = p.stat()
        if (st.st_size,st.st_mtime_ns)!=(row["size"],row["mtime"]):
            raise ValueError("File changed since indexing. Refresh the index.")
        out = []
        start=self.db.execute("SELECT line,pos FROM loc WHERE fid=? AND line<=? "
                              "ORDER BY line DESC LIMIT 1",(row["id"],max(1,line-context))).fetchone()
        first,pos=start if start else (1,0)
        with p.open("rb") as f:
            f.seek(pos)
            for i,s in enumerate(f,first):
                if i>line+context:
                    break
                if i>=line-context:
                    out.append("%d  %s"%(i,s[:1800].decode("utf-8-sig" if i==1 else "utf-8","replace").rstrip()[:400]))
        return {"file":file,"text":"\n".join(out)}

    def signal(self,module,signal,depth=3,limit=22,readers=False):
        """Walk source assignments and cross named ports in both directions."""
        if not IDENT.fullmatch(signal):
            raise ValueError("Use a local base identifier, without an index or hierarchy")
        q = collections.deque([(module,signal,0,())])
        seen, entries, notes = set(), [], set()
        def add(item):
            if len(entries)<limit:
                entries.append(item)
            else:
                notes.add("Output limit reached")
        def nextstep(m,s,d,stack):
            if len(q)<128:
                q.append((m,s,d+1,stack))
            else:
                notes.add("Traversal queue limited")
        directions = {}
        def direction(m,n):
            if (m,n) not in directions:
                directions[m,n]={r[0] for r in self.db.execute(
                    "SELECT DISTINCT target FROM fact WHERE scope=? AND kind='port' AND name=?",
                    (m,n))}
            return directions[m,n]
        while q and len(entries)<limit and len(seen)<48:
            m,s,d,stack = q.popleft()
            key = (m,s,stack)
            if key in seen or d>=depth:
                continue
            seen.add(key)
            label = m+"."+s
            defs=self.facts("f.kind IN ('module','interface') AND f.name=?",[m],2)
            if any(r["tier"]!="full" for r in defs):
                notes.add("No full connectivity for "+m+". Reindex with --detail <relative-file> for the module and its connected modules.")
            if len(defs)>1:
                notes.add("Multiple definitions of "+m)
            if readers:
                # Check the whole local scope before capping the matches.
                drivers=self.facts("f.scope=? AND f.kind='driver' AND "
                    "((instr(f.detail,?)>0 AND has_net(f.detail,?)) OR (f.controls IS NOT NULL "
                    "AND instr(f.controls,?)>0 AND uses_control(f.controls,?)))",[m,s,s,s,s],limit+1)
            else:
                drivers=self.facts("f.scope=? AND f.kind='driver' AND f.name=?",
                                   [m,s],limit+1)
            for r in drivers:
                controls, clock = [], []
                for g in r.pop("controls",()):
                    (clock if g[0]=="event" else controls).append(g[1])
                rhs = r.get("detail","")
                add(dict(r,at=label,hop=d+1,conditions=controls[:8],clock_events=clock,
                         path=".".join(f[1] for f in stack)))
                if len(entries)>=limit:
                    break
                if readers:
                    nextstep(m,r["name"],d,stack)
                elif not clock and r.get("target") not in ("always_ff","initial"):
                    for sig in names(rhs)[:8]:
                        if sig!=s:
                            nextstep(m,sig,d,stack)
            # Local net -> child port. Retain parent context for a possible return.
            if len(entries)>=limit:
                break
            if self.db.execute("SELECT 1 FROM wiring WHERE scope=? AND net='*' LIMIT 1",(m,)).fetchone():
                notes.add("Wildcard ports in "+m+" need manual review")
            refs = self.facts("f.id IN (SELECT w.site FROM wiring w JOIN fact b ON b.id=w.site "
                 "JOIN fact i ON i.id=b.owner WHERE w.scope=? AND w.net=? AND "
                 "(EXISTS (SELECT 1 FROM fact p WHERE p.scope=i.target AND p.kind='port' "
                 "AND p.name=b.target AND p.target IN (?,'ref','inout')) OR NOT EXISTS "
                 "(SELECT 1 FROM fact p WHERE p.scope=i.target AND p.kind='port' AND p.name=b.target)) "
                 "LIMIT ?)",[m,s,"input" if readers else "output",limit+1],limit+1,numbered=True)
            if len(refs)>limit:
                notes.add("Further bindings omitted in "+m)
            for b in refs:
                if len(entries)>=limit:
                    break
                port=b["target"]
                if port.startswith("#"):
                    notes.add("Positional port at %s:%s"%(b["file"],b["line"]))
                    continue
                owner=b.pop("owner")
                b.pop("seq")
                for inst in self.facts("f.id=? AND f.kind='instance'",[owner],1):
                    child = inst["target"]
                    dirs = direction(child,port)
                    if dirs and not dirs.intersection({"inout","ref","input" if readers else "output"}):
                        continue
                    if not dirs:
                        notes.add("Unknown port direction for "+child+"."+port)
                    add(dict(b,at=label,hop=d+1,child=child,port_direction=sorted(dirs),
                             instance_context=inst.get("detail","")))
                    if dirs:
                        frame = (m,inst["name"],owner)
                        nextstep(child,port,d,stack+(frame,))
            # Starting inside a block: follow formal inputs up to parent actuals.
            if direction(m,s).intersection({"inout","ref","output" if readers else "input"}):
                if stack:
                    sites = self.facts("f.id=? AND f.kind='instance'",[stack[-1][-1]],1,numbered=True)
                else:
                    sites = self.facts("f.kind='instance' AND f.target=? AND EXISTS (SELECT 1 FROM "
                        "fact b WHERE b.owner=f.id AND b.kind='bind' AND b.target=?)",[m,s],101,numbered=True)
                if len(sites)>100:
                    notes.add("Only first 100 parent sites examined for "+m)
                for inst in sites[:100]:
                    if len(entries)>=limit:
                        break
                    parent = inst["scope"]
                    for b in self.facts("f.kind='bind' AND f.owner=? AND f.target=?",[inst["seq"],s],8):
                        add(dict(b,at=label,hop=d+1,parent=parent,instance_context=inst.get("detail","")))
                        for sig in names(re.sub(r"\[[^]]*\]","",b.get("detail","")))[:6]:
                            nextstep(parent,sig,d,stack[:-1])
        if len(entries)>=limit or len(seen)>=48:
            notes.add("Source walk capped; narrow the query")
        return {"direction":"readers" if readers else "drivers","steps":entries,
                "notes":sorted(notes),"depth":depth,
                "boundary":"Named ports only. Base signals, no bit resolution. Upstream walk stops at explicit clock edges and always_ff. Absence is inconclusive."}

    def query(self,tool,kwargs):
        self.check_ready()
        if tool=="debug_start":
            from debug_start import investigate
            result=investigate(self,**kwargs)
        elif tool=="search_file":
            from source_search import search
            result=search(self,**kwargs)
        elif tool in ("uvm","scripts"):
            result = self.find(category=tool,**kwargs)
        else:
            result = {"signal":self.signal,"hierarchy":self.hierarchy,"find":self.find,"origin":self.origin,
                      "snippet":self.snippet,"overview":self.overview,
                      "project_files":self.project_files}[tool](**kwargs)
        result["caution"] = NOTE
        return result
