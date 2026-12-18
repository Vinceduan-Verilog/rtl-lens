"""Check a transfer, then deliberately propose a stalled consumer and an incorrect beat."""

import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
LENS = [sys.executable, "-IB", str(HERE.parents[1] / "lens.py")]


def main():
    with TemporaryDirectory() as temp:
        db = ["--db", str(Path(temp) / "demo.db")]
        subprocess.run(
            [*LENS, "index", *db, "--root", str(HERE), "--source", "slots.sv"], check=True
        )
        path = json.loads((HERE / "path.json").read_text(encoding="utf8"))
        capture = Path(temp) / "sample.txt"
        text = (HERE / "path.txt").read_text(encoding="utf8")
        for name, rows, expected in (
            ("transfer", text, "consistent_on_samples"),
            ("stall", text.replace("ready=1", "ready=0"), "contradicted"),
            ("payload mismatch", text.replace("word=66", "word=65"), "contradicted"),
            ("missing terminal", text.split("ns=30")[0], "inconclusive"),
        ):
            capture.write_text(rows, encoding="utf8")
            command = [
                *LENS,
                "query",
                *db,
                "--capture",
                str(capture),
                "--scan-all",
                "transaction_chain",
                json.dumps(path),
                "--json",
            ]
            result = json.loads(subprocess.check_output(command))
            print(name, result["status"], result["issue_counts"])
            if result["status"] != expected:
                raise RuntimeError(result)


if __name__ == "__main__":
    main()
