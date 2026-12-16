"""Test-rooted factory and topology candidates never imply observed UVM behavior."""

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from navigate import Reader
from protocol import MAX_BYTES, invoke


TOOL = Path(__file__).resolve().parents[1] / "lens.py"
DESIGN = """\
class drv extends uvm_driver #(txn); endclass
class env extends uvm_env;
    function void build_phase(uvm_phase phase);
        d = drv::type_id::create(.parent(this), .name("d0"));
    endfunction
endclass
class base_test extends uvm_test;
    function void build_phase(uvm_phase phase);
        my_env = env::type_id::create("dut", this);
    endfunction
endclass
class smoke extends base_test;
    function void build_phase(uvm_phase phase);
        if (enable_dbg) drv::type_id::set_type_override(dbg::get_type());
        factory.set_type_override_by_type(drv::get_type(), alt::get_type());
        set_type_override("alt", "dbg");
        set_type_override("dbg", "drv");
        super.build_phase(phase);
    endfunction
endclass
class unrelated extends base_test;
    function void build_phase(uvm_phase phase);
        drv::type_id::set_type_override(unrelated_drv::get_type());
    endfunction
endclass
class instance_test extends base_test;
    function void build_phase(uvm_phase phase);
        set_inst_override_by_type("dut.*",drv::get_type(), other::get_type());
    endfunction
endclass
class dynamic_test extends base_test;
    function void build_phase(uvm_phase phase);
        drv::type_id::set_type_override(selected_type);
    endfunction
endclass
class generated_test extends uvm_test;
    function void build_phase(uvm_phase phase);
        foreach (arr[i]) arr[i] = env::type_id::create($sformatf("e%0d", i), this);
        seq = packet::type_id::create("pkt");
        bad = env::type_id::create("external", other);
    endfunction
endclass
class self_env extends uvm_env;
    function void build_phase(uvm_phase phase);
        child = self_env::type_id::create("child",this);
    endfunction
endclass
class recursive_test extends uvm_test;
    function void build_phase(uvm_phase phase);
        e = self_env::type_id::create("e",this);
    endfunction
endclass
class loopA extends loopB; endclass
class loopB extends loopA; endclass
class no_base extends not_indexed; endclass
class foreign extends not_indexed_pkg::base_test; endclass
class qualified_test extends uvm_pkg::uvm_test; endclass
package p; class duplicate extends uvm_test; endclass endpackage
package q; class duplicate extends uvm_test; endclass endpackage
"""


class UVMViews(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        root = Path(temp.name)
        (root / "factory.sv").write_text(DESIGN, encoding="utf-8")
        many = "\n".join(f'set_type_override("drv", "d{i}");' for i in range(50))
        creates = "\n".join(f'e{i}=env::type_id::create("e{i}",this);' for i in range(80))
        (root / "wide.sv").write_text(
            "class wide_test extends uvm_test;\nfunction void build_phase(uvm_phase phase);\n"
            + many
            + "\n"
            + creates
            + "\nendfunction\nendclass\n",
            encoding="utf-8",
        )
        db = root / "test.db"
        subprocess.check_output(
            [sys.executable, "-I", "-B", str(TOOL), "index", "--root", str(root), "--db", str(db)]
        )
        cls.reader = Reader(db)
        cls.addClassCleanup(cls.reader.db.close)

    def ask(self, test, view="effective_type", **args):
        return invoke(self.reader, "uvm", dict(test=test, view=view, **args))

    def test_paths_use_literal_instance_names_and_named_arguments(self):
        result = self.ask("smoke", "topology")
        self.assertEqual(result["test_classes"], ["smoke", "base_test"])
        self.assertEqual(result["definitions"][0]["name"], "smoke")
        self.assertEqual(result["definitions"][0]["file"], "factory.sv")
        self.assertEqual(
            [r["path_candidate"] for r in result["items"]],
            ["uvm_test_top.dut", "uvm_test_top.dut.d0"],
        )
        self.assertTrue(
            all(row["file"] == "factory.sv" and row["basis"] for row in result["items"])
        )
        self.assertEqual(result["items"][1]["line"], 4)
        self.assertIn("runtime", result["boundary"])

    def test_conditional_conflicting_and_cyclic_overrides_are_candidates(self):
        smoke = self.ask("smoke")
        drv = smoke["items"][1]
        self.assertEqual(drv["status"], "candidates")
        self.assertCountEqual(drv["candidates"], ["drv", "alt", "dbg"])
        self.assertTrue(all(row["scope"] == "smoke" for row in smoke["evidence"]))
        self.assertNotIn("unrelated_drv", json.dumps(smoke))
        self.assertEqual(self.ask("base_test")["items"][1]["candidates"], ["drv"])
        self.assertCountEqual(
            self.ask("unrelated")["items"][1]["candidates"], ["drv", "unrelated_drv"]
        )

    def test_instance_and_dynamic_registrations_are_not_resolved(self):
        for test, form in (("instance_test", "instance"), ("dynamic_test", "dynamic")):
            result = self.ask(test)
            self.assertEqual(result["evidence"][0]["form"], form)
            self.assertEqual(result["items"][1]["status"], "unknown")
            self.assertEqual(result["items"][1]["candidates"], ["drv"])

    def test_names_parents_and_objects_have_no_invented_paths(self):
        result = self.ask("generated_test", "topology")
        self.assertEqual(len(result["items"]), 3)
        for item in result["items"]:
            self.assertEqual(item["status"], "unknown")
            self.assertNotIn("path_candidate", item)

    def test_invalid_test_or_scope(self):
        self.assertEqual(self.ask("qualified_test")["status"], "candidates")
        for test, reason in (
            ("duplicate", "ambiguous"),
            ("loopA", "unknown"),
            ("no_base", "unknown"),
            ("foreign", "unknown"),
            ("env", "unknown"),
            ("not_a_test", "not_found"),
            ("uvm_test", "unknown"),
        ):
            result = self.ask(test)
            self.assertEqual(result["status"], reason, test)
            self.assertEqual(result["items"], [])
        for args in (
            {"test": "smoke"},
            {"view": "topology"},
            {"test": "*", "view": "topology"},
            {"test": "smoke", "view": "topology", "kind": "create"},
        ):
            with self.assertRaises(ValueError):
                invoke(self.reader, "uvm", args)

    def test_limits_and_recursive_create(self):
        cyc = self.ask("recursive_test", "topology")
        self.assertTrue(cyc["truncated"])
        self.assertEqual(len(cyc["items"]), 2)
        small = self.ask("smoke", limit=1)
        self.assertTrue(small["truncated"])
        self.assertEqual(len(small["items"]), 1)
        wide = self.ask("wide_test", limit=40)
        self.assertTrue(wide["truncated"])
        self.assertEqual(wide["items"][0]["status"], "unknown")
        self.assertLessEqual(len(wide["evidence"]), 16)
        self.assertLessEqual(len(json.dumps(wide).encode()), MAX_BYTES)
        self.assertNotIn("next_offset", wide)
