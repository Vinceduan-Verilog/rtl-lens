"""Bind a local observation to one closed file without reading a large waveform."""

import hashlib
import os
from pathlib import Path
import stat


def capture_id(path):
    """A change detector for a local file, never a proof of its contents or origin."""
    source = Path(path)
    initial = source.lstat()
    if not stat.S_ISREG(initial.st_mode) or source.suffix.lower() != ".fsdb":
        raise ValueError("Use a closed regular .fsdb file.")
    local = source.resolve(strict=True)
    current = local.stat()
    info = (current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns, current.st_ctime_ns)
    if not os.path.samestat(initial, current) or (
        initial.st_size, initial.st_mtime_ns, initial.st_ctime_ns
    ) != info[2:]:
        raise ValueError("FSDB changed during identification.")
    raw = os.fsencode(os.path.normcase(str(local))) + b"\x00" + repr(info).encode("ascii")
    return "local-v1-" + hashlib.sha256(raw).hexdigest()
