"""Project cache limits, isolation, cooperative cancellation and checkpoints."""

import argparse
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

import catalog
from navigate import Reader
from managed import Project
from protocol import handle, invoke
from writer_lock import Busy, WriterLock


class Jobs(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "src"
        self.root.mkdir()
        self.db = self.base / "index.db"
        for name in ("a", "b", "c"):
            (self.root / (name + ".v")).write_text(
                "module " + name + "(input d,output q); assign q=d; endmodule\n"
            )
        self.p = self.project()

    def project(self, **params):
        base = dict(
            db=self.db,
            root=self.root,
            source=[],
            filelist=[],
            scripts=[],
            exclude=[],
            incdir=[],
            paths="root",
            structure=[],
            detail=[],
            max_mib=None,
            no_uvm_auto=False,
            mode="units",
            verify=False,
            rebuild=False,
            focus_mib=1,
            checkpoint=1,
        )
        p = Project(argparse.Namespace(**dict(base, **params)))
        self.addCleanup(p.close)
        return p

    def finish(self, p=None, state="ready"):
        result = invoke(p or self.p, "index_status", {"wait_seconds": 8})
        self.assertEqual(result["state"], state, result)
        return result

    def refresh(self, p=None, **kwargs):
        run = invoke(p or self.p, "index_refresh", kwargs)
        self.assertTrue(run["accepted"], run)
        return self.finish(p)

    def test_annotations_and_schema(self):
        specs = handle({"method": "tools/list"}, self.p)["tools"]
        self.assertEqual(
            {t["name"] for t in specs if not t["annotations"]["readOnlyHint"]},
            {"index_cancel", "index_refresh", "index_focus"},
        )
        for tool, args in [
            ("index_status", {"wait_seconds": 9}),
            ("index_focus", {"tier": "units", "file": "a.v"}),
            ("project_files", {"limit": True}),
            ("index_refresh", {"verify": 1}),
            ("index_status", {"offset": -1}),
            ("index_cancel", {"pid": 1234}),
        ]:
            with self.assertRaises(ValueError):
                invoke(self.p, tool, args)
        self.assertEqual(invoke(self.p, "overview", {})["state"], "empty")
        self.assertFalse(self.db.exists())

    def test_old_wiring_requires_a_fresh_index(self):
        self.refresh()
        with closing(sqlite3.connect(str(self.db))) as db:
            db.execute("UPDATE meta SET v='6' WHERE k='schema'")
            db.commit()
        with self.assertRaisesRegex(ValueError, "outdated"):
            Reader(self.db)
        self.assertIn("fresh database path", self.finish(state="error")["message"])
        with self.assertRaisesRegex(ValueError, "schema"):
            catalog.index(self.p.args, profile=self.p.profile)
        with closing(sqlite3.connect(str(self.db))) as db:
            self.assertEqual(db.execute("SELECT v FROM meta WHERE k='schema'").fetchone()[0], "6")

    def test_virtual_handle_does_not_block_interface_focus_or_create_fake_sites(self):
        (self.root / "driver.sv").write_text(
            "class drv;\nvirtual interface bus_if vif;\nendclass\n"
        )
        (self.root / "bus.sv").write_text(
            "interface bus_if;\nassert property (a |-> b);\nendinterface\n"
            "bind bus_if bus_check probe(.*);\n"
        )
        p = self.project(no_uvm_auto=True)
        self.refresh(p)
        self.assertEqual(invoke(p, "overview", {})["issues"], 0)
        rows = invoke(p, "find", dict(name="bus_if", kind="interface"))["items"]
        self.assertEqual([(r["file"], r["tier"]) for r in rows], [("bus.sv", "units")])
        for tier in ("map", "full"):
            self.assertTrue(invoke(p, "index_focus", dict(module="bus_if", tier=tier))["accepted"])
            self.finish(p)
            bindings = invoke(p, "uvm", dict(kind="bind_directive", name="bus_if"))["items"]
            self.assertEqual([(r["target"], r["line"]) for r in bindings], [("bus_check", 4)])
            self.assertEqual(invoke(p, "find", dict(kind="bind"))["items"], [])
            assertions = invoke(p, "uvm", dict(kind="assertion"))["items"]
            self.assertEqual(
                [(r.get("name"), r["line"]) for r in assertions],
                [(None, 2)] if tier == "full" else [],
            )

    def test_target_disambiguation_and_cap(self):
        (self.root / "copy.v").write_text("module a; endmodule\n")
        (self.root / "huge.v").write_bytes(
            b"module huge;\n" + b"// abc\n" * 160000 + b"endmodule\n"
        )
        self.refresh()
        for kw in (
            {"module": "a"},
            {"module": "huge"},
            {"file": "*.v"},
            {"file": "a.v", "module": "a"},
            {},
        ):
            with self.assertRaises(ValueError):
                invoke(self.p, "index_focus", dict(kw, tier="map"))
        self.assertFalse(
            invoke(self.p, "hierarchy", {"module": "huge"})["focus_candidates"][0]["within_cap"]
        )
        with patch.object(
            catalog.Sources, "scan", side_effect=AssertionError("Unwanted tree walk")
        ):
            invoke(self.p, "index_focus", {"file": "a.v", "tier": "full"})
            self.finish()
        self.assertFalse(invoke(self.p, "index_focus", {"file": "a.v", "tier": "map"})["accepted"])
        response = invoke(self.p, "project_files", {"tier": "full"})
        self.assertEqual([x["file"] for x in response["items"]], ["a.v"])

    def test_wrong_profile_and_manual_writer_blocked(self):
        self.refresh()
        other = self.project(source=["a.v"])
        self.finish(other, "error")
        invoke(other, "index_refresh", {})
        self.finish(other, "error")
        with self.assertRaises(ValueError):
            catalog.index(self.p.args)
        self.assertEqual(len(invoke(self.p, "find", {"kind": "module"})["items"]), 3)

    def test_filelist_missing_preserves_old_selection(self):
        header = self.root / "files.f"
        header.write_text("a.v\nb.v\n")
        p = self.project(filelist=["files.f"], source=["c.v"])
        self.refresh(p)
        header.unlink()
        self.assertIn(
            "files.f", invoke(p, "index_status", {"check": True})["freshness"]["examples"]
        )
        invoke(p, "index_refresh", {})
        status = self.finish(p, "error")
        self.assertEqual(status["database_state"], "ready")
        self.assertEqual(len(invoke(p, "project_files", {})["items"]), 3)

    def test_missing_inputs_rejected_before_server_start(self):
        for name in ("filelist", "incdir", "source", "scripts"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.project(**{name: ["missing"]})
        self.assertFalse(self.db.exists())

    def test_cancel_and_resume_and_second_writer(self):
        other = self.project()
        arrived, release = threading.Event(), threading.Event()
        orig = catalog.write_facts

        def pause(db, fid, source):
            if fid == 2:
                arrived.set()
                release.wait(5)
            orig(db, fid, source)

        with patch.object(catalog, "write_facts", pause):
            try:
                invoke(self.p, "index_refresh", {})
                self.assertTrue(arrived.wait(4))
                self.assertEqual(invoke(self.p, "index_status", {})["job"]["committed"], 1)
                self.assertEqual(invoke(self.p, "find", {})["state"], "running")
                self.assertFalse(invoke(self.p, "index_refresh", {})["accepted"])
                self.assertFalse(invoke(other, "index_refresh", {})["accepted"])
                self.assertFalse(invoke(other, "index_cancel", {})["cancel_requested"])
                self.assertEqual(invoke(other, "index_status", {})["owner"], "another session")
                with self.assertRaises(Busy):
                    with WriterLock(self.db):
                        self.fail("writer lock ignored")
                self.assertTrue(invoke(self.p, "index_cancel", {})["cancel_requested"])
            finally:
                release.set()
            self.assertEqual(self.finish(state="cancelled")["database_state"], "interrupted")
        self.finish(other, "interrupted")
        done = self.refresh(other)["last_job_here"]
        self.assertEqual((done["indexed"], done["reused"]), (2, 1))
        self.finish(self.p)
        self.assertEqual(len(invoke(other, "find", {"kind": "module"})["items"]), 3)

    def test_focus_failure_is_atomic(self):
        self.refresh()
        with patch.object(catalog, "write_facts", side_effect=OSError("Simulated storage fault")):
            invoke(self.p, "index_focus", {"file": "b.v", "tier": "full"})
            last = self.finish(state="error")
        self.assertEqual(last["database_state"], "ready")
        self.assertIn("storage fault", last["message"])
        self.assertEqual(invoke(self.p, "find", {"name": "b"})["items"][0]["tier"], "units")
        invoke(self.p, "index_focus", {"file": "b.v", "tier": "full"})
        self.finish()
        self.assertEqual(
            invoke(self.p, "signal", {"module": "b", "signal": "q"})["steps"][0]["detail"], "d"
        )

    def test_changed_metadata_and_same_timestamp(self):
        self.refresh()
        path = self.root / "a.v"
        prev = path.stat()
        path.write_bytes(path.read_bytes().replace(b"module a", b"module z"))
        os.utime(path, ns=(prev.st_atime_ns, prev.st_mtime_ns))
        self.assertFalse(
            invoke(self.p, "index_status", {"check": True})["freshness"]["changed_count"]
        )
        self.assertEqual(self.refresh(verify=True)["last_job_here"]["indexed"], 1)
        self.assertTrue(invoke(self.p, "find", {"name": "z"})["items"])
        path.write_bytes(path.read_bytes() + b"\n")
        old = invoke(self.p, "find", {"name": "z"})
        self.assertEqual(old["stale_files"], ["a.v"])
        self.assertIn("index_refresh", old["next"])
        with self.assertRaisesRegex(ValueError, "changed"):
            invoke(self.p, "index_focus", {"module": "z", "tier": "map"})
        path.unlink()
        self.refresh()
        self.assertFalse(invoke(self.p, "find", {"name": "z"})["items"])

    def test_automatic_poll_is_opt_in_paged_and_rate_limited(self):
        for i in range(258):
            (self.root / ("d%d.v" % i)).write_text("module d%d; endmodule\n" % i)
        p = self.project(auto_refresh=True, checkpoint=0)
        self.assertEqual(invoke(p, "overview", {})["state"], "empty")
        self.refresh(p)
        with p.reader() as reader:
            path = reader.db.execute("SELECT path FROM src LIMIT 1 OFFSET 257").fetchone()[0]
        (self.root / path).write_text("module changed_by_user; endmodule\n")
        first = invoke(p, "overview", {})
        self.assertEqual(first["freshness"]["status"], "partial")
        self.assertEqual(p.poll_offset, 256)
        p.poll_after = float("inf")
        self.assertNotIn("trigger", invoke(p, "overview", {}))
        self.assertEqual(p.poll_offset, 256)
        p.poll_after = 0
        result = invoke(p, "overview", {})
        self.assertEqual(result["trigger"], "auto_refresh")
        self.assertEqual(result["freshness"]["examples"], [path])
        self.assertEqual(self.finish(p)["last_job_here"]["indexed"], 1)
        self.assertTrue(invoke(p, "find", {"name": "changed_by_user"})["items"])
        self.assertEqual(p.poll_offset, 0)

    def test_automatic_refresh_follows_a_known_filelist(self):
        manifest = self.root / "design.f"
        manifest.write_text("a.v\n")
        p = self.project(auto_refresh=True, filelist=["design.f"])
        self.refresh(p)
        manifest.write_text("a.v\nb.v\n")
        self.assertEqual(invoke(p, "overview", {})["trigger"], "auto_refresh")
        self.finish(p)
        self.assertTrue(invoke(p, "find", {"name": "b"})["items"])
        tool = next(t for t in handle({"method": "tools/list"}, p)["tools"] if t["name"] == "find")
        self.assertFalse(tool["annotations"]["readOnlyHint"])

    def test_no_foreign_database_edits(self):
        c = sqlite3.connect(str(self.db))
        with c:
            c.execute("CREATE TABLE unrelated(test TEXT)")
            c.execute("INSERT INTO unrelated VALUES('unchanged')")
        c.close()
        before = self.db.read_bytes()
        invoke(self.p, "index_refresh", {})
        self.finish(state="error")
        self.assertEqual(self.db.read_bytes(), before)
