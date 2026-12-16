"""An OS releases this advisory writer lock even after an abrupt exit."""

import os
from pathlib import Path


class Busy(ValueError):
    pass


class WriterLock:
    def __init__(self, path):
        self.path = Path(str(Path(path).resolve()) + ".rtl-lock")
        self.handle = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(str(self.path), flags, 0o600)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            os.close(fd)
            if isinstance(exc, (BlockingIOError, PermissionError)):
                raise Busy("Index writer is already active") from exc
            raise
        self.handle = fd
        return self

    def __exit__(self, *args):
        if self.handle is not None:
            os.close(self.handle)
            self.handle = None
