"""Test a real process interruption and restart on disposable synthetic data."""

import argparse
import json
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from giant_bench import generate
from navigate import Reader


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--scratch", type=Path, default=Path.cwd())
    args = cli.parse_args()
    with tempfile.TemporaryDirectory(prefix="rtl_resume_", dir=str(args.scratch.resolve())) as tmp:
        work = Path(tmp)
        src = work / "src"
        src.mkdir()
        for i in range(1023):
            text = "module item_%04d(input a, output y);\n" % i
            text += "".join("wire n%d = a;\n" % j for j in range(998))
            text += "assign y=n997;\nendmodule\n"
            (src / ("item_%04d.v" % i)).write_bytes(text.encode("ascii"))
        generate(src / "zz_big.v", 3000000)
        db = work / "project.db"
        cmd = [
            sys.executable,
            "-B",
            str(Path(__file__).with_name("lens.py")),
            "index",
            "--root",
            str(src),
            "--db",
            str(db),
            "--mode",
            "units",
            "--checkpoint",
            "128",
        ]
        p = subprocess.Popen(cmd, stderr=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            for line in p.stderr:
                if line.startswith("checkpoint: 128 "):
                    # Kill only the test indexer launched above.
                    p.kill()
                    break
            p.wait(timeout=20)
        finally:
            if p.poll() is None:
                p.kill()
                p.wait()
            p.stderr.close()
            p.stdout.close()
        with closing(sqlite3.connect(str(db))) as c:
            count = c.execute("SELECT count(*) FROM src").fetchone()[0]
            status = c.execute("SELECT v FROM meta WHERE k='state'").fetchone()
            if not status or status[0] != "building" or not 128 <= count < 1024:
                raise RuntimeError("Checkpoint interruption did not persist as expected")

        def finish(params):
            start = time.monotonic()
            job = subprocess.run(params, capture_output=True, text=True, check=True)
            return job.stdout.strip(), round(time.monotonic() - start, 3)

        resumed, elapsed = finish(cmd)
        if "reused=%d " % count not in resumed:
            raise RuntimeError("Unexpected reparse after interruption: " + resumed)
        promoted, upgrade = finish(cmd + ["--detail", "item_0007.v"])
        if "indexed=1 reused=1023 " not in promoted:
            raise RuntimeError("Expected single-file upgrade")
        reader = Reader(db)
        with closing(reader.db):
            if reader.db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise RuntimeError("Database consistency check failed")
            if (
                reader.db.execute("SELECT count(*) FROM fact WHERE kind='module'").fetchone()[0]
                != 1025
            ):
                raise RuntimeError("Unexpected module count")
            if (
                reader.query("signal", {"module": "item_0007", "signal": "y"})["steps"][0]["detail"]
                != "n997"
            ):
                raise RuntimeError("Incorrect partial upgrade")
            if "endmodule" not in reader.snippet("zz_big.v", 3000000, 0)["text"]:
                raise RuntimeError("Missing tail location")
        print(
            json.dumps(
                {
                    "files": 1024,
                    "large_files": 1,
                    "saved_before_restart": count,
                    "resumed": resumed,
                    "elapsed_s": elapsed,
                    "promoted": promoted,
                    "promotion_s": upgrade,
                    "verified": True,
                }
            )
        )


if __name__ == "__main__":
    main()
