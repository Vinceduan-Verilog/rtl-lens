"""Source walks should only follow real RTL names, including in control paths."""

from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import debug_rtl
from lex_sv import has_xz_literal, identifiers, tokenize
from navigate import Reader, names
from protocol import invoke

TOOL = Path(__file__).resolve().parents[1]
DESIGN = """
module leaf (input d, output q);
    assign q = d;
endmodule
module host(input logic x, input logic en, output logic y);
    wire b0, d0, shA, FF, z;
    assign b0 = x;
    assign d0 = x;
    assign shA = x;
    assign FF = x;
    assign z = x;
    leaf u_const (.d(1'b0), .q(tied));
    leaf u_real (.d(b0), .q(real_out));
    leaf u_expr (.d({1'b0, en, 'd0, 4'shA, 8'h FF}), .q(test_out));
    assign y = en ? 'd0 : 1'b0;
    always_comb begin
        if (en == 1'b0) flagged = x;
    end
    assign actual = d0;
endmodule
"""


class SignalEvidence(unittest.TestCase):
    def build(self, design=DESIGN):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "host.sv").write_text(design, encoding="utf-8")
        db = root / "index.db"
        subprocess.run(
            [
                sys.executable,
                "-B",
                "-I",
                str(TOOL / "lens.py"),
                "index",
                "--root",
                str(root),
                "--db",
                str(db),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=True,
        )
        r = Reader(db)
        self.addCleanup(r.db.close)
        return r

    def test_net_names_in_rhs_and_hints(self):
        text = (
            """1'b0 | 'd0 | 16'shdead | 'h A5_F0 | 4'bxx01 | 'z | bx | bus$1 | b0 | "ignore me" """
        )
        self.assertEqual(names(text), ["bx", "bus$1", "b0"])
        self.assertEqual(debug_rtl._names(text), ["bx", "bus$1", "b0"])

    def test_bindings_and_readers(self):
        r = self.build()
        wires = [
            tuple(x)
            for x in r.db.execute(
                "SELECT b.name, w.net FROM wiring w JOIN fact b ON b.id=w.site "
                "WHERE b.target='d' ORDER BY b.name,w.net"
            )
        ]
        self.assertEqual(wires, [("u_expr", "en"), ("u_real", "b0")])
        downstream = r.signal("host", "b0", readers=True, depth=1)["steps"]
        self.assertEqual([s["name"] for s in downstream], ["u_real"])
        self.assertEqual(
            [s["name"] for s in r.signal("host", "d0", readers=True, depth=1)["steps"]], ["actual"]
        )
        upstream = r.signal("host", "y", depth=4)["steps"]
        self.assertEqual([s["name"] for s in upstream], ["y"])
        self.assertIn(
            "flagged", [s["name"] for s in r.signal("host", "en", readers=True, depth=1)["steps"]]
        )
        self.assertEqual(
            [
                s["name"]
                for s in r.signal("host", "real_out", depth=6)["steps"]
                if s["kind"] == "driver"
            ],
            ["q", "b0"],
        )
        self.assertFalse(any(s["name"] == "b0" for s in r.signal("host", "tied", depth=6)["steps"]))

    def test_unknown_module_has_diagnostic(self):
        r = self.build()
        for readers in (True, False):
            out = invoke(r, "signal", dict(module="misspelled", signal="x", readers=readers))
            self.assertEqual(out["steps"], [])
            self.assertIn("No definition found for misspelled", out["notes"])
            self.assertNotIn(
                "No definition found for host", r.signal("host", "x", readers=readers)["notes"]
            )

    def test_spaced_numbers_in_rhs_controls_and_ports(self):
        r = self.build("""module leaf(input [15:0] d); endmodule
module host(input x, z, a, input [7:0] data);
    leaf c (.d({8'h 0a, 4'sb 10xz, 4'b 10zz}));
    wire [3:0] q = {2'b 1x, 2'b 1z};
    always_comb if (data == 8'h 0a) gated = 1'b0;
    assign live = {x, z, a};
endmodule""")
        self.assertEqual(r.db.execute("SELECT count(*) FROM wiring").fetchone()[0], 0)
        for signal in ("a", "x", "z"):
            refs = r.signal("host", signal, readers=True, depth=1)["steps"]
            self.assertEqual([s["name"] for s in refs], ["live"])
        clues = debug_rtl.candidates(r, "host", ["xprop"], ["x", "z"], limit=20)
        q = next(c for c in clues if c["signal"] == "q")
        self.assertIn("X/Z literal", q["reason"])
        self.assertNotIn("RHS uses", q["reason"])

    def test_type_cast_and_field_are_not_local_nets(self):
        r = self.build("""package types; typedef logic [7:0] ready; endpackage
module leaf(input [7:0] d); endmodule
module host(input ready, input [7:0] payload);
    typedef struct packed {logic ready;} state_t;
    state_t bus;
    leaf u (.d(types::ready'(payload)));
    assign casted = types::ready'(payload);
    assign member = bus.ready;
    assign direct = ready;
endmodule""")
        self.assertEqual([w[0] for w in r.db.execute("SELECT net FROM wiring")], ["payload"])

        def readers(net):
            return sorted(s["name"] for s in r.signal("host", net, readers=True, depth=1)["steps"])

        self.assertEqual(readers("ready"), ["direct"])
        self.assertEqual(readers("payload"), ["casted", "u"])
        self.assertEqual(readers("bus"), ["member"])
        clues = debug_rtl.candidates(r, "host", ["stall"], ["ready"], limit=20)
        for c in clues:
            if c["signal"] in ("casted", "member"):
                self.assertNotIn("RHS uses ready", c["reason"])

    def test_unknown_digits_and_quoted_text(self):
        r = self.build(r"""module host;
    assign label_a = "8'hX";
    assign label_b = "quoted \" 'z";
    assign unknown_data = 16'h xF;
    assign high_z = 8'h?F;
endmodule""")
        clues = debug_rtl.candidates(r, "host", ["xprop"], [], limit=20)
        self.assertEqual(
            {c["signal"] for c in clues if "X/Z literal" in c["reason"]}, {"unknown_data", "high_z"}
        )
        self.assertFalse(has_xz_literal("1'b0 ? x : z"))
        self.assertTrue(has_xz_literal("""{"'0", 'Z}"""))

    def test_both_ternary_arms_survive_a_based_condition(self):
        r = self.build("""module leaf(input d); endmodule
module host(input b0, d0, data, q);
    leaf u1 (.d(1'b0 ? b0 : d0));
    leaf u2 (.d('d0 ? data : q));
    leaf u3 (.d(4'b10?1));
endmodule""")
        for signal, instance in (("b0", "u1"), ("d0", "u1"), ("data", "u2"), ("q", "u2")):
            refs = r.signal("host", signal, readers=True, depth=1)["steps"]
            self.assertEqual([s["name"] for s in refs], [instance])
            self.assertFalse(has_xz_literal(refs[0]["detail"]))
        self.assertTrue(has_xz_literal(r.find(kind="bind", name="u3")["items"][0]["detail"]))

    def test_rendered_expression_names(self):
        text = r"""{1.0e-6, 1ns, 0.5us, 2E+4, e, ns, x, z, bx, hFF, bus$0,
                  logic'(d), word_t'(q), 4'(n), pkg::CONST, line[i].ready, \foo.x }"""
        tokens, _ = tokenize(text)
        for expr in (text, " ".join(tokens), "".join(tokens)):
            self.assertEqual(
                identifiers(expr),
                ["e", "ns", "x", "z", "bx", "hFF", "bus$0", "d", "q", "n", "line", "i"],
            )
