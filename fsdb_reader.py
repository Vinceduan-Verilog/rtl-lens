"""Read a fixed FSDB through an operator-selected, resource-limited native helper."""

import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from time import monotonic

from evidence import Source

MAX_REPORT = 8 << 20
MAX_TIME = (1 << 64) - 1
PART = r"[a-zA-Z_][a-zA-Z_0-9$]*(?:\[[0-9]{1,10}\])*"
SCOPE = re.compile(PART + r"(?:\." + PART + r")*")
LEAF = re.compile(PART + r"(?:\[[0-9]{1,10}:[0-9]{1,10}\])?")
UNITS = {"fs": 1, "ps": 1000, "ns": 10**6, "us": 10**9, "ms": 10**12, "s": 10**15}
SCALE = re.compile(r"(1|10|100)(fs|ps|ns|us|ms|s)")
TIME = re.compile(r"([0-9]{1,20})(?:\.([0-9]{1,15}))?(fs|ps|ns|us|ms|s)?")
ERRORS = {
    "linux_required": "Run the selected Verdi reader on Linux.",
    "stale": "The file or reader changed. Restart with stable, closed inputs.",
    "unavailable": "File or reader unavailable. Check permissions and restart.",
    "timeout": "Reader time limit reached. Narrow the window or select fewer nets.",
    "total_timeout": "wave_read reached its total time limit. Select fewer exact nets or words.",
    "protocol": "Unexpected native reader response. Check the installed reader version.",
    "guard": "Could not apply Linux limits or launch the selected reader.",
    "open": "Check the FSDB, SDK version and license on the server.",
    "tree": "Cannot inspect the scope tree.",
    "missing": "Exact signal absent. Check the dumped instance and selected nets.",
    "ambiguous": "Ambiguous net. Check the complete instance path and vector bounds.",
    "window": "The SDK could not confirm a time window. No unbounded retry.",
    "dump_off": "Recording was disabled or its coverage is unclear. Choose a fully recorded window.",
    "width": "Select a vector with 1..4096 digital bits.",
    "load": "Signal load failed. Reduce the window and select fewer nets.",
    "mapping_limit": (
        "Deferred mapping blocked before load (max ID >4096). A shorter window cannot help. "
        "Inspect an independent register or record a focused dump."
    ),
    "dependency_limit": "Physical dependencies exceed 16 IDs. Select fewer nets or inspect separate drivers. The requested signal is unverified.",
    "range": "Choose a window within the recorded time range.",
    "read": "Cannot recover the requested changes.",
    "timescale": "Unsupported FSDB time representation.",
    "unsupported": "Unsupported waveform type or SDK feature.",
    "memory": "Reader memory limit reached. Request fewer signals or a narrower window.",
    "output": "Narrow the query. Reader output exceeded the limit.",
}


class ReadFailure(ValueError):
    def __init__(self, kind, index=None):
        self.kind = kind
        self.index = index
        reason = ERRORS.get(kind, "Reader failed. Check the SDK and resource limits locally.")
        super().__init__("FSDB " + kind + ". " + reason)


def blocked_names(names, mask):
    """A mapping mask identifies logical positions, never physical IDs."""
    if (not 1 <= len(names) <= 16 or type(mask) is not int or not 0 < mask < 1 << len(names)):
        raise ReadFailure("protocol")
    return [n for i, n in enumerate(names) if mask & (1 << i)]


# Only the synchronous work inside one wave_read shares the deadline. Do not
# store it on the long-lived reader or let recovery allocate a fresh budget.
_DEADLINE = ContextVar("fsdb_read_deadline", default=float("inf"))


def read_deadline():
    return _DEADLINE.get()


def remaining():
    seconds = read_deadline() - monotonic()
    if seconds <= 0:
        raise ReadFailure("total_timeout")
    return seconds


@contextmanager
def read_budget(seconds):
    token = _DEADLINE.set(min(read_deadline(), monotonic() + seconds))
    try:
        remaining()
        yield
        remaining()
    finally:
        _DEADLINE.reset(token)


def _integer(word, high=MAX_TIME):
    if not re.fullmatch(r"[0-9]{1,20}", word) or int(word) > high:
        raise ReadFailure("protocol")
    return int(word)


def parse_time(word, scale="1fs"):
    """Use exact integer arithmetic. Decimal physical times must align to one tick."""
    m = TIME.fullmatch(word) if isinstance(word, str) else None
    if not m or (m[2] and not m[3]):
        raise ValueError("Use decimal tick strings or exact times such as 12.5ns.")
    if not m[3]:
        if int(m[1]) > MAX_TIME:
            raise ValueError("FSDB tick exceeds 64 bits.")
        return int(m[1])
    unit = SCALE.fullmatch(scale)
    if not unit:
        raise ReadFailure("timescale")
    frac = m[2] or ""
    ticks, remainder = divmod(
        int(m[1] + frac) * UNITS[m[3]], 10 ** len(frac) * int(unit[1]) * UNITS[unit[2]]
    )
    if remainder or ticks > MAX_TIME:
        raise ValueError("Time is outside the 64-bit tick range or between recorded ticks.")
    return ticks


def valid_leaf(name):
    return isinstance(name, str) and len(name) <= 128 and bool(LEAF.fullmatch(name))


def valid_base(name):
    return valid_leaf(name) and "[" not in name


def valid_scope(name):
    return isinstance(name, str) and len(name) <= 384 and bool(SCOPE.fullmatch(name))


def _line(line, tag, count):
    fields = line.split("\t", count)
    if len(fields) != count or fields[0] != tag:
        raise ReadFailure("protocol")
    return fields


def _scale(value):
    if not SCALE.fullmatch(value):
        raise ReadFailure("timescale")
    return value


def _flag(value):
    if value not in ("0", "1"):
        raise ReadFailure("protocol")
    return value == "1"


def _parse_info(text):
    _, unit, start, end = _line(text, "RTLENS_FSDB_INFO_1", 4)
    bounds = [None if item == "-" else str(_integer(item)) for item in (start, end)]
    if all(bounds) and int(bounds[0]) > int(bounds[1]):
        raise ReadFailure("protocol")
    return dict(time_unit=_scale(unit), first_tick=bounds[0], last_tick=bounds[1])


def _candidates(text, header, tag):
    rows = text.split("\n", 18)
    if len(rows) < 2 or len(rows) > 18 or rows[0] != header:
        raise ReadFailure("protocol")
    paths = [_line(row, tag, 2)[1] for row in rows[1:-1]]
    if len(paths) != len(set(paths)):
        raise ReadFailure("protocol")
    return paths, _flag(_line(rows[-1], "DONE", 2)[1])


def _parse_scopes(text, prefix, header="RTLENS_FSDB_SCOPES_1"):
    scopes, truncated = _candidates(text, header, "S")
    for scope in scopes:
        if not valid_scope(scope) or (
            prefix and scope != prefix and not scope.startswith(prefix + ".")
        ):
            raise ReadFailure("protocol")
    return scopes, truncated


def _parse_owners(text, prefix):
    header = "RTLENS_FSDB_OWNERS_1"
    if text.startswith(header + "\n"):
        return (*_parse_scopes(text, prefix, header), "module_and_leaf")
    return (*_parse_scopes(text, prefix), "untyped_dump")


def _parse_elements(text, scope, signal):
    paths, truncated = _candidates(text, "RTLENS_FSDB_ELEMENTS_1", "E")
    names = []
    for path in paths:
        instance, _, name = path.rpartition(".")
        if (
            instance != scope
            or not valid_leaf(name)
            or not name.startswith(signal + "[")
            or ":" in name
        ):
            raise ReadFailure("protocol")
        names.append(name)
    return names, truncated


def _bits(bits, width):
    if len(bits) != width or not re.fullmatch("[01xz]+", bits):
        raise ReadFailure("protocol")
    return bits


def _parse_values(text, names, start, end, limit, unit):
    # Keep index, width and tick validation independent of the SDK.
    lines = text.split("\n", 3 + len(names) * (2 + limit))
    if _scale(_line(lines[0], "RTLENS_FSDB_1", 2)[1]) != unit:
        raise ReadFailure("timescale")
    pos = 1
    waves = {}
    for i, name in enumerate(names):
        if pos >= len(lines):
            raise ReadFailure("protocol")
        _, index, width, initial = _line(lines[pos], "S", 4)
        width = _integer(width, 4096)
        if not width or index != str(i):
            raise ReadFailure("protocol")
        pos += 1
        changes = []
        last = start
        while pos < len(lines) and lines[pos].startswith("V\t"):
            _, index, tick, bits = _line(lines[pos], "V", 4)
            tick = _integer(tick)
            if index != str(i) or tick <= start or not last <= tick <= end or len(changes) >= limit:
                raise ReadFailure("protocol")
            changes.append((tick, _bits(bits, width)))
            last = tick
            pos += 1
        if pos >= len(lines):
            raise ReadFailure("protocol")
        _, index, truncated = _line(lines[pos], "E", 3)
        if index != str(i):
            raise ReadFailure("protocol")
        waves[name] = dict(
            width=width,
            initial=None if initial == "-" else _bits(initial, width),
            changes=changes,
            truncated=_flag(truncated),
        )
        pos += 1
    if lines[pos:] != ["DONE"]:
        raise ReadFailure("protocol")
    return waves


def _identity(path):
    st = path.stat()
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _run(helper, argv, mib, seconds):
    if not sys.platform.startswith("linux"):
        raise ReadFailure("linux_required")
    guard = Path(__file__).resolve().with_name("fsdb_guard.py")
    cmd = [
        sys.executable,
        "-IB",
        str(guard),
        str(mib << 20),
        str(seconds),
        str(MAX_REPORT),
        str(helper),
        *argv,
    ]
    with tempfile.TemporaryDirectory(prefix="rtl-lens-") as td:
        with tempfile.TemporaryFile(dir=td) as stdout, tempfile.TemporaryFile(dir=td) as stderr:
            # Never accept environment, paths, command text or launch options from MCP.
            env = {
                k: v
                for k, v in os.environ.items()
                if k
                in (
                    "PATH",
                    "HOME",
                    "LD_LIBRARY_PATH",
                    "VERDI_HOME",
                    "NOVAS_HOME",
                    "SNPSLMD_LICENSE_FILE",
                    "LM_LICENSE_FILE",
                    "SYNOPSYS",
                    "SNPS_HOME",
                )
            }
            env.update(LC_ALL="C", TMPDIR=td)
            remaining()
            with subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=stdout,
                stderr=stderr,
                cwd=td,
                env=env,
                start_new_session=True,
            ) as proc:
                failure = "total_timeout"
                try:
                    # Spawn time counts against the overall wall budget. Keep
                    # the CPU limit passed to fsdb_guard an integer.
                    left = remaining()
                    if seconds < left:
                        failure = "timeout"
                    code = proc.wait(timeout=min(seconds, left))
                except (ReadFailure, subprocess.TimeoutExpired):
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    proc.wait()
                    raise ReadFailure(failure) from None
            remaining()
            if code:
                if code == -signal.SIGXFSZ:
                    raise ReadFailure("output")
                stderr.seek(0)
                report = stderr.readline(128)
                message = report.strip()
                if message.startswith(b"mapping_limit"):
                    match = re.fullmatch(rb"mapping_limit\t([1-9][0-9]{0,4})\n", report)
                    stdout.seek(0)
                    if (not match or code != 1 or stderr.read(1) or stdout.read(1)
                            or len(argv) < 5 or not argv[1].isdigit()):
                        raise ReadFailure("protocol")
                    mask = int(match[1])
                    blocked_names(argv[4:], mask)
                    raise ReadFailure("mapping_limit", mask)
                m = re.fullmatch(rb"([a-z_]+)(?:\t([0-9]{1,2}))?", message)
                if m and m[1].decode() in ERRORS:
                    raise ReadFailure(m[1].decode(), int(m[2]) if m[2] else None)
                raise ReadFailure("reader_exit")
            stdout.seek(0)
            data = stdout.read(MAX_REPORT + 1)
    if len(data) >= MAX_REPORT or not data.endswith(b"\n"):
        raise ReadFailure("output")
    try:
        return data[:-1].decode("ascii")
    except UnicodeError:
        raise ReadFailure("protocol") from None


class Fsdb(Source):
    """Reuse capture identity checks. Binary contents only enter the separate reader."""

    def __init__(self, path, helper, mib=4096, seconds=30, signals=8, ticks=1000000,
                 total_seconds=60):
        limits = (
            (mib, 128, 65536), (seconds, 1, 300), (signals, 1, 16),
            (ticks, 1, MAX_TIME), (total_seconds, 1, 300),
        )
        if any(type(v) is not int or not lo <= v <= hi for v, lo, hi in limits):
            raise ValueError("Invalid FSDB limits. Check --fsdb-* option ranges.")
        if not helper or not Path(helper).is_absolute():
            raise ValueError("Supply an absolute --fsdb-reader path to a trusted native helper.")
        try:
            given = Path(path)
            if given.is_symlink() or given.suffix.lower() != ".fsdb":
                raise ValueError
            self._path = given.resolve(strict=True)
            self._stat = self._path.stat()
            self._fd_ctime = None
            self._format = "fsdb"
            self._helper = Path(helper).resolve(strict=True)
            if not stat.S_ISREG(self._stat.st_mode) or not self._helper.is_file():
                raise ValueError
            if not os.access(self._helper, os.X_OK) or not self.fresh():
                raise ValueError
            self._helper_id = _identity(self._helper)
        except (OSError, RuntimeError, ValueError, TypeError):
            raise ValueError("Select an existing regular .fsdb and executable reader.") from None
        self.mib, self.seconds, self.max_signals, self.max_ticks = mib, seconds, signals, ticks
        self.total_seconds = total_seconds
        self._info = None
        # Cache automatic lookups only. Manual metadata probes stay independent.
        self._declarations = {}
        self._owners_supported = True

    def summary(self):
        return dict(
            super().summary(),
            max_signals=self.max_signals,
            max_ticks=str(self.max_ticks),
            reader_mib=self.mib,
            timeout_s=self.seconds,
            total_timeout_s=self.total_seconds,
        )

    def capture_id(self):
        from wave_identity import capture_id

        self._verify_paths()
        try:
            return capture_id(self._path)
        except (OSError, RuntimeError, ValueError):
            raise ReadFailure("stale") from None
        finally:
            self._verify_paths()

    def _verify_paths(self):
        try:
            if not self.fresh() or _identity(self._helper) != self._helper_id:
                raise ReadFailure("stale")
        except OSError:
            raise ReadFailure("unavailable") from None

    def _request(self, *args):
        remaining()
        self._verify_paths()
        try:
            return _run(self._helper, [str(self._path), *args], self.mib, self.seconds)
        except OSError:
            raise ReadFailure("unavailable") from None
        finally:
            self._verify_paths()
            remaining()

    def info(self):
        if self._info is None:
            self._info = _parse_info(self._request("info"))
        else:
            self._verify_paths()
        return dict(self._info)

    def _metadata(self, args, parser):
        remaining()
        key = tuple(args)
        cached = self._declarations.get(key)
        if cached is None:
            paths, *attributes = parser(self._request(*args))
            if len(self._declarations) == 32:
                del self._declarations[next(iter(self._declarations))]
            self._declarations[key] = cached = (tuple(paths), *attributes)
        else:
            self._verify_paths()
        remaining()
        return (list(cached[0]), *cached[1:])

    def scopes(self, leaf, prefix=None):
        if not valid_leaf(leaf) or prefix is not None and not valid_scope(prefix):
            raise ValueError("Use one exact local signal and optional dot-separated scope prefix.")
        args = ["scopes", leaf] + ([prefix] if prefix else [])
        return _parse_scopes(self._request(*args), prefix)

    def owners(self, module, leaf, prefix=None):
        """Resolve the declared module and array family in a single tree pass."""
        if (not valid_leaf(leaf) or prefix is not None and not valid_scope(prefix)
                or not isinstance(module, str) or not re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9$]{0,254}", module)):
            raise ValueError("Use a simple module name, local signal and optional scope prefix.")
        if self._owners_supported:
            key = f"{prefix}.{leaf}" if prefix else leaf
            try:
                return self._metadata(["owners", module, key], lambda s: _parse_owners(s, prefix))
            except ReadFailure as exc:
                if exc.kind != "unsupported":
                    raise
                # Older helpers reject the owners verb before opening the file.
                self._owners_supported = False
        return (*self.scopes(leaf, prefix), "legacy_leaf")

    def elements(self, scope, signal):
        """List up to sixteen declared indexed leaves in one exact instance, without values."""
        if not valid_scope(scope) or not valid_base(signal):
            raise ValueError("Use an exact instance path and one local array name without indices.")
        return _parse_elements(self._request("elements", scope, signal), scope, signal)

    def read(self, scope, names, start, end, changes):
        if (
            not valid_scope(scope)
            or not isinstance(names, list)
            or not 1 <= len(names) <= self.max_signals
            or not all(map(valid_leaf, names))
            or len(set(names)) != len(names)
            or type(changes) is not int
            or not 1 <= changes <= 256
        ):
            raise ValueError("Use distinct local signal names within the configured limits.")
        if not all(isinstance(t, str) and TIME.fullmatch(t) for t in (start, end)):
            raise ValueError("Supply start and end as strings in ticks or physical units.")
        meta = self.info()
        unit = meta["time_unit"]
        left, right = parse_time(start, unit), parse_time(end, unit)
        if left > right or right - left > self.max_ticks:
            raise ValueError(
                "Reverse or oversized window. Check wave_info and narrow the interval."
            )
        if (
            meta["first_tick"]
            and left < int(meta["first_tick"])
            or meta["last_tick"]
            and right > int(meta["last_tick"])
        ):
            raise ReadFailure("range")
        text = self._request(str(left), str(right), str(changes), *(scope + "." + n for n in names))
        return left, right, unit, _parse_values(text, names, left, right, changes, unit)
