"""Compile the production reader against a synthetic, test-only FFR implementation."""

import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))
from fsdb_reader import _parse_elements, _parse_info, _parse_owners, _parse_scopes, _parse_values


def run_suite(tmp, bounded=False, dependencies=False):
    binary = tmp / ("probe.exe" if os.name == "nt" else "probe")
    subprocess.run(
        [
            os.environ.get("CXX", "g++"),
            "-std=c++17",
            "-O2",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-DRTL_LENS_MOCK_READER",
            *(["-DRTL_LENS_BOUNDED_PORTS"] if bounded else []),
            *(["-DRTL_LENS_BOUNDED_DEPS"] if dependencies else []),
            "-I",
            str(HERE),
            str(ROOT / "native" / "fsdb" / "reader.cpp"),
            "-o",
            str(binary),
        ],
        check=True,
        cwd=tmp,
        timeout=120,
    )
    fixture = tmp / "demo.fsdb"
    fixture.write_bytes(b"")
    calls = 0

    def execute(*args, mode="", error=""):
        nonlocal calls
        calls += 1
        log = tmp / "calls.txt"
        log.write_text("")
        run = subprocess.run(
            [str(binary), str(tmp / "demo.fsdb"), *map(str, args)],
            capture_output=True,
            timeout=10,
            env=dict(os.environ, SDK_STUB=mode, SDK_AUDIT=str(log)),
        )
        assert bool(run.returncode) == bool(error), (args, mode, run.returncode, run.stderr)
        assert run.stderr == ((error + "\n").encode() if error else b""), (args, mode, run.stderr)
        if error.startswith("mapping_limit"):
            assert run.returncode == 1 and run.stdout == b""
        assert b"private" not in run.stdout and b"demo.fsdb" not in run.stdout
        assert len(run.stdout) < 8 << 20
        assert error or run.stdout.endswith(b"\n")
        assert b"\r" not in run.stdout
        return run.stdout[:-1].decode("ascii"), log.read_text().splitlines()

    def query(*names, mode="", first=0, last=90, count=10):
        out, trail = execute(first, last, count, *["tb.dut." + n for n in names], mode=mode)
        assert trail.count("load") == 1
        called = trail.index("load")
        assert trail[called - 3 : called] == ["verify", f"window {first} {last}", "verify"], trail
        assert trail[called + 1] == "verify"
        assert trail[-2:] == ["unload", "close"]
        return _parse_values(out, names, first, last, count, "1ps"), trail

    value, trail = execute("info")
    assert _parse_info(value) == dict(time_unit="1ps", first_tick="0", last_tick="10000")
    assert trail == ["check", "open", "close"]
    assert _parse_info(execute("info", mode="ns")[0])["time_unit"] == "10ns"
    assert _parse_info(execute("info", mode="no_bounds")[0])["first_tick"] is None
    assert _parse_info(execute("info", mode="old")[0])["time_unit"] == "1ps"
    for mode, error in [
        ("invalid", "open"),
        ("open", "open"),
        ("bad_scale", "timescale"),
        ("analog", "timescale"),
    ]:
        execute("info", mode=mode, error=error)

    for leaf, prefix, expected in [
        ("clk", "", ["tb.dut", "tb.dut.gen[0]", "tb.dut2"]),
        ("clk", "tb.dut", ["tb.dut", "tb.dut.gen[0]"]),
        ("clk", "tb.du", []),
        ("clk", "tb.dut.gen[0]", ["tb.dut.gen[0]"]),
        ("data[3:0]", "", ["tb.dut"]),
        ("array[1]", "", ["tb.dut"]),
        ("array", "", []),
        ("bus[0:3]", "", ["tb.dut"]),
        ("bus[3:0]", "", []),
        ("unknown", "", []),
        ("valid", "", ["tb.other" + str(i) for i in range(16)]),
    ]:
        out, trail = execute("scopes", leaf, *([prefix] if prefix else []))
        assert _parse_scopes(out, prefix) == (expected, leaf == "valid")
        assert trail == ["check", "open", "tree", "close"]

    for owner, leaf, expected in [
        ("demo", "clk", ["tb.dut"]),
        ("container", "clk", ["tb.dut.gen[0]", "tb.dut2"]),
        ("demo", "array", ["tb.dut"]),
        ("demo", "tb.dut.array[1]", ["tb.dut"]),
        ("demo", "tb.dut2.clk", []),
        ("demo", "hidden_field", []),
        ("unrelated", "data", []),
    ]:
        out, trail = execute("owners", owner, leaf)
        assert _parse_owners(out, None) == (expected, False, "module_and_leaf")
        assert trail == ["check", "open", "tree", "close"]
    out, trail = execute("owners", "demo", "clk", mode="untyped")
    assert _parse_owners(out, None) == (["tb.dut", "tb.dut.gen[0]", "tb.dut2"], False, "untyped_dump")
    assert "load" not in trail

    for scope, name, expected in [
        ("tb.dut", "array", ["array[1]"]),
        ("tb.dut", "data", []),
        ("tb.dut.gen[0]", "array", []),
    ]:
        out, trail = execute("elements", scope, name)
        assert _parse_elements(out, scope, name) == (expected, False)
        assert trail == ["check", "open", "tree", "close"]
    out, trail = execute("elements", "tb.dut", "fifo", mode="many_words")
    words, cut = _parse_elements(out, "tb.dut", "fifo")
    assert cut and len(words) == len(set(words)) == 16 and "load" not in trail

    wave, trail = query("clk", "data", "rst_n", "clk_alias", "data[3:0]", "array[1]", "bus[0:3]")
    assert [s for s in trail if s.startswith("add")] == [
        "add 1",
        "add 2",
        "add 3",
        "add 6",
        "add 7",
    ]
    assert wave["clk"] == wave["clk_alias"]
    assert wave["data"] == wave["data[3:0]"] == wave["array[1]"] == wave["bus[0:3]"]
    assert wave["data"] == dict(
        width=4,
        initial="01xz",
        changes=[(15, "0011"), (25, "1111"), (25, "xxxx"), (25, "zz00"), (50, "0101")],
        truncated=False,
    )
    wave, trail = query("data", "clk", "late", "empty", first=25, last=25)
    assert wave["data"] == dict(width=4, initial="zz00", changes=[], truncated=False)
    assert wave["clk"]["initial"] == "0" and wave["late"]["initial"] == "1"
    assert wave["empty"]["initial"] is None
    assert trail.count("seek 25") == 3
    wave, _ = query("data", "late", first=21, last=25, count=2)
    assert wave["data"] == dict(
        width=4, initial="0011", changes=[(25, "1111"), (25, "xxxx")], truncated=True
    )
    assert wave["late"] == dict(width=1, initial=None, changes=[(25, "1")], truncated=False)
    wave, _ = query("data", first=21, last=25, count=3)
    assert not wave["data"]["truncated"]
    assert query("clk", mode="short")[0]["clk"]["initial"] == "0"
    wave, _ = query("delay", first=(1 << 32) + 2, last=(1 << 32) + 5, mode="long")
    assert wave["delay"] == dict(
        width=1, initial="x", changes=[((1 << 32) + 3, "z"), ((1 << 32) + 5, "0")], truncated=False
    )
    wave, _ = query("clk", first=(1 << 64) - 1, last=(1 << 64) - 1, mode="no_bounds")
    assert wave["clk"]["initial"] == "1"
    wave, _ = query("clk", mode="same_value")
    assert wave["clk"]["changes"] == [(10, "0"), (10, "1"), (20, "1")]

    for mode, error in [
        ("old", "window"),
        ("reject", "window"),
        ("ignored", "window"),
        ("stale_window", "window"),
        ("add", "load"),
        ("ignored_id", "load"),
        ("tree", "tree"),
    ]:
        out, trail = execute(0, 20, 2, "tb.dut.clk", mode=mode, error=error)
        assert "load" not in trail and not out
    for mode, error in [
        ("bad_width", "width\t0"),
        ("load", "load"),
        ("read", "read\t0"),
        ("unknown_bit", "unsupported\t0"),
        ("out_of_order", "read\t0"),
    ]:
        execute(0, 20, 2, "tb.dut.clk", mode=mode, error=error)
    for leaf, error in [
        ("missing", "missing"),
        ("data[0:3]", "missing"),
        ("conflict", "ambiguous"),
        ("hidden_field", "missing"),
        ("computed", "unsupported"),
        ("disagree", "ambiguous"),
        ("incorrect[3:0]", "missing"),
        ("incorrect", "missing"),
        ("large", "width"),
        ("strength", "unsupported"),
        ("analog", "unsupported"),
    ]:
        _, trail = execute(0, 25, 1, "tb.dut.clk", "tb.dut." + leaf, error=error + "\t1")
        assert "load" not in trail and not any(s.startswith("add") for s in trail)
    execute(0, 25, 1, "tb.dut.data", mode="ambiguity", error="ambiguous\t0")
    for a, b, n in [
        (10, 0, 1),
        (-1, 2, 1),
        (0, 3, 0),
        (0, 10, 257),
        (0, 10001, 1),
        (0, 1 << 64, 1),
    ]:
        _, trail = execute(a, b, n, "tb.dut.clk", error="range")
        assert "load" not in trail
    for bad in [
        "clk",
        "tb.*",
        "tb..clk",
        "tb.u[1:0].clk",
        "tb.dut.clk[*]",
        "tb.dut.x\n",
        "A." + "b" * 129,
        "a" * 385 + ".b",
    ]:
        _, trail = execute(0, 10, 1, bad, error="unsupported\t0")
        assert not trail
    for args in [
        ("scopes", "*"),
        ("owners", "demo", ".clk"), ("owners", "demo", "tb.*"),
        ("owners", "demo[1]", "clk"), ("owners", "demo", "clk", "tb"),
        ("scopes", "clk", "tb.*"),
        ("scopes", "clk", "tb", "dut"),
        (0, 10, 1),
        (0, 10, 1, *(["tb.dut.clk"] * 17)),
    ]:
        assert not execute(*args, error="unsupported")[1]
    wide, trail = query(*["wide" + str(i) for i in range(16)], first=0, last=259, count=256)
    assert all(
        s["truncated"] and s["width"] == 4096 and 100 < len(s["changes"]) < 256
        for s in wide.values()
    )
    assert len([s for s in trail if s.startswith("add")]) == 16
    assert len(query("wide0", first=0, last=256, count=256)[0]["wide0"]["changes"]) == 256

    for mode, first, last in [
        ("gap", 9, 12),
        ("gap", 14, 20),
        ("gap", 12, 14),
        ("gap", 0, 35),
        ("gap", 13, 13),
        ("gap_big", (1 << 32) + 2, (1 << 32) + 2),
        ("gap_origin", 0, 0),
        ("gap_pair", 13, 13),
        *(
            (s, 1, 11)
            for s in ("gap_fail", "gap_zero", "gap_null", "gap_unknown", "gap_bad", "gap_far")
        ),
    ]:
        text, trail = execute(first, last, 10, "tb.dut.clk", mode=mode, error="dump_off")
        assert text == "" and "load" not in trail and "tree" not in trail
        assert all(not s.startswith("add ") for s in trail)
    for args in [("info",), ("scopes", "clk")]:
        assert "ranges" not in execute(*args, mode="gap_fail")[1]
    wave, trail = query("clk", first=5, last=11, mode="gap")
    assert wave["clk"]["initial"] == "0" and wave["clk"]["changes"] == [(10, "1")]
    assert trail.index("ranges") < trail.index("tree")
    wave, _ = query("clk", "data", first=16, last=26, mode="gap")
    assert wave["clk"]["initial"] is None and wave["clk"]["changes"] == [(20, "0")]
    assert wave["data"]["initial"] == "0011" and wave["data"]["changes"][-1] == (25, "zz00")
    wave, _ = query("clk", "data", first=16, last=26, mode="gap_clip")
    assert wave["clk"]["initial"] is None and wave["data"]["initial"] is None
    assert wave["clk"]["changes"] == [(20, "0")]
    assert query("data", first=16, last=19, mode="gap_end")[0]["data"]["initial"] is None
    assert query("data", first=15, last=15, mode="gap")[0]["data"]["initial"] is None
    wave, _ = query("data", "rst_n", first=19, last=20, mode="gap_pair")
    assert wave["data"]["initial"] is None and wave["rst_n"]["initial"] == "1"
    assert query("clk", first=1, last=1, mode="gap_origin")[0]["clk"]["initial"] is None
    assert (
        query("delay", first=(1 << 32) + 4, last=(1 << 32) + 5, mode="gap_big")[0]["delay"][
            "initial"
        ]
        == "z"
    )

    def check_large_rejection(names, ids, mask=0):
        # Exact call order excludes extra probes, a window, a load and any retry.
        error = f"mapping_limit\t{mask}" if mask else "load"
        paths = ["tb.dut." + n for n in names]
        out, trail = execute(0, 20, 2, *paths, mode="port_huge", error=error)
        selection = [call for i in ids for call in (f"add {i}", f"member {i}")]
        assert not out and trail == ["check", "open", "tree", "reset", *selection, "close"], trail

    # An empty regular file cannot opt into deferred port resolution.
    _, trail = execute(0, 20, 2, "tb.dut.clk", mode="port_ok", error="load")
    assert "load" not in trail
    check_large_rejection(["clk"], [1])
    fixture.write_bytes(b"x")
    check_large_rejection(["clk"], [1], 1 if dependencies else 0)
    check_large_rejection(["bad_port"], [4098])
    assert query("data", mode="port_huge")[0]["data"]["initial"] == "01xz"
    _, trail = execute(0, 20, 2, "tb.dut.data", mode="port_huge_load", error="load")
    assert trail.count("load") == 1
    _, trail = execute(
        0, 20, 2, "tb.dut.clk", "tb.dut.computed", mode="port_huge", error="unsupported\t1"
    )
    assert trail == ["check", "open", "tree", "close"]
    if dependencies:
        check_large_rejection(["edge_port"], [4097], 1)
        check_large_rejection(["data", "clk", "clk_alias", "rst_n", "empty"], [2, 1, 3, 11], 22)
        wide_names = [f"wide{i}" for i in range(15)]
        check_large_rejection([*wide_names, "clk"], [*range(100, 115), 1], 32768)
        check_large_rejection(["clk"] * 16, [1], 65535)
        check_large_rejection(["clk", "bad_port"], [1, 4098])
        _, trail = execute(
            0, 20, 2, "tb.dut.clk", "tb.dut.data", mode="port_huge_add", error="load"
        )
        assert trail == ["check", "open", "tree", "reset", "add 1", "add 2", "close"]
    else:
        check_large_rejection(["clk", "data"], [1])
    if not bounded:
        _, trail = execute(0, 20, 2, "tb.dut.clk", mode="port_ok", error="load")
        assert "load" not in trail
    else:
        for mode in ("port_no_limit", "port_computed"):
            _, trail = execute(0, 20, 2, "tb.dut.clk", mode=mode, error="load")
            assert "load" not in trail
            assert ("computed 1" in trail) == (mode == "port_computed")
        if dependencies:
            assert query("clk", mode="port_excess")[0]["clk"]["initial"] == "0"
            assert query("clk", mode="port_sixteen")[0]["clk"]["initial"] == "0"
            out, trail = execute(0, 20, 2, "tb.dut.clk", mode="port_seventeen", error="dependency_limit")
            assert not out and "load" in trail and "traverse 1" not in trail
        else:
            execute(0, 20, 2, "tb.dut.clk", mode="port_excess", error="load")
        for mode in ("port_empty", "ignored_id"):
            out, trail = execute(0, 20, 2, "tb.dut.clk", mode=mode, error="load")
            assert not out and "load" in trail and "traverse 1" not in trail
        out, trail = execute(0, 20, 2, "tb.dut.clk", "tb.dut.data", mode="port_lost", error="load")
        assert not out and "load" in trail and "traverse 1" not in trail
        out, trail = execute(0, 20, 2, "tb.dut.empty", mode="port_ok", error="read\t0")
        assert not out and "traverse 11" in trail
        out, trail = execute(0, 20, 2, "tb.dut.data", "tb.dut.empty", mode="port_ok", error="read\t1")
        assert not out and "traverse 11" in trail and "traverse 2" not in trail
        mixed, trail = query("clk", "data", mode="port_ok")
        assert trail.count("traverse 1") == trail.count("traverse 2") == 1
        assert mixed["clk"]["changes"][:2] == [(10, "1"), (20, "0")]
        with fixture.open("r+b") as stream:
            stream.truncate(64 << 20)
        assert query("clk", mode="port_ok")[0]["clk"]["initial"] == "0"
        check_large_rejection(["clk"], [1], 1 if dependencies else 0)
        with fixture.open("ab") as stream:
            stream.write(b"x")
        check_large_rejection(["clk"], [1])
        _, trail = execute(0, 20, 2, "tb.dut.clk", mode="port_ok", error="load")
        assert "load" not in trail
        # Direct selection must still work above the opt-in size ceiling.
        assert query("clk")[0]["clk"] == mixed["clk"]
    label = "bounded dependencies" if dependencies else "bounded ports" if bounded else "strict"
    print(f"PASS {calls} {label} helper invocations, protocol validators and simulated SDK faults")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions must be enabled")
    with TemporaryDirectory(prefix="rtl-lens-ffr-") as folder:
        run_suite(Path(folder))
        run_suite(Path(folder), bounded=True)
        run_suite(Path(folder), bounded=True, dependencies=True)
