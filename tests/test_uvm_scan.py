"""Check UVM candidates, not the runtime topology of a simulated design."""

import unittest
from unittest.mock import patch

from lex_sv import tokenize
from uvm_scan import extract


class TestUVMScan(unittest.TestCase):
    def scan(self, sv):
        tokens, lines = tokenize(sv)
        rows = list(extract(tokens))
        self.sites = []
        for kind, scope, name, target, detail, i, j in rows:
            self.assertTrue(0 <= i <= j < len(tokens))
            self.sites.append((kind, lines[i], lines[j]))
            self.assertTrue(all(isinstance(v, str) for v in (scope, name, target, detail)))
        self.rows = rows
        return [r[:4] for r in rows]

    def test_class_and_calls(self):
        got = self.scan("""package test_pkg;
        typedef class sibling;
        class env #(type T=logic) extends base_pkg::base #(T);
          extern virtual function void build_phase(uvm_phase phase);
          uvm_analysis_port #(tr) ap;
        endclass
        function void env#(T)::build_phase(uvm_phase phase);
          foreach (axi[i]) axi[i] =
            agt#(T)::type_id::create($sformatf("a%0d", i), this);
          cfg[ch][w]=fld::type_id::create({inst,"_cfg"});
          foo = new();
          if (active()) axi[i].mon.ap.connect(sb.axi_in);
        endfunction
        endpackage""")
        self.assertIn(("class", "test_pkg", "env", "base"), got)
        self.assertEqual(sum(r[0] == "class" for r in got), 1)
        self.assertEqual(got.count(("method", "env", "build_phase", "function")), 2)
        self.assertIn(("field", "env", "ap", "uvm_analysis_port"), got)
        self.assertIn(("create", "env", "axi[i]", "agt#(T)"), got)
        self.assertIn(("create", "env", "cfg[ch][w]", "fld"), got)
        self.assertIn(("create", 8, 9), self.sites)
        self.assertIn(("connect", "env", "axi[i].mon.ap", "sb.axi_in"), got)
        self.assertEqual(sum(r[0] == "create" for r in got), 2)

    def test_config(self):
        got = self.scan("""module tb;
          uvm_pkg::uvm_config_db#(virtual axi_if)::set(null,"uvm_test_top.env",
             $sformatf("axi_vif%0d",p),axi[p]);
          run_test("my_test");
        endmodule
        class drv extends uvm_driver #(tr);
          function void build_phase(uvm_phase phase);
            if(!uvm_config_db#(virtual axi_if)::get(this,"","vif",vif))
               `uvm_fatal("ERR","no vif")
            uvm_config_db#(int unsigned)::set(.value(x), .inst_name(path),
                                             .field_name("cnt"), .cntxt(this));
          endfunction
        endclass""")
        self.assertIn(("config_set", "tb", '$sformatf("axi_vif%0d",p)', '"uvm_test_top.env"'), got)
        self.assertIn(("config_get", "drv", "vif", '""'), got)
        self.assertIn(("config_set", "drv", "cnt", "path"), got)
        self.assertIn(("run_test", "tb", "my_test", ""), got)
        self.assertIn("virtual axi_if", self.rows[0][4])

    def test_factory(self):
        got = self.scan("""class test extends uvm_test;
          function void build_phase(uvm_phase phase);
            orig::type_id::set_type_override(child::get_type());
            set_inst_override_by_type("*.mon", a::get_type(), b::get_type());
            f.set_inst_override_by_type(m::get_type(), n::get_type(), "*.u");
            f.set_inst_override_by_name("driver", "override_driver", "*.drv");
          endfunction
          function base make_vseq();
            return seq::type_id::create("smoke");
          endfunction
        endclass""")
        for a, b in [("orig", "child"), ("a", "b"), ("m", "n"), ("driver", "override_driver")]:
            self.assertIn(("override", "test", a, b), got)
        self.assertIn(("create", "test", "return", "seq"), got)

    def test_sequence_and_ports(self):
        got = self.scan("""class seq extends uvm_sequence#(tr);
          `uvm_declare_p_sequencer(vseqr)
          task body;
            sub.start(p_sequencer.axi[i],this);
            `uvm_do_on_with(req, p_sequencer.apb, {data == 3;})
            start_item(item); finish_item(item);
          endtask
        endclass
        class drv extends uvm_driver #(tr);
          task run_phase(uvm_phase phase);
            seq_item_port.get_next_item(req);
            seq_item_port.item_done();
            ap.write(req);
          endtask
        endclass""")
        self.assertIn(("field", "seq", "p_sequencer", "vseqr"), got)
        self.assertIn(("start", "seq", "sub", "p_sequencer.axi[i]"), got)
        self.assertIn(("start", "seq", "req", "p_sequencer.apb"), got)
        self.assertIn(("start_item", "seq", "item", ""), got)
        self.assertIn(("finish_item", "seq", "item", ""), got)
        self.assertIn(("receive", "drv", "seq_item_port", "req"), got)
        self.assertIn(("send", "drv", "seq_item_port", ""), got)
        self.assertIn(("send", "drv", "ap", "req"), got)

    def test_partial_files(self):
        self.assertEqual(self.scan("module m; // class M;\n logic a; endmodule"), [])
        self.assertEqual(self.scan("typedef class C; // run_test();"), [])
        self.assertEqual(self.scan("class A; function void a(); p.connect(")[-1][2], "a")

    def test_separate_parameterized_extern_files(self):
        decl = self.scan("""package p;
        class agent #(type T=int, type U=box#(T)) extends p::base#(T,U);
          `uvm_component_param_utils(agent#(T,U))
          extern virtual function void connect_phase(uvm_phase phase);
        endclass endpackage""")
        self.assertIn(("class", "p", "agent", "base"), decl)
        method = ("method", "agent", "connect_phase", "function")
        self.assertIn(method, decl)
        body = self.scan("""function void agent#(T,U)::connect_phase(uvm_phase phase);
          src[a[idx]].ap.connect(.provider(sinks[idx].imp)); other.connect(dst);
        endfunction
        task seq#(T)::body(); `uvm_do_on(req, sqr[i]) endtask""")
        self.assertIn(method, body)
        self.assertIn(("connect", "agent", "src[a[idx]].ap", "sinks[idx].imp"), body)
        self.assertIn(("connect", "agent", "other", "dst"), body)
        self.assertEqual(self.sites.count(("connect", 2, 2)), 2)
        self.assertIn(("start", "seq", "req", "sqr[i]"), body)

    def test_named_mixed_and_macro_args(self):
        rows = self.scan("""class env;
        function void build_phase(uvm_phase phase);
          uvm_pkg::uvm_config_db#(virtual bus_if#(WIDTH,COUNT))::set(this,
             .field_name(`BUS_KEY), .value(get_vif(i,j)),
             .inst_name($sformatf("agt[%0d]", i)));
          if (!uvm_config_db#(item#(A,B))::get(
             this, "", .value(obj), .field_name("key")))
             `uvm_error("CFG", "run_test(fake) .connect(noop)")
          `uvm_info("CFG", "uvm_config_db#(int)::set(a,b,c,d)", UVM_DEBUG)
        endfunction endclass""")
        self.assertIn(("config_set", "env", "`BUS_KEY", '$sformatf("agt[%0d]",i)'), rows)
        self.assertIn(("config_get", "env", "key", '""'), rows)
        self.assertIn(("config_set", 3, 5), self.sites)
        self.assertIn(("config_get", 6, 7), self.sites)
        self.assertEqual(
            [r[0] for r in rows], ["class", "method", "config_set", "config_get", "report"]
        )
        self.assertIn(("report", "env", "CFG", "`uvm_error"), rows)

    def test_named_overrides(self):
        got = self.scan("""class smoke extends uvm_test;
         function void build_phase(uvm_phase phase);
          drv#(T)::type_id::set_inst_override(
             .inst_path("env.*"), .override_type(dbg#(T)::type_id::get()));
          factory.set_inst_override_by_type(
             .full_inst_path("*.agt"), .override_type(b::get_type()),
             .original_type(a::get_type()));
          f.set_inst_override_by_name("old", .full_inst_path(path),
                                      .override_type_name("new"));
          this.set_inst_override_by_type(path, .override_type(y::get_type()),
                                                .original_type(x::get_type()));
          f.set_type_override_by_type(.replace(1), .original_type(ra::get_type()),
                                      .override_type(rb::get_type()));
         endfunction endclass""")
        self.assertEqual(
            [r[2:] for r in got if r[0] == "override"],
            [("drv#(T)", "dbg#(T)"), ("a", "b"), ("old", "new"), ("x", "y"), ("ra", "rb")],
        )

    def test_no_named_port_false_calls(self):
        self.assertEqual(
            self.scan("""module rtl;
          import pkg::*;
          sub u(.start(a), .connect(b), .write(c), .get(d), .run_test(go),
                .set_type_override(x), .finish_item(hold));
          function void run_test(input int x); endfunction
          // run_test("not a call")
        endmodule"""),
            [],
        )
        got = self.scan("""class helper;
          extern function void set_type_override_by_type(int a,int b);
          function void run_test(); endfunction
          function void write(int a); endfunction
        endclass""")
        self.assertEqual([r[0] for r in got], ["class", "method", "method", "method"])

    def test_plain_rtl_does_not_build_delimiter_map(self):
        with patch("uvm_scan._pairs", side_effect=AssertionError("unnecessary pair map")):
            self.assertEqual(
                self.scan("module m; import p::*; " + "assign v = p::x[0]; " * 1000 + "endmodule"),
                [],
            )


if __name__ == "__main__":
    unittest.main()
