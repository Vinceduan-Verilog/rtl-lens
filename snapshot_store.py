"""Operator-selected transaction checkpoints. No paths come from tool arguments."""

import hashlib
import json
import os
from pathlib import Path
import stat
import struct
import tempfile
import zlib

from time_bank import TimeBank, MAX_BANK, inflate
from writer_lock import Busy, WriterLock

_MAGIC = b"RTLTX016"
_HEAD = struct.Struct(">8s32sQII32s")
_MAX_BODY = 32 << 20
_SAMPLE = 65536


def directory(path, create=False):
    root = Path(path).expanduser().absolute()
    if create:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.is_symlink():
        raise ValueError("Use a private snapshot directory, not a symlink")
    if root.exists():
        meta = root.stat()
        if not stat.S_ISDIR(meta.st_mode):
            raise ValueError("Expected a snapshot directory")
        if os.name == "posix" and (meta.st_uid != os.geteuid() or meta.st_mode & 0o022):
            raise ValueError(
                "Use an owner-controlled snapshot directory without shared write access"
            )
    return root.resolve()


def _identity(capture):
    import evidence
    from snapshot_codec import _VERSION
    from transaction_scan import _RETAIN

    st = capture._stat
    state = (
        str(capture._path),
        capture.summary(),
        st.st_dev,
        st.st_ino,
        st.st_size,
        st.st_mtime_ns,
        st.st_ctime_ns,
        capture._fd_ctime,
        getattr(capture, "event_rules", {}),
        evidence._MAX_BYTES,
        evidence._MAX_LINES,
        _RETAIN,
        _VERSION,
    )
    h = hashlib.sha256(json.dumps(state, sort_keys=True).encode())
    # Additional content checks without re-reading a multi-gigabyte prefix.
    size = st.st_size
    with capture._open() as f:
        for pos in sorted({0, max(0, (size - _SAMPLE) // 2), max(0, size - _SAMPLE)}):
            f.seek(pos)
            block = f.read(_SAMPLE)
            if len(block) != min(_SAMPLE, size - pos):
                raise OSError("Short capture sample")
            h.update(block)
    return h.digest()


def _regular(path):
    try:
        meta = path.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1:
        raise ValueError("Expected ordinary snapshot files")


def _read(path, key):
    _regular(path)
    fd = os.open(
        path,
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_NONBLOCK", 0),
    )
    with os.fdopen(fd, "rb") as f:
        meta = os.fstat(f.fileno())
        if not stat.S_ISREG(meta.st_mode) or meta.st_size < _HEAD.size:
            raise ValueError("Bad snapshot")
        header = f.read(_HEAD.size)
        if len(header) != _HEAD.size:
            raise ValueError("Incomplete header")
        magic, identity, byte, n, extra, digest = _HEAD.unpack(header)
        if (
            magic != _MAGIC
            or n + extra > _MAX_BODY
            or extra > MAX_BANK
            or n + extra + _HEAD.size != meta.st_size
        ):
            raise ValueError("Bad snapshot format")
        if identity != key:
            return None
        body = f.read(n + extra + 1)
    if len(body) != n + extra or hashlib.sha256(header[:-32] + body).digest() != digest:
        raise ValueError("Bad snapshot checksum")
    return byte, body[:n], body[n:]


class Store:
    def __init__(self, capture, path):
        if capture.summary()["format"] == "vcd":
            raise ValueError("Snapshots require a sampled text or JSONL log")
        self.root = directory(path, create=True)
        self.identity = self.root.stat()
        name = hashlib.sha256(os.fsencode(capture._path)).hexdigest()[:32]
        self.path = self.root / ("rtl-lens-" + name + ".rls")
        if self.path == capture._path:
            raise ValueError("Snapshot and capture must be different files")
        self.key = _identity(capture)
        self.notice = None

    def _check(self):
        if not os.path.samestat(self.root.lstat(), self.identity):
            raise OSError("Snapshot directory changed")
        _regular(self.path)

    def load(self, capture):
        from snapshot_codec import loads, MAX_BYTES

        try:
            self._check()
            packet = _read(self.path, self.key)
            if packet is None:
                self.notice = "changed"
                return
            byte, encoded, extra = packet
            scan = loads(inflate(encoded, MAX_BYTES))
            if (
                scan.byte != byte
                or byte > capture.summary()["bytes"]
                or scan.complete != (byte == capture.summary()["bytes"])
                or scan.failed
                or scan.stream.ledger.slot is not None
                or scan.stream.is_json != (capture.summary()["format"] == "jsonl")
                or scan.stream.rules != getattr(capture, "event_rules", {})
                or scan.source
                != ("configured" if getattr(capture, "event_rules", {}) else "canonical")
            ):
                raise ValueError("Mismatched capture")
            scan.bank = TimeBank.decode(extra, scan)
            scan.snapshot = dict(
                enabled=True,
                status="restored",
                restored=True,
                bytes=len(encoded) + len(extra) + _HEAD.size,
            )
            self.notice = None
            return scan
        except FileNotFoundError:
            return
        except (OSError, ValueError, OverflowError, RecursionError):
            self.notice = "invalid"

    def save(self, scan):
        from snapshot_codec import dumps

        info = dict(
            enabled=True,
            status="skipped",
            restored=bool(scan.snapshot and scan.snapshot["restored"]),
        )
        if self.notice:
            info["previous"] = self.notice
        scan.snapshot = info
        if (
            scan.failed
            or scan.stream.ledger.slot is not None
            or scan.source == "inline"
            or scan.stream.ledger.offset
        ):
            return
        try:
            self._check()
            raw = zlib.compress(dumps(scan), 1)
            bank = scan.bank.encode()
            if len(raw) + len(bank) > _MAX_BODY:
                info["status"] = "too_large"
                return
            header = _HEAD.pack(_MAGIC, self.key, scan.byte, len(raw), len(bank), bytes(32))[:-32]
            body = raw + bank
            digest = hashlib.sha256(header + body).digest()
            lock = WriterLock(self.path)
            _regular(lock.path)
            with lock:
                self._check()
                try:
                    prior = _read(self.path, self.key)
                except (FileNotFoundError, ValueError):
                    prior = None
                if prior and prior[0] > scan.byte:
                    info["status"] = "newer_on_disk"
                    return
                fd, tmp = tempfile.mkstemp(prefix=".rtl-lens-", suffix=".tmp", dir=self.root)
                try:
                    with os.fdopen(fd, "wb") as f:
                        f.write(header)
                        f.write(digest)
                        f.write(body)
                        f.flush()
                        os.fsync(f.fileno())
                    self._check()
                    os.replace(tmp, self.path)
                finally:
                    try:
                        os.unlink(tmp)
                    except FileNotFoundError:
                        pass
            info.update(status="saved", bytes=_HEAD.size + len(body))
            self.notice = None
        except Busy:
            info["status"] = "busy"
        except (OSError, ValueError, OverflowError):
            info["status"] = "unavailable"
