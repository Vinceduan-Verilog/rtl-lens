"""Optional short read-only transactions for source-backed evidence."""

import sqlite3
import time
from contextlib import ExitStack, contextmanager

from navigate import Reader


@contextmanager
def control_reader(project):
    """Open a short read snapshot for optional, indexed RTL evidence only."""
    with ExitStack() as stack:
        reader = None
        try:
            if isinstance(project, Reader):
                reader = project
            elif hasattr(project, "reader") and not project.active():
                reader = stack.enter_context(project.reader())
                reader.capture = project.capture
            if reader is not None:
                if reader.db.in_transaction:
                    reader = None
                else:
                    reader.db.execute("BEGIN")
                    stack.callback(reader.db.rollback)
                    deadline = time.monotonic() + 2
                    reader.db.set_progress_handler(lambda: int(time.monotonic() > deadline), 5000)
                    stack.callback(reader.db.set_progress_handler, None, 0)
                    reader.check_ready()
        except (OSError, ValueError, sqlite3.Error):
            reader = None
        yield reader
