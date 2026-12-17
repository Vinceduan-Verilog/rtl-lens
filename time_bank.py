"""Sparse, bounded pre-event checkpoints used for local time queries."""

from collections import deque
from decimal import Decimal
import struct
import zlib

from evidence import _instant

MAX_BANK = 12 << 20
_MAX_POINTS = 4096
_POINT = struct.Struct(">QQBI")


def inflate(data, maximum):
    d = zlib.decompressobj()
    try:
        raw = d.decompress(data, maximum + 1)
    except zlib.error as exc:
        raise ValueError("Invalid compressed checkpoint") from exc
    if len(raw) > maximum or not d.eof or d.unused_data:
        raise ValueError("Invalid checkpoint length")
    return raw


class TimeBank:
    def __init__(self):
        self.points = deque()
        self.size = 0

    def _append(self, tick, byte, line, data):
        size = len(data) + _POINT.size + len(tick)
        if size > MAX_BANK:
            return
        # Thin old points evenly under pressure. Keep coverage of the start
        # rather than turning every older request into a cold scan.
        while len(self.points) > 1 and (
            self.size + size > MAX_BANK or len(self.points) >= _MAX_POINTS
        ):
            self.points = deque(list(self.points)[::2])
            self.size = sum(len(raw) + _POINT.size + len(t) for t, _, _, raw in self.points)
        if self.size + size > MAX_BANK:
            return
        self.points.append((tick, byte, line, data))
        self.size += size

    def add(self, scan, row):
        """Capture before a mapped row. The preceding edge can still be open."""
        from snapshot_codec import dumps

        ledger = scan.stream.ledger
        # Avoid repeatedly serializing a large queue in a dense capture.
        state = ledger._live + ledger._owed + ledger._beats + ledger._picks + len(ledger._history)
        if (
            state > 32768
            or (state > 1024 and scan.stream.first is not None)
            or (state > 64 and scan.stream.rows % 8192)
        ):
            return
        byte, line = scan.byte, scan.line
        scan.byte, scan.line = row["byte"], row["line"]
        try:
            packet = zlib.compress(dumps(scan, light=True), 1)
        except ValueError:
            return
        finally:
            scan.byte, scan.line = byte, line
        self._append(row["time"], row["byte"], row["line"], packet)

    def encode(self):
        buf = bytearray()
        for tick, byte, line, data in self.points:
            buf.extend(_POINT.pack(byte, line, len(tick), len(data)))
            buf.extend(tick.encode("ascii"))
            buf.extend(data)
        return bytes(buf)

    @classmethod
    def decode(cls, raw, scan):
        bank = cls()
        pos = 0
        last_byte = last_line = -1
        prev = None
        if len(raw) > MAX_BANK:
            raise ValueError("Oversize time index")
        while pos < len(raw):
            if len(raw) - pos < _POINT.size or len(bank.points) >= _MAX_POINTS:
                raise ValueError("Invalid time index")
            byte, line, nt, n = _POINT.unpack_from(raw, pos)
            pos += _POINT.size
            if (
                not last_byte < byte < scan.byte
                or not last_line < line < scan.line
                or not 1 <= line <= byte + 1
                or n == 0
                or pos + nt + n > len(raw)
            ):
                raise ValueError("Invalid time index positions")
            tick = raw[pos : pos + nt].decode("ascii")
            value = _instant(tick)
            if value is None or (prev is not None and value < prev):
                raise ValueError("Invalid time range")
            pos += nt
            bank._append(tick, byte, line, raw[pos : pos + n])
            pos += n
            prev, last_byte, last_line = value, byte, line
        return bank

    def around(self, target):
        """Select preceding context and one block of follow-up evidence."""
        from bisect import bisect_left, bisect_right
        from snapshot_codec import loads, MAX_BYTES

        points = list(self.points)
        ticks = [Decimal(p[0]) for p in points]
        # The checkpoint may hold an earlier buffered sample. Start one block
        # farther back so a report just after a boundary can find its trigger.
        i = bisect_left(ticks, target)
        start = max(0, i - 2)
        end = bisect_right(ticks, target) + 1
        stop = points[end][2] if end < len(points) else None
        if not points or ticks[0] > target:
            return None, stop
        _, byte, line, data = points[start]
        initial = loads(inflate(data, MAX_BYTES), light=True)
        if (initial.byte, initial.line) != (byte, line):
            raise ValueError("Checkpoint anchor mismatch")
        return initial, stop
