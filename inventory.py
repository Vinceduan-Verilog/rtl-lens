"""Inspect RTL Lens source sizes using directory entries and stat only.

No database or source contents are opened. A new pilot filelist is created
only when requested. This file can run independently of the indexer.
"""

import argparse
import heapq
import math
import os
from pathlib import Path
import shlex
import shutil
import stat
import sys


MIB = 1024**2
TYPES = {
    "Verilog": {".v", ".vh", ".vinc"},
    "SystemVerilog": {".sv", ".svh", ".svi"},
    "Ruby": {".rb", ".rake", ".erb", ".gemspec", ".ru"},
    "Perl": {".pl", ".pm", ".t", ".plx", ".perl"},
}
EXT = {ext: name for name, exts in TYPES.items() for ext in exts}
SKIP = {
    ".git",
    ".svn",
    ".hg",
    ".venv",
    "node_modules",
    "__pycache__",
    ".hdl-kgraph",
    "simv.daidir",
    "csrc",
    "INCA_libs",
    "xcelium.d",
    "work.lib++",
}
LIMITS = (1, 12, 64, 256, 1024)
LABELS = (
    "<= 1 MiB",
    "(1, 12] MiB",
    "(12, 64] MiB",
    "(64, 256] MiB",
    "(256, 1024] MiB",
    "> 1024 MiB",
)
_USE_FD = (
    os.scandir in os.supports_fd
    and os.open in os.supports_dir_fd
    and hasattr(os, "O_NOFOLLOW")
    and hasattr(os, "O_DIRECTORY")
)


def _size(size):
    return "{:,} B ({:,.2f} MiB)".format(size, size / MIB)


class Inventory:
    """Keep aggregate counts and only the largest N paths."""

    def __init__(self, top):
        self.top = top
        self.largest = []
        self.counts = {
            key: [0, 0]
            for key in (*TYPES, ".v only", "Total", *LABELS, "> 12 MiB", "scripts > 12 MiB")
        }
        self.links = self.excluded = self.errors = 0
        self.warnings = []

    def add(self, path, lang, size):
        bucket = sum(size > n * MIB for n in LIMITS)
        keys = [lang, "Total", LABELS[bucket]]
        if path.lower().endswith(".v"):
            keys.append(".v only")
        if size > 12 * MIB:
            keys.append("> 12 MiB")
            if lang in ("Ruby", "Perl"):
                keys.append("scripts > 12 MiB")
        for key in keys:
            self.counts[key][0] += 1
            self.counts[key][1] += size
        item = (size, path)
        if len(self.largest) < self.top:
            heapq.heappush(self.largest, item)
        elif self.top:
            heapq.heappushpop(self.largest, item)

    def warn(self, rel, error):
        self.errors += 1
        if self.errors <= 5:
            self.warnings.append("{!r} ({})".format(rel, error.strerror))

    def walk(self, directory, prefix="", parent_fd=None):
        # On Linux each child is opened relative to its directory descriptor.
        fd = None
        try:
            if _USE_FD:
                fd = os.open(
                    directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd
                )
            with os.scandir(fd if _USE_FD else directory) as entries:
                for entry in entries:
                    rel = prefix + entry.name
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError as exc:
                        self.warn(rel, exc)
                        continue
                    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                        self.links += 1  # Also skip Windows junctions.
                    elif stat.S_ISDIR(info.st_mode):
                        if entry.name in SKIP:
                            self.excluded += 1
                        else:
                            self.walk(entry.name if _USE_FD else entry.path, rel + "/", fd)
                    elif stat.S_ISREG(info.st_mode):
                        lang = EXT.get(os.path.splitext(entry.name)[1].lower())
                        if entry.name in ("Gemfile", "Rakefile"):
                            lang = "Ruby"
                        if lang:
                            self.add(rel, lang, info.st_size)
        except OSError as exc:
            self.warn(prefix or ".", exc)
        finally:
            if fd is not None:
                os.close(fd)


def write_list(path, largest):
    """Write one safely quoted, root-relative path per line for lens.py -f."""
    if not largest:
        raise ValueError("No selected sources for --list")
    lines = []
    for _, rel in largest:
        # The indexer expands environment variables even after shlex splitting.
        if not rel.isprintable() or any(c in rel for c in "$%\x60"):
            raise ValueError("Unrepresentable filelist path {!r}".format(rel))
        lines.append(shlex.quote("./" + rel) + "\n")
    data = "".join(lines).encode("utf-8")
    if len(data) > 32 * MIB:
        raise ValueError("Pilot list exceeds 32 MiB; reduce --top")
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "wb") as out:
        out.write(data)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True, help="Source directory")
    parser.add_argument(
        "--disk", type=Path, help="Existing index storage directory (default: root)"
    )
    parser.add_argument(
        "--top", type=int, default=10, help="Report the N largest sources (default: 10)"
    )
    parser.add_argument(
        "--ratio",
        type=float,
        metavar="INDEX_BYTES_PER_SOURCE_BYTE",
        help="Measured ratio from a comparable pilot, no default",
    )
    parser.add_argument(
        "--list",
        type=Path,
        metavar="NEW_FILE",
        help="Write the N largest paths. For -f, place NEW_FILE inside the same --root.",
    )
    args = parser.parse_args(argv)
    if args.top < 0:
        parser.error("--top must be non-negative")
    if args.ratio is not None and (not math.isfinite(args.ratio) or args.ratio <= 0):
        parser.error("--ratio must be finite and positive")
    try:
        root = args.root.resolve(strict=True)
        disk = (args.disk or root).resolve(strict=True)
        if not root.is_dir() or not disk.is_dir():
            parser.error("--root and --disk must be existing directories")
        space = shutil.disk_usage(disk)
        result = Inventory(args.top)
        result.walk(root)
        largest = sorted(result.largest, reverse=True)
        print("Root", repr(str(root)))
        print("Logical source sizes by path (metadata only)")
        for key, (count, size) in result.counts.items():
            print("{:<18} {:>8,} files  {}".format(key, count, _size(size)))
        print("> 12 MiB is the legacy file-size threshold. .v only is part of Verilog.")
        print(
            "Skipped links {}, excluded directories {}, metadata errors {}".format(
                result.links, result.excluded, result.errors
            )
        )
        for warning in result.warnings:
            print("Cannot inspect", warning, file=sys.stderr)
        if largest:
            print("Largest {} sources".format(len(largest)))
            for size, rel in largest:
                print("  {:>16,} B  {!r}".format(size, rel))
        print("Disk", repr(str(disk)), "free", _size(space.free), "of", _size(space.total))
        if args.ratio is not None:
            estimate = math.ceil(result.counts["Total"][1] * args.ratio)
            print("Approximate main index at ratio", args.ratio, _size(estimate))
            if estimate > space.free:
                print("WARNING: estimate exceeds available space")
        print(
            "Allow extra space for temporary files and journals. Quotas and RAM are not measured."
        )
        if result.errors:
            print("Incomplete inventory. No pilot list written.", file=sys.stderr)
            return 1
        if args.list:
            write_list(args.list, largest)
            print("Created", repr(str(args.list)), "pilot source bytes", sum(n for n, _ in largest))
        return 0
    except (ValueError, OSError, RuntimeError, OverflowError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    sys.exit(main())
