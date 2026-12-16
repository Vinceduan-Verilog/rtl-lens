"""One project, one bounded writer, no shell or network dependency."""

import copy
import hashlib
import json
import shutil
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from pathlib import Path

import catalog
from navigate import Reader
from writer_lock import WriterLock, Busy

MIB = 1024**2
WAIT = "Call index_status with wait_seconds=5 until ready, then retry. Do not start parallel jobs."
REFRESH = "Call index_refresh, then index_status. Do not interpret incomplete data as no matches."


class Cancelled(Exception):
    pass


def memory():
    # Linux exposes its own resident set and high water mark without external libraries.
    try:
        lines = Path("/proc/self/status").read_text("ascii", errors="replace").splitlines()
        return {
            {"VmRSS": "rss_mib", "VmHWM": "peak_rss_mib"}[row.split(":")[0]]: round(
                int(row.split()[1]) / 1024, 1
            )
            for row in lines
            if row.startswith(("VmRSS:", "VmHWM:"))
        }
    except (OSError, ValueError, IndexError):
        return {}


def changed(root, row):
    p = root / row["path"]
    try:
        if p.resolve(strict=True) != p:
            return True
        st = p.stat()
        return (st.st_mtime_ns, st.st_size) != (row["mtime"], row["size"])
    except (OSError, RuntimeError):
        return True


class Project:
    def __init__(self, args):
        self.args = copy.copy(args)
        self.root = Path(args.root).resolve(strict=True)
        self.db = Path(args.db).resolve()
        if self.db.suffix not in (".db", ".sqlite", ".sqlite3") or not self.root.is_dir():
            raise ValueError("Choose a project directory and a new .db, .sqlite or .sqlite3 index")
        if (
            args.focus_mib < 1
            or args.checkpoint < 0
            or (args.max_mib is not None and args.max_mib < 1)
        ):
            raise ValueError("Invalid size cap or checkpoint")
        self.args.root, self.args.db = str(self.root), str(self.db)
        catalog.validate_input_dirs(
            self.root, args.scripts, args.incdir, args.filelist, args.source
        )
        keys = (
            "root",
            "source",
            "filelist",
            "scripts",
            "exclude",
            "incdir",
            "paths",
            "structure",
            "detail",
            "max_mib",
            "no_uvm_auto",
            "mode",
        )
        raw = json.dumps({k: vars(self.args)[k] for k in keys}, sort_keys=True)
        self.profile = hashlib.sha256(raw.encode("utf8")).hexdigest()
        self.worker = None
        self.stop = threading.Event()
        self.job = {}
        self.started = 0
        self.failed_at = None

    def _version(self):
        try:
            stat = self.db.stat()
            return (stat.st_mtime_ns, stat.st_size)
        except OSError:
            return None

    def active(self):
        return self.worker is not None and self.worker.is_alive()

    def close(self):
        if self.active():
            self.stop.set()
            self.worker.join()

    @contextmanager
    def reader(self):
        r = Reader(self.db)
        with closing(r.db):
            if r.meta.get("profile") != self.profile or r.root != self.root:
                raise ValueError(
                    "Database belongs to another project, input selection or manual mode. Use a fresh path."
                )
            yield r

    def _progress(self, **fields):
        if self.stop.is_set():
            raise Cancelled("Cancelled")
        if "file" in fields:
            fields["stage"] = "indexing"
        self.job = {**self.job, **fields}

    def _run(self, lock, focus, verify):
        try:
            args = copy.copy(self.args)
            args.verify = verify
            result = catalog.index(
                args,
                profile=self.profile,
                focus=focus,
                progress=self._progress,
                cancelled=self.stop.is_set,
            )
            self.job = {"action": self.job["action"], "stage": "complete", **result}
        except Exception as exc:
            state = "cancelled" if self.stop.is_set() else "error"
            self.job = {**self.job, "stage": state, "message": str(exc)[:450]}
            self.failed_at = self._version()
        finally:
            self.job = {**self.job, "elapsed_s": round(time.monotonic() - self.started, 3)}
            lock.__exit__(None, None, None)

    def _target(self, module="", file="", tier="full"):
        if bool(module) == bool(file) or tier not in ("map", "full"):
            raise ValueError(
                "Select exactly one module or indexed relative file, with tier map or full"
            )
        with self.reader() as r:
            if module:
                rows = list(
                    r.db.execute(
                        "SELECT DISTINCT s.path,s.tier,s.size,s.mtime FROM fact f "
                        "JOIN src s ON s.id=f.fid WHERE f.kind IN ('module','interface','program','package','class') "
                        "AND f.name=? LIMIT 6",
                        (module,),
                    )
                )
                if len(rows) > 1:
                    raise ValueError(
                        "Multiple source files. Choose an exact file: "
                        + str([x["path"] for x in rows])
                    )
            else:
                rows = list(
                    r.db.execute(
                        "SELECT path,tier,size,mtime FROM src WHERE path=? AND lang='sv'", (file,)
                    )
                )
            if not rows:
                raise ValueError(
                    "Unknown HDL target. Use project_files to select an indexed relative file."
                )
            row = rows[0]
            if changed(self.root, row):
                raise ValueError("Source changed. Run index_refresh first.")
            if catalog.LEVEL[row["tier"]] >= catalog.LEVEL[tier]:
                return {}
            if row["size"] > self.args.focus_mib * MIB:
                raise ValueError(
                    "Target %.2f MiB exceeds operator --focus-mib %d. Use snippets or adjust registration."
                    % (row["size"] / MIB, self.args.focus_mib)
                )
            return {row["path"]: tier}

    def launch(self, focus_args=None, verify=False):
        if self.active():
            return dict(self.status(), accepted=False)
        lock = WriterLock(self.db)
        try:
            lock.__enter__()
        except Busy:
            return dict(state="running", owner="another session", accepted=False, next=WAIT)
        try:
            if focus_args is not None and not self.db.is_file():
                raise ValueError(REFRESH)
            focus = self._target(**focus_args) if focus_args is not None else None
            if focus == {}:
                lock.__exit__(None, None, None)
                return {
                    "state": "ready",
                    "accepted": False,
                    "reason": "Already at requested detail or higher",
                }
            self.stop.clear()
            self.job = {
                "action": "focus" if focus else "refresh",
                "stage": "discovering",
                "committed": 0,
                "indexed": 0,
                "reused": 0,
            }
            self.started = time.monotonic()
            self.worker = threading.Thread(
                target=self._run, args=(lock, focus, verify), name="rtl-index"
            )
            self.worker.start()
        except BaseException:
            lock.__exit__(None, None, None)
            raise
        return dict(self.status(), accepted=True)

    def _inspect(self):
        if not self.db.exists() or not self.db.stat().st_size:
            return {"state": "empty", "next": REFRESH}
        with closing(sqlite3.connect(self.db.as_uri() + "?mode=ro", uri=True, timeout=0.25)) as db:
            if db.execute("PRAGMA user_version").fetchone()[0] != 9021:
                raise ValueError("Unrecognized or incomplete database. Use a fresh database path.")
            meta = dict(db.execute("SELECT * FROM meta"))
            if meta and meta.get("schema") != catalog.SCHEMA:
                raise ValueError(
                    "Outdated index format. Use a fresh database path and run index_refresh."
                )
            if meta and (meta.get("profile") != self.profile or meta.get("root") != str(self.root)):
                raise ValueError(
                    "Database belongs to another project, input selection or manual mode. Use a fresh path."
                )
            if meta.get("state") != "ready":
                return {"state": "interrupted", "next": REFRESH}
            return {
                "state": "ready",
                "built_utc": meta.get("built_utc"),
                "focused_utc": meta.get("focused_utc"),
            }

    def _freshness(self, offset):
        with self.reader() as r:
            chunk = list(
                r.db.execute(
                    "SELECT path,mtime,size FROM manifests UNION ALL "
                    "SELECT path,mtime,size FROM src LIMIT 257 OFFSET ?",
                    (offset,),
                )
            )
            stale = [row["path"] for row in chunk[:256] if changed(self.root, row)]
            return {
                "checked": min(256, len(chunk)),
                "offset": offset,
                "next_offset": offset + 256 if len(chunk) > 256 else None,
                "changed_count": len(stale),
                "examples": [s[:250] for s in stale[:8]],
                "scope": "This page only. Checks sizes and mtimes of known files and filelists. Refresh to discover additions.",
            }

    def status(self, wait_seconds=0, check=False, offset=0):
        if wait_seconds and self.active():
            self.worker.join(wait_seconds)
        if self.active():
            info = {
                "state": "running",
                "owner": "this session",
                "next": WAIT,
                "job": dict(self.job, elapsed_s=round(time.monotonic() - self.started, 2)),
            }
        else:
            try:
                lock = WriterLock(self.db)
                if lock.path.exists():
                    with lock:
                        info = self._inspect()
                        if check and info["state"] == "ready":
                            info["freshness"] = self._freshness(offset)
                else:
                    info = self._inspect()
            except Busy:
                info = {"state": "running", "owner": "another session", "next": WAIT}
            except (OSError, ValueError, sqlite3.Error) as exc:
                info = {"state": "error", "message": str(exc)[:400], "next": REFRESH}
            if self.job and info["state"] != "running":
                info["last_job_here"] = self.job
                if (
                    self.job.get("stage") in ("cancelled", "error")
                    and self.failed_at == self._version()
                ):
                    info["database_state"] = info["state"]
                    info.update(
                        state=self.job["stage"], message=self.job.get("message"), next=REFRESH
                    )
        try:
            directory = self.db.parent
            while not directory.exists() and directory != directory.parent:
                directory = directory.parent
            info.update(
                db_mib=round(self.db.stat().st_size / MIB, 3) if self.db.exists() else 0,
                free_mib=shutil.disk_usage(directory).free // MIB,
            )
        except OSError:
            pass
        info.update(memory())
        info.update(
            focus_cap_mib=self.args.focus_mib,
            checkpoint=self.args.checkpoint,
            automatic_uvm=not self.args.no_uvm_auto,
        )
        if not self.active():
            info["selection"] = {
                k: [s[:150] for s in getattr(self.args, k)[:6]]
                for k in ("source", "filelist", "scripts", "structure", "detail", "exclude")
                if getattr(self.args, k)
            }
            info["scan_root"] = not (self.args.source or self.args.filelist)
        return info

    def _suggest(self, r, name, args, out):
        # Return machine-usable follow-ups even when a partial trace has zero steps.
        if name == "debug_start":
            for item in out["focus_candidates"]:
                item["within_cap"] = item["bytes"] <= self.args.focus_mib * MIB
            if out["focus_candidates"]:
                out["index_hint"] = (
                    "For relevant leads only: index_focus(file,tier) if within_cap, wait for ready, then retry. Otherwise search_file."
                )
            return
        if name not in ("signal", "hierarchy"):
            return
        need = "full" if name == "signal" else "map"
        modules = {args["module"]}
        if name == "signal":
            modules.update(v["child"] for v in out["steps"] if v.get("child"))
        else:
            if not args.get("parents"):
                modules.update(
                    v["target"] for v in out["edges"] if v["level"] < args.get("depth", 2)
                )
        targets = {}
        for module in sorted(modules, key=lambda m: (m != args["module"], m)):
            for row in r.db.execute(
                "SELECT s.path,s.tier,s.size FROM fact f JOIN src s ON s.id=f.fid "
                "WHERE f.kind IN ('module','interface') AND f.name=? LIMIT 6",
                (module,),
            ):
                if catalog.LEVEL[row["tier"]] < catalog.LEVEL[need]:
                    targets[row["path"]] = {
                        "module": module,
                        "file": row["path"],
                        "tier": need,
                        "MiB": round(row["size"] / MIB, 3),
                        "within_cap": row["size"] <= self.args.focus_mib * MIB,
                    }
                if len(targets) >= 6:
                    break
            if len(targets) >= 6:
                break
        if targets:
            out["focus_candidates"] = list(targets.values())
            out["next"] = (
                "Call index_focus with one candidate's file and tier if within_cap. Wait for ready, then retry. Above cap use search_file and snippet."
            )
            out["notes"] = [
                s for s in out["notes"] if "--detail" not in s and "--structure" not in s
            ]
        if name == "signal" or args.get("parents"):
            out["coverage"] = (
                "Unknown parents may be missing. Only mapped files supply instances, only full files supply bindings."
            )

    def _stale_evidence(self, r, out):
        paths = {}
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
                if "file" in row:
                    paths[row["file"]] = True
        stale = []
        for path in list(paths)[:8]:
            row = r.db.execute("SELECT path,size,mtime FROM src WHERE path=?", (path,)).fetchone()
            if row is None or changed(self.root, row):
                stale.append(path)
        if stale:
            out["stale_files"] = stale
            out["next"] = (
                "Source metadata changed. Do not rely on this answer. Run index_refresh and retry."
            )

    def call(self, name, args, query):
        if name == "index_status":
            return self.status(**args)
        if name == "index_refresh":
            return self.launch(**args)
        if name == "index_focus":
            return self.launch(focus_args=args)
        if name == "index_cancel":
            if not self.active():
                return dict(self.status(), cancel_requested=False)
            self.stop.set()
            return dict(self.status(), cancel_requested=True)
        status = self.status()
        if status.get("database_state", status["state"]) != "ready":
            return status
        with self.reader() as r:
            out = query(r, name, args)
            self._suggest(r, name, args, out)
            if name not in ("search_file", "snippet"):
                self._stale_evidence(r, out)
            if status["state"] != "ready":
                out["last_job_warning"] = status["state"]
            return out
