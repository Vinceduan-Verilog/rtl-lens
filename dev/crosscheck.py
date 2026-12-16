"""Optional offline regression against one pinned public RTL file.

Usage: python3 -I -B dev/crosscheck.py /path/to/picorv32.v
Requires pyslang 11.0.0 only in the developer's environment. No downloads.
The input must be the exact upstream bytes (including LF line endings).
"""

import argparse
from collections import Counter
from contextlib import closing
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
COMMIT = "ef203c2b0a3fb793280f5114941416c425c5b461"
URL = f"https://raw.githubusercontent.com/YosysHQ/picorv32/{COMMIT}/picorv32.v"
SHA256 = "0836050971b3c6cdd28ac3b1e5719a67fb645161912bef1e472e63995ceb0622"
QUERIES = {
    "modules": "SELECT name FROM fact WHERE kind='module'",
    "ports": "SELECT scope,name,target FROM fact WHERE kind='port'",
    "instances": "SELECT scope,name,target FROM fact WHERE kind='instance'",
    "connections": (
        "SELECT b.scope,b.name,i.target,b.target,b.detail FROM fact b "
        "JOIN fact i ON i.id=b.owner WHERE b.kind='bind'"
    ),
}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def parse(sl, source):
    tree = sl.syntax.SyntaxTree.fromText(source)
    errors = [str(d.code) for d in tree.diagnostics if d.isError()]
    require(not errors, f"Syntax errors from pyslang: {errors}")
    return tree


def reference(sl, tree):
    """Count source sites in the selected branches, without elaborating generate."""
    facts = {key: Counter() for key in QUERIES}
    kind = sl.syntax.SyntaxKind

    def nodes(seq):
        # Commas appear as separate tokens in separated syntax lists.
        return (x for x in seq if not isinstance(x, sl.parsing.Token))

    def visit(node):
        if node.kind != kind.HierarchyInstantiation:
            return
        for inst in nodes(node.instances):
            site = (module, inst.decl.name.valueText, node.type.valueText)
            facts["instances"][site] += 1
            for port in nodes(inst.connections):
                require(port.kind == kind.NamedPortConnection, "Expected a named port")
                # All actuals in this fixture are single identifiers.
                pin = (port.name.valueText, str(port.expr).strip())
                facts["connections"][site + pin] += 1

    for member in tree.root.members:
        require(member.kind == kind.ModuleDeclaration, "Expected a module")
        module = member.header.name.valueText
        facts["modules"][(module,)] += 1
        direction = ""
        for port in nodes(member.header.ports.ports):
            require(port.kind == kind.ImplicitAnsiPort, "Expected an ANSI port declaration")
            direction = port.header.direction.valueText or direction
            facts["ports"][(module, port.declarator.name.valueText, direction)] += 1
        member.visit(visit)
    return facts


def active_text(sl, tree):
    printer = sl.syntax.SyntaxPrinter()
    printer.setIncludeSkipped(False).setIncludeDirectives(False)
    printer.setExpandMacros(True).setIncludeComments(False)
    return printer.print(tree.root).str()


def check_paths(reader):
    """Independent known answers use line numbers of the untouched public file."""
    from protocol import invoke

    def trace(module, signal):
        return invoke(reader, "signal", {"module": module, "signal": signal, "depth": 2})["steps"]

    steps = trace("picorv32_axi", "mem_axi_arvalid")
    require(
        any(
            step["kind"] == "bind"
            and step["line"] == 2632
            and step["name"] == "axi_adapter"
            and step["target"] == "mem_axi_arvalid"
            for step in steps
        )
        and any(
            step["kind"] == "driver"
            and step["line"] == 2777
            and step["scope"] == "picorv32_axi_adapter"
            and step["name"] == "mem_axi_arvalid"
            and step["detail"].replace(" ", "") == "mem_valid&&!mem_wstrb&&!ack_arvalid"
            for step in steps
        ),
        "Lost the AXI adapter binding or its continuous driver",
    )
    require(
        any(
            step["kind"] == "bind"
            and step["line"] == 314
            and step["child"] == "picorv32_pcpi_div"
            and step["target"] == "pcpi_rd"
            for step in trace("picorv32", "pcpi_div_rd")
        ),
        "Lost the renamed divider connection",
    )
    alternatives = {
        (step["child"], step["line"])
        for step in trace("picorv32", "pcpi_mul_ready")
        if step["kind"] == "bind" and step["target"] == "pcpi_ready"
    }
    require(
        alternatives == {("picorv32_pcpi_fast_mul", 283), ("picorv32_pcpi_mul", 296)},
        "Expected both generate alternatives with the same instance name",
    )


def index(text, raw=False):
    from navigate import Reader

    with TemporaryDirectory(prefix="rtl-lens-public-") as tmp:
        root = Path(tmp)
        db = root / "index.db"
        (root / "picorv32.v").write_bytes(text.encode("utf-8"))
        subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                str(ROOT / "lens.py"),
                "index",
                "--root",
                str(root),
                "--db",
                str(db),
                "--mode",
                "full",
            ],
            check=True,
            stdout=subprocess.PIPE,
        )
        reader = Reader(db)
        with closing(reader.db):
            require(not reader.overview()["issues"], "Unexpected indexing issue")
            if raw:
                check_paths(reader)
            return {
                key: Counter(tuple(row) for row in reader.db.execute(sql))
                for key, sql in QUERIES.items()
            }


def compare(actual, expected):
    """Check complete multisets, including renamed wires and reused instance names."""
    for key, rows in expected.items():
        if actual[key] != rows:
            missing = list((rows - actual[key]).items())[:3]
            extra = list((actual[key] - rows).items())[:3]
            raise ValueError(f"{key} mismatch. Missing {missing}, extra {extra}")
    return {key: sum(rows.values()) for key, rows in actual.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog=URL)
    parser.add_argument("file", type=Path)
    path = parser.parse_args().file
    require(path.is_file() and path.stat().st_size < 1024 * 1024, f"Expected {URL}")
    data = path.read_bytes()
    require(hashlib.sha256(data).hexdigest() == SHA256, f"SHA-256 mismatch. Expected {URL}")
    try:
        import pyslang as sl
    except ImportError:
        raise ValueError("Optional developer dependency missing: pyslang==11.0.0") from None

    require(sl.__version__ == "11.0.0", "Use pyslang==11.0.0 to reproduce this regression")
    sys.path.insert(0, str(ROOT))
    source = data.decode("utf-8")
    report = {"input": URL, "sha256": SHA256, "pyslang": sl.__version__}
    expected = {}
    # Give the scanner the same active branches that the syntax visitor sees.
    for name, prefix in (("default", ""), ("RISCV_FORMAL", "`define RISCV_FORMAL\n")):
        tree = parse(sl, prefix + source)
        expected[name] = reference(sl, tree)
        report[name] = compare(index(active_text(sl, tree)), expected[name])
        report[name]["syntax_warnings"] = [str(d.code) for d in tree.diagnostics]
    # This file's conditional port additions are exactly its RVFI ports.
    # The raw scanner keeps inactive branches, so only these four multisets
    # coincide with the second configuration. This is not macro support.
    report["raw"] = compare(index(source, raw=True), expected["RISCV_FORMAL"])
    report["signal_checks"] = ["AXI ARVALID driver", "divider rename", "multiply alternatives"]
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as exc:
        sys.exit(str(exc))
