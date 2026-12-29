"""Build offline artifacts from HEAD only. Requires local Git, pip and setuptools."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]

# Non-code fixtures are reviewed by path. No capture, generated run, or
# nested archive belongs in the source distribution, even when tracked.
SOURCE_TYPES = {
    ".py", ".md", ".toml", ".yml", ".yaml", ".cpp", ".h", ".sh",
    ".sv", ".svh", ".v", ".vh", ".rb", ".pl", ".f",
}
EXTRA_FILES = {
    "LICENSE", ".gitattributes", ".gitignore",
    "skills/rtl-lens/examples/mechanism.json",
    "skills/rtl-lens/examples/ring/contract.json",
    "dev/ownership/chain.map", "dev/ownership/chain.txt",
    "dev/ownership/crossing.txt", "dev/ownership/fields.map",
    "dev/ownership/mapped.txt", "dev/ownership/path.json",
    "dev/ownership/path.txt", "dev/ownership/sample.txt",
    "dev/ownership/transactions.txt",
}


def check_source_file(path, content):
    """Reject unexpected data files before extraction or package execution."""
    parts = path.lower().split("/")
    if (path not in EXTRA_FILES and Path(path).suffix not in SOURCE_TYPES
            or {"runs", "simv.daidir", "csrc", "verdilog"} & set(parts)
            or any(re.search(r"\.(?:fsdb|vcd|fst|vpd|wlf|shm|vvp)(?:\.|$)", p) for p in parts)
            or b"\0" in content):
        raise ValueError("Unexpected data in source release: " + path)
    content.decode("utf-8-sig")


PACKAGE_DATA = {
    "native/fsdb/build.sh",
    "native/fsdb/build-bounded.sh",
    "dev/fsdb/check_fsdb.py",
    "dev/fsdb/capture.sv",
    "dev/fsdb/README.md",
    "dev/verdi_review.md",
    "native/fsdb/reader.cpp",
    "native/fsdb/README.md",
    "FSDB.md",
    "skills/rtl-lens/SKILL.md",
    "skills/rtl-lens/references/design.md",
    "skills/rtl-lens/references/uvm.md",
    "skills/rtl-lens/references/transactions.md",
    "skills/rtl-lens/references/transport.md",
    "skills/rtl-lens/references/verification.md",
    "skills/rtl-lens/references/transfer.md",
    "skills/rtl-lens/references/evidence.md",
    "skills/rtl-lens/scripts/lens_bridge.py",
    "skills/rtl-lens/scripts/pairs.py",
    "skills/rtl-lens/scripts/records.py",
    "skills/rtl-lens/scripts/replay.py",
    "skills/rtl-lens/scripts/report.py",
    "skills/rtl-lens/scripts/rtl_pair.py",
    "skills/rtl-lens/scripts/waves.py",
    "skills/rtl-lens/examples/mechanism.json",
    "skills/rtl-lens/examples/ring/contract.json",
    "skills/rtl-lens/examples/ring/queue.sv",
    "skills/rtl-lens/examples/ring/tb.sv",
}


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT).decode("utf8").strip()


def run(directory, *args, env=None):
    subprocess.run(
        [sys.executable, "-I", "-B", "-X", "utf8", *args],
        cwd=directory,
        check=True,
        env=env,
    )


def verify_wheel(wheel, project):
    required = {item.name for item in project.glob("*.py")} | PACKAGE_DATA
    with ZipFile(wheel) as archive:
        members = archive.namelist()
        if len(members) != len(set(members)) or archive.testzip():
            raise ValueError("Duplicate or damaged wheel member")
        package = {s[len("rtl_lens/") :] for s in members if s.startswith("rtl_lens/")}
        if package != required:
            raise ValueError(f"Wheel content mismatch: {sorted(package ^ required)}")
        for name in package:
            if archive.read("rtl_lens/" + name) != (project / name).read_bytes():
                raise ValueError("Wheel bytes differ from the archive: " + name)


def build(folder, commit, version, full):
    prefix = f"rtl-lens-{version}"
    source = folder / (prefix + "-offline.zip")
    git("archive", "--format=zip", "--prefix=" + prefix + "/", "--output", str(source), commit)
    with ZipFile(source) as archive:
        if archive.comment.decode("ascii") != commit or archive.testzip():
            raise ValueError("Source archive integrity or revision mismatch")
        for info in archive.infolist():
            if info.is_dir():
                continue
            path = info.filename[len(prefix) + 1 :]
            if (
                not info.filename.startswith(prefix + "/")
                or "\\" in path
                or ".." in path.split("/")
            ):
                raise ValueError("Unexpected archive path")
            if info.external_attr >> 16 == 0o120777:
                raise ValueError("Unexpected symbolic link in source release")
            check_source_file(path, archive.read(info))
        archive.extractall(folder)
    project = folder / prefix
    if f'"version": "{version}"' not in (project / "protocol.py").read_text(encoding="utf8"):
        raise ValueError("MCP version differs from pyproject.toml")
    run(project, "selftest.py", *(["--all"] if full else []))
    # Reproducible timestamps with the same Python and packaging toolchain.
    env = dict(os.environ, SOURCE_DATE_EPOCH=git("show", "-s", "--format=%ct", commit))
    pip = ["-m", "pip", "--disable-pip-version-check"]
    run(
        project,
        *pip,
        "wheel",
        "--no-build-isolation",
        "--no-cache-dir",
        "--no-index",
        "--no-deps",
        "-w",
        str(folder),
        ".",
        env=env,
    )
    wheel = folder / f"rtl_lens-{version}-py3-none-any.whl"
    verify_wheel(wheel, project)
    target = folder / "installed"
    run(
        folder,
        *pip,
        "install",
        "--no-index",
        "--no-compile",
        "--no-deps",
        "--target",
        str(target),
        str(wheel),
    )
    # Launch the installed module without the working tree or a user site on sys.path.
    run(folder, str(target / "rtl_lens" / "lens.py"), "doctor", "--json")
    lens = str(target / "rtl_lens" / "lens.py")
    for command in ([], ["pair"]):
        installed_version = subprocess.check_output(
            [sys.executable, "-I", "-B", "-X", "utf8", lens, *command, "--version"], cwd=folder
        ).decode("utf8").strip()
        if installed_version != version:
            raise ValueError("Installed entry point version differs from pyproject.toml")
    contract = target / "rtl_lens/skills/rtl-lens/examples/ring/contract.json"
    run(folder, lens, "pair", "gate", "--contract", str(contract))
    return source, wheel


def main():
    # The entry point runs with -I and cannot rely on the current directory.
    sys.path.insert(0, str(ROOT))
    from dev.retention import prepare_directory, publish

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="New or empty artifact folder")
    parser.add_argument("--all", action="store_true", help="Also run all tests from the archive")
    parser.add_argument(
        "--publish-dir",
        type=Path,
        help="Local distribution folder. Verify packages and retain two releases there.",
    )
    args = parser.parse_args()
    commit = git("rev-parse", "HEAD")
    if git("status", "--porcelain", "--untracked-files=all"):
        parser.error("Commit or isolate pending changes before building from HEAD")
    version = re.search(
        r'^version = "([0-9]+\.[0-9]+\.[0-9]+)"$',
        git("show", commit + ":pyproject.toml"),
        re.MULTILINE,
    )[1]
    tag = "v" + version
    if os.environ.get("GITHUB_REF_TYPE") == "tag" and os.environ.get("GITHUB_REF_NAME") != tag:
        parser.error("Tag and project version differ")
    if tag in git("tag", "--list", tag).splitlines() and git("rev-list", "-1", tag) != commit:
        parser.error("This version is already tagged at a different commit")
    dest = prepare_directory(args.out)
    if any(dest.iterdir()):
        parser.error("Choose an empty output folder")
    with TemporaryDirectory(prefix="rtl-release-") as temp:
        files = build(Path(temp), commit, version, args.all)
        report = {"version": version, "commit": commit, "artifacts": []}
        for artifact in files:
            data = artifact.read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            shutil.copyfile(artifact, dest / artifact.name)
            (dest / (artifact.name + ".sha256")).write_bytes(
                f"{digest}  {artifact.name}\n".encode("ascii")
            )
            report["artifacts"].append(
                {"path": artifact.name, "sha256": digest, "bytes": len(data)}
            )
        text = json.dumps(report, indent=2)
        (dest / "release.json").write_bytes((text + "\n").encode("ascii"))
        if args.publish_dir:
            removed = publish(dest, args.publish_dir, version)
            report["publication"] = {"retention_limit": 2, "removed": removed}
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
