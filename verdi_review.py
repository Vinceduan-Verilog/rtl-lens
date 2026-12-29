"""Prepare a local Verdi review from one FSDB and saved or direct wave_read observations."""

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from contextlib import closing
from pathlib import Path

from evidence import Source
from fsdb_reader import MAX_TIME, SCALE, valid_leaf, valid_scope
from wave_identity import capture_id

MAX_FILES = 16
MAX_RESPONSE = 128 * 1024
MAX_SIGNALS = 128
MAX_ROWS = 512
MAX_MARKERS = 16
VIEWER = ["verdi", "-nologo", "-play", "review.tcl"]


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _path(name):
    path = Path(name)
    _require(name and str(path).isprintable() and len(str(path)) <= 4096
             and path.name not in ("", ".", "..")
             and not (os.name == "nt" and (":" in path.name or path.drive.startswith("\\"))),
             "Select a local path without control characters.")
    return path


def _unique(pairs):
    fields = dict(pairs)
    _require(len(fields) == len(pairs), "Duplicate JSON field.")
    return fields


def _integer(text):
    _require(len(text) <= 20, "Oversized JSON integer.")
    return int(text)


def _json(text):
    try:
        obj = json.loads(text, object_pairs_hook=_unique, parse_int=_integer,
                         parse_constant=_integer)
    except json.JSONDecodeError:
        raise ValueError("Expected one wave_read JSON object.") from None
    _require(isinstance(obj, dict) and not obj.get("isError") and "error" not in obj,
             "Expected a successful wave_read response.")
    return obj


def _response(name):
    # Source checks an ordinary file and bounds the read on the open descriptor.
    try:
        data = Source(_path(name)).configuration(MAX_RESPONSE)
    except ValueError:
        raise ValueError("Select a stable UTF-8 JSON response file of at most 128 KiB.") from None
    obj = _json(data)
    if "result" in obj:
        obj = obj["result"]
        _require(isinstance(obj, dict) and not obj.get("isError") and "error" not in obj,
                 "Expected a successful MCP result.")
    if "content" in obj:
        content = obj["content"]
        _require(isinstance(content, list) and content and isinstance(content[0], dict)
                 and content[0].get("type") == "text" and isinstance(content[0].get("text"), str),
                 "Missing wave_read text in MCP result.")
        payload = _json(content[0]["text"])
        _require(obj.get("structuredContent", payload) == payload,
                 "MCP text and structured result disagree.")
        return payload
    return obj.get("structuredContent", obj)


def _read(args, fsdb):
    """Call the existing bounded, read-only protocol. No project scripts or temporary inputs."""
    import sqlite3

    import protocol
    import wave_tools
    from navigate import Reader

    _require(args.db and args.fsdb_reader, "--read requires --db and --fsdb-reader.")
    calls = []
    for raw in args.read:
        _require(len(raw.encode("utf-8")) <= 16384, "Each --read must fit in 16 KiB.")
        call = _json(raw)
        protocol.validate("wave_read", call, observed=True)
        calls.append(call)
    db = _path(args.db)
    _require(db.is_file() and not db.is_symlink(), "Select an existing local index file.")
    options = argparse.Namespace(fsdb=str(fsdb), fsdb_reader=args.fsdb_reader)
    results, cache = [], {}
    try:
        reader = Reader(db)
        with closing(reader.db):
            wave_tools.attach(reader, options)
            if args.capture is not None:
                protocol.attach(reader, _path(args.capture))
            for call in calls:
                key = json.dumps(call, sort_keys=True)
                if key not in cache:
                    obj = protocol.invoke(reader, "wave_read", call)
                    if obj.get("observed") is not True:
                        if obj.get("status") in ("needs_scope", "ambiguous_scope"):
                            raise ValueError("No observation. Supply a verified instance in scope.")
                        if obj.get("status") in ("needs_time", "ambiguous"):
                            raise ValueError("No observation. Supply one exact failure time in at.")
                        raise ValueError("No observation. Check wave_read and the source plan.")
                    _require("capture_id" in obj, "Missing capture_id on a direct observation.")
                    cache[key] = obj
                results.append(cache[key])
    except sqlite3.Error as exc:
        raise ValueError("Cannot read the selected index: " + str(exc)) from None
    return results


def _tick(value):
    _require(isinstance(value, str) and re.fullmatch(r"(0|[1-9][0-9]{0,19})", value)
             and int(value) <= MAX_TIME, "Expected a decimal FSDB tick string.")
    return int(value)


def _source(obj):
    _require(isinstance(obj, dict), "Invalid source location.")
    file = obj.get("file")
    lines = obj.get("lines", [])
    _require(isinstance(file, str) and 0 < len(file) <= 4096 and file.isprintable()
             and isinstance(lines, list) and len(lines) <= 8
             and all(type(n) is int and 0 < n < 2**53 for n in lines),
             "Invalid source file or line.")
    out = dict(file=file, lines=lines, basis="inferred", scope_verified=False)
    for key in ("module", "signal"):
        if key in obj:
            name = obj[key]
            valid = (isinstance(name, str) and re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9$]{0,254}", name)
                     if key == "module" else valid_leaf(name))
            _require(valid, "Invalid source name.")
            out[key] = name
    if obj.get("partial"):
        out["partial"] = True
    return out


def _window(obj):
    _require(isinstance(obj, dict) and not obj.get("isError") and "error" not in obj
             and obj.get("observed") is True
             and obj.get("status") in ("observed", "partial"),
             "Use observed wave_read data, not a plan, error or empty recovery.")
    scope, widths = obj.get("scope"), obj.get("widths")
    _require(valid_scope(scope) and isinstance(widths, dict) and 1 <= len(widths) <= 16,
             "Expected one exact scope and 1..16 observed signals.")
    for leaf, width in widths.items():
        _require(valid_leaf(leaf) and type(width) is int and 1 <= width <= 4096,
                 "Invalid observed signal name or width.")
        bounds = re.search(r"\[([0-9]+):([0-9]+)\]$", leaf)
        _require(not bounds or abs(int(bounds[1]) - int(bounds[2])) + 1 == width,
                 "Packed range disagrees with observed width.")
    unit = obj.get("time_unit")
    _require(isinstance(unit, str) and SCALE.fullmatch(unit), "Unsupported FSDB time unit.")
    start, through = _tick(obj.get("start_tick")), _tick(obj.get("through_tick"))
    end = _tick(obj.get("end_tick", str(through)))
    _require(start <= through <= end and (through == end or obj["status"] == "partial"),
             "Invalid observed prefix. Check start_tick, through_tick and end_tick.")
    _require(through * int(SCALE.fullmatch(unit)[1]) < 2**53,
             "Time exceeds exact integer coordinates in the viewer.")
    stops = obj.get("stops", [])
    _require(isinstance(stops, list) and len(stops) <= 16
             and all(isinstance(x, str) and re.fullmatch("[a-z][a-z0-9_]{0,47}", x)
                     for x in stops), "Invalid wave_read stop list.")
    out = dict(scope=scope, widths=widths, status=obj["status"], time_unit=unit,
               start_tick=str(start), through_tick=str(through), end_tick=str(end),
               stops=stops, timeline=[])
    if "clock" in obj or "edge" in obj:
        clock, edge = obj.get("clock"), obj.get("edge")
        _require(valid_leaf(clock) and widths.get(clock) == 1
                 and edge in ("posedge", "negedge"), "Expected an observed scalar clock and edge.")
        out.update(clock=clock, edge=edge)
    if "source" in obj:
        out["source"] = _source(obj["source"])
    auto = obj.get("auto")
    window = auto.get("window") if isinstance(auto, dict) else None
    if isinstance(window, dict) and window.get("at") is not None:
        at = _tick(window["at"])
        if start <= at <= through:
            out["candidate_tick"] = str(at)
    for warning in ("edge_warning", "recovery"):
        if obj.get(warning):
            out[warning] = True
    rows = obj.get("timeline")
    _require(isinstance(rows, list) and len(rows) <= MAX_ROWS, "Invalid or oversized timeline.")
    previous = start
    for row in rows:
        _require(isinstance(row, dict), "Invalid timeline entry.")
        tick = _tick(row.get("tick"))
        _require(previous < tick <= through, "Timeline outside the observed prefix or unsorted.")
        previous = tick
        item = dict(tick=str(tick))
        if "acceptance" in row:
            _require("clock" in out
                     and row["acceptance"] in ("accepted", "not_accepted", "unknown"),
                     "Invalid acceptance label.")
            item["acceptance"] = row["acceptance"]
        for flag in ("asserted_at", "ambiguous_clock", "same_tick"):
            if row.get(flag):
                item[flag] = True
        out["timeline"].append(item)
    return out


def _markers(windows):
    # Prefer the first occurrence of each landmark in each window, then the
    # window boundaries and remaining events. Never manufacture a transition.
    ranked = {}
    for window in windows:
        if "candidate_tick" in window:
            ranked[int(window["candidate_tick"])] = -1
        seen = set()
        rows = window["timeline"]
        for i, row in enumerate(rows):
            tick = int(row["tick"])
            rank = 4 if i in (0, len(rows) - 1) else 5
            for j, flag in enumerate(("accepted", "asserted_at", "ambiguous_clock", "same_tick")):
                if flag not in seen and (row.get(flag) or row.get("acceptance") == flag):
                    rank = min(rank, j)
                    seen.add(flag)
            ranked[tick] = min(rank, ranked.get(tick, rank))
    return sorted(ranked, key=lambda t: (ranked[t], t))[:MAX_MARKERS]


def _file_word(path):
    # Newlines and other controls are rejected before rendering. Keep the script
    # ASCII even when the operator's filesystem path contains non-ASCII text.
    name = str(path)
    if not name.isascii():
        data = name.encode("utf-8").hex()
        return "[encoding convertfrom utf-8 [binary format H* {" + data + "}]]"
    return '"' + re.sub(r'([\\$"\[\]{}])', r'\\\1', name) + '"'


_CHECK_SIGNALS = r"""set ew_seen {}
set ew_vectors {}
foreach ew_sig [wvGetDisplaySignals -win $w -all] {
    set ew_sig /[string trimleft [string map {. /} $ew_sig] /]
    lappend ew_seen $ew_sig
    if {[regexp {^(.+)\[([0-9]+):([0-9]+)\]$} $ew_sig _ ew_base ew_hi ew_lo]} {
        scan $ew_hi %d ew_hi
        scan $ew_lo %d ew_lo
        lappend ew_vectors [list $ew_base [expr {1 + abs($ew_hi - $ew_lo)}]]
    }
}
foreach {ew_sig ew_width ew_probe_time} $ew_requested {
    if {[lsearch -exact $ew_seen $ew_sig] < 0 &&
        [lsearch -exact $ew_vectors [list $ew_sig $ew_width]] < 0} {
        # A multidimensional packed bus may show only its outer range.
        # Require its exact base to be visible, then verify the whole value
        # with leading zeroes at one tick inside the original window.
        set ew_packed 0
        foreach ew_vector $ew_vectors {
            set ew_path [lindex $ew_vector 0]
            set ew_outer [lindex $ew_vector 1]
            if {$ew_path ne $ew_sig || $ew_outer >= $ew_width || $ew_width % $ew_outer} {
                continue
            }
            if {![catch {wvGetSigValueByTime -win $w $ew_sig -format Bin -lz -time $ew_probe_time} ew_bits]
                && [string length $ew_bits] == $ew_width && [regexp {^[01xXzZ]+$} $ew_bits]} {
                set ew_packed 1
            }
        }
        if {$ew_packed} {continue}
        error "Signal missing from Verdi display: $ew_sig"
    }
}"""


def _tcl(fsdb, unit, names, start, through, markers, stamp=None, windows=()):
    scale, suffix = SCALE.fullmatch(unit).groups()
    factor = int(scale)
    lines = [
        "# EdgeWeave local review. Leave this window open for inspection.",
        "set ew_review_ok 0",
        "if {[catch {",
        "set ew_fsdb " + _file_word(fsdb),
    ]
    if stamp is not None:
        # A saved command can be run after generation. Tcl exposes timestamps
        # in seconds; the Python side also checks precise metadata at launch.
        checks = [
            '$ew_stat(type) ne "file"', f"$ew_stat(size) != {stamp.st_size}",
            f"$ew_stat(mtime) != {stamp.st_mtime_ns // 10**9}",
            f"$ew_stat(ctime) != {stamp.st_ctime_ns // 10**9}",
        ]
        if os.name == "posix":
            checks += [f"$ew_stat(dev) != {stamp.st_dev}", f"$ew_stat(ino) != {stamp.st_ino}"]
        elif os.name == "nt":
            # Windows Tcl only exposes the low 16 bits of the file number.
            checks.append(f"($ew_stat(ino) & 65535) != {stamp.st_ino & 65535}")
        lines += [
            "file lstat $ew_fsdb ew_stat",
            "if {" + " || ".join(checks) + "} {error {FSDB changed since review generation}}",
        ]
    lines += [
        "set w [wvCreateWindow]",
        "wvOpenFile -win $w $ew_fsdb",
        f"if {{![string equal -nocase [wvGetFileTimeUnit -win $w] {unit}]}} "
        "{error {FSDB time unit differs from wave_read}}",
        f"wvSetWindowTimeUnit -win $w 1 {suffix}",
        f"if {{![string equal -nocase [wvGetWindowTimeUnit -win $w] 1{suffix}]}} "
        "{error {Verdi window time unit was not applied}}",
        "set ew_requested {",
    ]
    probe_times = {}
    for window in windows:
        for leaf in window["widths"]:
            probe_times.setdefault(window["scope"] + "." + leaf, int(window["start_tick"]))
    for name, width in names.items():
        # Checked scope/leaf grammar excludes braces and backslashes. Braces
        # keep generate indices, packed ranges and dollar signs literal in Tcl.
        tick = probe_times.get(name, start) * factor
        lines.append("    {/" + name.replace(".", "/") + "} " + str(width) + " " + str(tick))
    lines += [
        "}",
        "foreach {ew_sig ew_width ew_probe_time} $ew_requested {wvAddSignal -win $w $ew_sig}",
        _CHECK_SIGNALS,
    ]
    for index, tick in enumerate(markers, 1):
        name = f"EW{index:02}"
        cmd = f"wvSetMarker -win $w -keepViewRange -name {name} {tick * factor}"
        lines.append(f"if {{![{cmd}]}} {{error {{Failed to set marker {name}}}}}")
    cursor = (markers[0] if markers else start) * factor
    lines.append(f"wvSetCursor -win $w {cursor}")
    if start < through:
        lines.append(f"wvZoom -win $w {start * factor} {through * factor}")
    lines += [
        "set ew_cursor [wvGetCursor -win $w]",
        f"if {{[lindex $ew_cursor 0] != 1 || [lindex $ew_cursor 1] != {cursor}}} "
        "{error {Verdi cursor time differs from the requested time}}",
        "set ew_review_ok 1",
        "} ew_review_error]} {",
        '    puts stderr "EdgeWeave review failed: $ew_review_error"',
        "    error $ew_review_error",
        "}",
    ]
    return "\n".join(lines) + "\n"


def _manifest(fsdb, identity, responses, launch):
    windows, signals = [], {}
    matched = True
    for obj in responses:
        window = _window(obj)
        if "capture_id" in obj:
            _require(obj["capture_id"] == identity, "capture_id differs from the selected FSDB.")
        else:
            _require(len(responses) == 1 and not launch,
                     "Missing capture_id. Use one legacy preview without --launch.")
            matched = False
        if window in windows:
            continue
        _require(not windows or window["time_unit"] == windows[0]["time_unit"],
                 "Cannot combine different FSDB time units.")
        windows.append(window)
        # Keep the clock first within each new set. Never add an unselected
        # source target, a proposed retry signal or a recovered array base.
        widths = window["widths"]
        for leaf in sorted(widths, key=lambda n: n != window.get("clock")):
            path = window["scope"] + "." + leaf
            _require(signals.setdefault(path, widths[leaf]) == widths[leaf],
                     "Conflicting widths for the same signal.")
            _require(len(signals) <= MAX_SIGNALS, f"Choose at most {MAX_SIGNALS} distinct signals.")
    ticks = _markers(windows)
    start = min(int(w["start_tick"]) for w in windows)
    through = max(int(w["through_tick"]) for w in windows)
    scale, suffix = SCALE.fullmatch(windows[0]["time_unit"]).groups()
    markers = [dict(name=f"EW{i:02}", tick=str(tick), time=f"{tick * int(scale)}{suffix}")
               for i, tick in enumerate(ticks, 1)]
    return dict(
        fsdb=str(fsdb), selected_capture_id=identity,
        capture_check="matched" if matched else "legacy_unverified",
        time_unit=windows[0]["time_unit"], start_tick=str(start), through_tick=str(through),
        cursor_tick=str(ticks[0] if ticks else start), markers=markers, signals=signals,
        windows=windows, duplicate_inputs=len(responses) - len(windows),
    )


def _summary(report):
    lines = [
        "EdgeWeave | local Verdi review",
        "FSDB: " + report["fsdb"],
        "Capture check: " + report["capture_check"] + " (file metadata only)",
        "Open in a trusted Linux shell: " + report["command"],
        "",
        "Tick size: " + report["time_unit"],
        f"Display span: {report['start_tick']}..{report['through_tick']} ticks"
        f" | cursor at {report['cursor_tick']}",
        "Coverage is per window. Gaps in the display span are not observations.",
        "Source locations and handshakes are inferred. Verify the instance and RTL revision.",
        "Use values before the edge. Same-tick ordering and simulator regions are unknown.",
    ]
    if report["capture_check"] != "matched":
        lines.insert(1, "WARNING: no capture_id. Check this legacy response before opening.")
    for index, window in enumerate(report["windows"], 1):
        lines += [
            "",
            f"{index}. {window['scope']} | {window['status']} | "
            f"{window['start_tick']}..{window['through_tick']} ticks"
            f" (requested through {window['end_tick']})",
            "  Observed: " + ", ".join(f"{n} ({w}b)" for n, w in window["widths"].items()),
        ]
        if "clock" in window:
            lines.append(f"  Clock: {window['edge']} {window['clock']}")
        if window.get("edge_warning"):
            lines.append("  Check the default sampling edge against the RTL.")
        if window.get("recovery"):
            lines.append("  Selection recovered. Check omitted nets or array samples in the input.")
        if window["stops"]:
            lines.append("  Stops: " + ", ".join(window["stops"]))
        source = window.get("source")
        if source:
            locations = ", ".join(f"{source['file']}:{n}" for n in source["lines"])
            target = ".".join(source[k] for k in ("module", "signal") if k in source)
            partial = " (partial)" if source.get("partial") else ""
            lines.append(f"  Source{partial}: {locations or source['file']} {target}".rstrip())
        rows = {row["tick"]: row for row in window["timeline"]}
        lines.append(f"  Timeline: {len(rows)} returned ticks. See review.json for all ticks.")
        for marker in report["markers"]:
            row = rows.get(marker["tick"], {})
            candidate = marker["tick"] == window.get("candidate_tick")
            if row or candidate:
                labels = [row.get("acceptance", "")]
                labels += [k for k in ("asserted_at", "ambiguous_clock", "same_tick") if k in row]
                if candidate:
                    labels.append("auto-window candidate only")
                label = " ".join(filter(None, labels))
                note = f"  {marker['name']}  {marker['time']}  tick {marker['tick']}  {label}"
                lines.append(note.rstrip())
    return "\n".join(lines) + "\n"


def _write(path, data):
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(data)


def _prepare(args):
    _require(len(args.fsdb) == len(args.out) == 1, "Supply one --fsdb and one --out.")
    given = _path(args.fsdb[0])
    _require(given.suffix.lower() == ".fsdb" and not given.is_symlink()
             and given.is_file() and given.stat().st_size and os.access(given, os.R_OK),
             "Select one existing, readable, nonempty regular .fsdb file without a symlink.")
    fsdb = given.resolve(strict=True)
    dest = _path(args.out[0])
    out = dest.parent.resolve(strict=True) / dest.name
    _require(str(fsdb).isprintable() and str(out).isprintable(),
             "Unsupported control character in resolved path.")
    _require(not out.exists() and not out.is_symlink(), "--out must be a new directory.")
    identity = capture_id(fsdb)
    _require(1 <= len(args.wave or args.read) <= MAX_FILES, f"Choose 1..{MAX_FILES} inputs.")
    if args.wave:
        _require(args.db is None and args.fsdb_reader is None and args.capture is None,
                 "--db, --fsdb-reader and --capture are only for --read.")
        responses = [_response(name) for name in args.wave]
    else:
        responses = _read(args, fsdb)
    report = _manifest(fsdb, identity, responses, args.launch)
    report["command"] = shlex.join(["cd", str(out)]) + " && " + shlex.join(VIEWER)
    script = _tcl(fsdb, report["time_unit"], report["signals"], int(report["start_tick"]),
                  int(report["through_tick"]), [int(m["tick"]) for m in report["markers"]],
                  stamp=fsdb.stat(), windows=report["windows"])
    _require(capture_id(fsdb) == identity, "FSDB changed while preparing review.")
    out.mkdir(mode=0o700)
    _write(out / "review.json", json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    _write(out / "review.txt", _summary(report))
    _write(out / "review.tcl", script)
    if report["capture_check"] != "matched":
        print("WARNING: no capture_id. Verify the selected FSDB before opening.", file=sys.stderr)
    if args.launch:
        executable = shutil.which(VIEWER[0])
        _require(executable and os.path.isabs(executable),
                 "Review prepared. Install Verdi on a trusted absolute PATH to launch.")
        _require(capture_id(fsdb) == identity, "FSDB changed. Review is stale. Launch cancelled.")
        with (out / "launch.log").open("xb") as log:
            child = subprocess.Popen(
                [executable, *VIEWER[1:]], cwd=str(out), stdin=subprocess.DEVNULL,
                stdout=log, stderr=subprocess.STDOUT, shell=False, start_new_session=True,
            )
        print(f"Started process {child.pid}. Check launch.log and the window.", file=sys.stderr)
    return report["command"]


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="lens.py verdi-review", description=__doc__, allow_abbrev=False,
    )
    parser.add_argument("--fsdb", required=True, action="append",
                        help="One trusted, closed, local FSDB used for the observations")
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--wave", action="append", help="Saved wave_read JSON file. Repeatable")
    inputs.add_argument("--read", action="append", metavar="JSON",
                        help="Run a wave_read arguments object on the same FSDB. Repeatable")
    parser.add_argument("--db", help="Existing read-only index for --read")
    parser.add_argument("--fsdb-reader", help="Absolute trusted helper path for --read")
    parser.add_argument("--capture", help="Optional completed local event log for --read")
    parser.add_argument("--out", required=True, action="append", help="New private directory")
    parser.add_argument("--launch", action="store_true",
                        help="Start the installed Verdi now. Default: prepare files only")
    args = parser.parse_args(argv)
    try:
        print(_prepare(args))
    except (ValueError, OSError, RuntimeError, OverflowError) as exc:
        print(f"verdi-review: {exc}", file=sys.stderr)
        return 2
    return 0
