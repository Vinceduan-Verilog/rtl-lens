"""Reproducible stress cases from source. No repository access required."""

import json
import subprocess
import sys
import tempfile
import statistics
import time
from pathlib import Path

if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from navigate import Reader


def measure(query):
    times = []
    for _ in range(9):
        t = time.perf_counter()
        data = query()
        times.append((time.perf_counter() - t) * 1000)
    steps = data["steps"]
    return {
        "hits": len(steps),
        "median_ms": round(statistics.median(times), 3),
        "first": steps[0].get("name") if steps else None,
    }


def main():
    with tempfile.TemporaryDirectory(prefix="lens-stress-") as tmp:
        root = Path(tmp)
        db = root / "test.db"
        n = 5000
        src = (
            "module cell_a(input a, output y); assign y=a; endmodule\n"
            "module wide(input internal, output out);\nwire src;\n"
            + "".join("cell_a u%d(.a(src),.y(n%d));\n" % (i, i) for i in range(n))
            + "cell_a u_last(.a(src),.y(out));\n"
            "cell_a u_source(.a(internal),.y(src));\n"
            "endmodule\nmodule many(input seed, output z_result);\n"
            + "".join("wire w%d = a%d;\n" % (i, i) for i in range(n))
            + "assign z_result=seed;\nendmodule\n"
        )
        (root / "stress.sv").write_bytes(src.encode("ascii"))
        cmd = [
            sys.executable,
            "-B",
            str(Path(__file__).with_name("lens.py")),
            "index",
            "--root",
            str(root),
            "--db",
            str(db),
        ]
        subprocess.run(cmd, check=True)
        r = Reader(db)
        try:
            test = {
                "first_binding": measure(lambda: r.signal("wide", "n0", depth=1)),
                "last_binding": measure(lambda: r.signal("wide", "out", depth=1)),
                "no_binding": measure(lambda: r.signal("wide", "missing", depth=1)),
                "high_fanout": measure(
                    lambda: r.signal("wide", "src", readers=True, depth=1, limit=12)
                ),
                "last_reader": measure(lambda: r.signal("many", "seed", readers=True, depth=1)),
                "sole_driver": measure(lambda: r.signal("wide", "src", depth=1)),
                "through_last": measure(lambda: r.signal("wide", "out", depth=3)),
            }
            print(json.dumps(test))
        finally:
            r.db.close()
        if test["last_binding"]["first"] != "u_last" or test["last_reader"]["first"] != "z_result":
            raise SystemExit("A target near the end was missed.")
        if (
            test["sole_driver"]["hits"] != 1
            or test["sole_driver"]["first"] != "u_source"
            or test["through_last"]["hits"] != 3
            or test["high_fanout"]["hits"] != 12
        ):
            raise SystemExit("Incorrect high-fanout or port-direction result.")


if __name__ == "__main__":
    main()
