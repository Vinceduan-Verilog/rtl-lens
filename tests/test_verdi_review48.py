"""Standalone review checks. Inputs are synthetic. Never open an installed viewer."""

import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import verdi_review as review
from wave_identity import capture_id
from wave_view import render

HOME = Path(__file__).resolve().parents[1]
SCOPE = "tb.g[0].dut"


def _example(identity):
    waves = {
        "word[0][7:0]": dict(width=8, initial="00000000", changes=[], truncated=False),
        "v$ld": dict(width=1, initial="0", changes=[(10, "1")], truncated=False),
        "clk": dict(width=1, initial="0", changes=[(10, "1"), (15, "0"), (20, "1")],
                    truncated=False),
    }
    observed = render(SCOPE, 0, 30, "10ps", waves, "clk", accept=["v$ld"])
    return dict(
        observed, capture_id=identity, source=dict(module="demo", signal="candidate",
                                                  file="rtl/demo.sv", lines=[4, 6]),
        recovery=[dict(omitted=["not_dumped"])],
        next_call=dict(name="wave_read", arguments=dict(select=["not_read"])),
    )


class ReviewCLI(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        self.fsdb = self.root / "sample [probe] $x {z}; 'test'.fsdb"
        self.fsdb.write_bytes(b"\0synthetic")
        self.out = self.root / "review [probe]; 'test'"
        self.sample = _example(capture_id(self.fsdb))
        self.first = self.save(self.sample)

    def save(self, obj, name="a.json"):
        target = self.root / name
        target.write_text(json.dumps(obj), encoding="utf-8")
        return target

    def args(self, *files, launch=False):
        args = ["--fsdb", str(self.fsdb), "--out", str(self.out)]
        for path in files or [self.first]:
            args.extend(["--wave", str(path)])
        if launch:
            args.append("--launch")
        return args

    def invoke(self, *files, launch=False, ok=True):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            status = review.main(self.args(*files, launch=launch))
        self.assertEqual(status, 0 if ok else 2, stderr.getvalue())
        if ok:
            self.assertEqual(shlex.split(stdout.getvalue()), ["cd", str(self.out), "&&",
                                                              *review.VIEWER])
            return json.loads((self.out / "review.json").read_text(encoding="utf-8"))
        self.assertTrue(stderr.getvalue())
        self.assertFalse(stdout.getvalue())
        return stderr.getvalue()

    def test_cli_from_another_directory_uses_observations_only(self):
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-X", "utf8", str(HOME / "lens.py"),
             "verdi-review", *self.args()],
            cwd=str(self.root), capture_output=True, encoding="utf-8", timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(shlex.split(result.stdout), ["cd", str(self.out), "&&", *review.VIEWER])
        self.assertEqual({p.name for p in self.out.iterdir()},
                         {"review.tcl", "review.json", "review.txt"})
        report = json.loads((self.out / "review.json").read_text(encoding="utf-8"))
        self.assertEqual(report["capture_check"], "matched")
        self.assertEqual(report["cursor_tick"], "20")
        self.assertEqual([m["time"] for m in report["markers"]], ["200ps", "100ps"])
        self.assertEqual(list(report["signals"]),
                         [SCOPE + "." + k for k in ("clk", "word[0][7:0]", "v$ld")])
        script = (self.out / "review.tcl").read_text(encoding="ascii")
        self.assertIn("{/tb/g[0]/dut/word[0][7:0]}", script)
        self.assertIn("wvSetCursor -win $w 200", script)
        self.assertIn("wvZoom -win $w 0 300", script)
        for name in ("candidate", "not_read", "not_dumped", "demo.sv"):
            self.assertNotIn(name, script)
        summary = (self.out / "review.txt").read_text(encoding="utf-8")
        for text in ("rtl/demo.sv:4", "rtl/demo.sv:6", "posedge clk", "not_accepted asserted_at"):
            self.assertIn(text, summary)

    def test_mcp_forms_deduplicate_but_keep_gaps_and_partial_end(self):
        text = [dict(type="text", text=json.dumps(self.sample))]
        modern = dict(content=text, structuredContent=self.sample)
        wrapper = self.save(dict(jsonrpc="2.0", result=modern), "mcp.json")
        old = self.save(dict(content=text), "old.json")
        second = dict(self.sample, scope="tb.g[1].dut")
        other = self.save(dict(structuredContent=second), "other.json")
        last = dict(self.sample, start_tick="60", through_tick="80", end_tick="100",
                    status="partial", stops=["byte_limit"], timeline=[dict(tick="70")])
        final = self.save(last, "last.json")
        report = self.invoke(self.first, wrapper, old, other, final)
        self.assertEqual(report["duplicate_inputs"], 2)
        self.assertEqual(len(report["windows"]), 3)
        self.assertEqual(len(report["signals"]), 6)
        self.assertEqual([m["tick"] for m in report["markers"]], ["20", "10", "70"])
        self.assertEqual(report["through_tick"], "80")
        self.assertIn("wvZoom -win $w 0 800", (self.out / "review.tcl").read_text())
        summary = (self.out / "review.txt").read_text(encoding="utf-8")
        for value in ("Gaps", "byte_limit", "60..80", "requested through 100"):
            self.assertIn(value, summary)

    def test_legacy_preview_warns_and_cannot_launch_or_merge(self):
        self.sample.pop("capture_id")
        self.save(self.sample)
        with patch.object(review.subprocess, "Popen") as popen:
            self.invoke(launch=True, ok=False)
            self.invoke(self.first, self.first, ok=False)
            report = self.invoke()
            popen.assert_not_called()
        self.assertEqual(report["capture_check"], "legacy_unverified")
        self.assertIn("WARNING", (self.out / "review.txt").read_text(encoding="utf-8"))

    def test_capture_and_width_mismatches_fail_before_mkdir(self):
        other = self.root / "other.fsdb"
        other.write_bytes(self.fsdb.read_bytes())
        mismatch = dict(self.sample["widths"], **{"v$ld": 2})
        for change in (dict(capture_id=capture_id(other)), dict(capture_id=None),
                       dict(time_unit="1ps"), dict(widths=mismatch)):
            with self.subTest(change=change):
                next_file = self.save(dict(self.sample, **change), "next.json")
                self.invoke(self.first, next_file, ok=False)
        self.fsdb.write_bytes(b"changed")
        self.invoke(ok=False)
        self.assertFalse(self.out.exists())

    def test_bad_results_never_launch_or_create_files(self):
        bad = [
            dict(status="found"), dict(observed=False), dict(observed=1),
            dict(scope="tb.*"), dict(scope="tb.g[probe]"), dict(scope="tb/u"),
            dict(widths={"x}; probe; #": 1}), dict(widths={"x[1:0]": 1}),
            dict(widths={"clk": False}), dict(widths={"clk": 4097}),
            dict(widths={f"a{i}": 1 for i in range(17)}),
            dict(clock="absent"), dict(clock="word[0][7:0]"), dict(edge="both"),
            dict(time_unit="1ps;probe"), dict(start_tick="-1"), dict(start_tick="31"),
            dict(through_tick="10", status="partial"), dict(through_tick="31"),
            dict(through_tick=str(2**53), end_tick=str(2**53)),
            dict(end_tick=str(2**64)), dict(start_tick=0),
            dict(timeline=[dict(tick="12"), dict(tick="12")]),
            dict(timeline=[dict(tick="10"), dict(tick="8")]),
            dict(timeline=[dict(tick="0")]), dict(timeline=[dict(tick="31")]),
            dict(timeline=[dict(tick="1", acceptance="[probe]")]),
            dict(timeline=[{}] * (review.MAX_ROWS + 1)),
            dict(source=dict(file="a\nb")), dict(source=dict(file="a.sv", lines=[0])),
        ]
        with patch.object(review.subprocess, "Popen") as popen:
            for i, change in enumerate(bad):
                with self.subTest(i=i):
                    self.save(dict(self.sample, **change))
                    self.invoke(launch=True, ok=False)
                    self.assertFalse(self.out.exists())
            popen.assert_not_called()

    def test_invalid_and_oversized_wrappers(self):
        different = dict(self.sample, scope="tb.dut")
        inputs = [
            b"[]", b"{", b"\xff", b'{"x":1,"x":2}', b"[" * 1500,
            b" " * (review.MAX_RESPONSE + 1), b'{"x":' + b"1" * 512 + b"}",
            json.dumps(dict(isError=True, structuredContent=self.sample)).encode(),
            json.dumps(dict(content=[dict(type="text", text=json.dumps(different))],
                            structuredContent=self.sample)).encode(),
        ]
        for i, data in enumerate(inputs):
            with self.subTest(i=i):
                self.first.write_bytes(data)
                self.invoke(ok=False)
        self.assertFalse(self.out.exists())

    def test_global_limits(self):
        self.invoke(*([self.first] * (review.MAX_FILES + 1)), ok=False)
        waves = []
        for i in range(1 + review.MAX_SIGNALS // 16):
            widths = {"clk": 1, **{f"x{j}": 1 for j in range(15)}}
            waves.append(self.save(dict(self.sample, scope=f"tb.u{i}", widths=widths,
                                        timeline=[]), f"many{i}.json"))
        self.assertIn("distinct signals", self.invoke(*waves, ok=False))
        self.assertFalse(self.out.exists())

    def test_marker_limit_preserves_all_ticks(self):
        ticks = list(range(1, 51))
        raw = render("tb", 0, 50, "1ns", {
            "x": dict(width=1, initial="0", changes=[(i, str(i % 2)) for i in ticks],
                      truncated=False),
        })
        self.save(dict(raw, capture_id=self.sample["capture_id"]))
        report = self.invoke()
        self.assertEqual(len(report["markers"]), review.MAX_MARKERS)
        self.assertIn("50", [m["tick"] for m in report["markers"]])
        self.assertEqual(len(report["windows"][0]["timeline"]), 50)

    def test_one_tick_has_no_fabricated_transition_or_invalid_zoom(self):
        self.save(dict(self.sample, start_tick="30", through_tick="30", timeline=[]))
        report = self.invoke()
        self.assertFalse(report["markers"])
        self.assertEqual(report["cursor_tick"], "30")
        script = (self.out / "review.tcl").read_text(encoding="ascii")
        self.assertNotIn("wvZoom", script)
        self.assertNotIn("wvSetMarker", script)

    def test_auto_anchor_is_a_candidate_inside_the_returned_prefix_only(self):
        def auto(at):
            return dict(self.sample, auto=dict(window=dict(at=at)))

        self.save(auto("17"))
        other = self.save(auto("20"), "next.json")
        outside = self.save(dict(auto("40"), status="partial", end_tick="50"), "cut.json")
        report = self.invoke(self.first, other, outside)
        self.assertEqual(report["cursor_tick"], "17")
        self.assertEqual([m["tick"] for m in report["markers"]], ["17", "20", "10"])
        self.assertFalse(any(row["tick"] == "17" for row in report["windows"][0]["timeline"]))
        self.assertNotIn("candidate_tick", report["windows"][-1])
        summary = (self.out / "review.txt").read_text(encoding="utf-8")
        self.assertIn("tick 17  auto-window candidate only", summary)

    def test_launch_is_explicit_and_ignores_json_paths_and_scripts(self):
        source = dict(file="../../probe; [probe].tcl", lines=[1])
        self.save(dict(self.sample, source=source, fsdb="wrong.fsdb", command="probe",
                       tcl="probe", viewer="probe", launch=True))
        exe = str(self.root / "trusted" / "verdi")
        with patch.object(review.shutil, "which", return_value=exe) as which, \
                patch.object(review.subprocess, "Popen") as popen:
            with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
                review.main(self.args() + ["--la"])
            self.invoke()
            popen.assert_not_called()
            which.assert_not_called()
            self.out = self.root / "explicit"
            self.invoke(launch=True)
            which.assert_called_once_with("verdi")
            popen.assert_called_once()
            argv = popen.call_args.args[0]
            self.assertEqual(argv, [exe, "-nologo", "-play", "review.tcl"])
            self.assertIs(popen.call_args.kwargs["shell"], False)
            self.assertEqual(popen.call_args.kwargs["cwd"], str(self.out))
            script = (self.out / "review.tcl").read_text()
            self.assertNotIn("wrong.fsdb", script)
            self.assertNotIn("../../", script)

    def test_existing_output_and_nonphysical_inputs(self):
        correct = self.fsdb
        for name in ("empty.fsdb", "missing.fsdb", "text.txt", "folder.fsdb"):
            self.fsdb = self.root / name
            if name == "folder.fsdb":
                self.fsdb.mkdir()
            elif name != "missing.fsdb":
                self.fsdb.write_bytes(b"" if name == "empty.fsdb" else b"data")
            self.invoke(ok=False)
        self.fsdb = correct
        self.assertFalse(self.out.exists())
        self.out.mkdir()
        prior = self.out / "review.tcl"
        prior.write_bytes(b"keep")
        self.invoke(ok=False)
        self.assertEqual(prior.read_bytes(), b"keep")

    def test_recheck_before_generation_and_launch(self):
        identity = self.sample["capture_id"]
        with patch.object(review, "capture_id", side_effect=[identity, "changed"]):
            self.assertIn("changed", self.invoke(ok=False))
        self.assertFalse(self.out.exists())
        with patch.object(review, "capture_id", side_effect=[identity, identity, "changed"]), \
                patch.object(review.shutil, "which", return_value=str(self.root / "verdi")), \
                patch.object(review.subprocess, "Popen") as popen:
            self.assertIn("stale", self.invoke(launch=True, ok=False))
            popen.assert_not_called()

    def test_fsdb_symlink_rejected(self):
        target = self.fsdb
        self.fsdb = self.root / "alias.fsdb"
        try:
            self.fsdb.symlink_to(target)
        except OSError as exc:
            self.skipTest(str(exc))
        self.assertIn("symlink", self.invoke(ok=False))
        self.assertFalse(self.out.exists())


class DirectRead(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        work = tempfile.TemporaryDirectory()
        cls.addClassCleanup(work.cleanup)
        cls.root = Path(work.name).resolve()
        rtl = cls.root / "rtl"
        rtl.mkdir()
        (rtl / "demo.sv").write_text(
            "module demo(input clk, input data, output reg q);\n"
            "always @(posedge clk) q <= data;\nendmodule\n", encoding="ascii",
        )
        cls.fsdb = cls.root / "demo.fsdb"
        cls.fsdb.write_bytes(b"\x00synthetic")
        cls.db = cls.root / "demo.db"
        subprocess.check_output([
            sys.executable, "-IB", str(HOME / "lens.py"), "index", "--root", str(rtl),
            "--db", str(cls.db), "--mode", "full",
        ], timeout=30)

    def setUp(self):
        self.out = self.root / self._testMethodName
        self.args = ["--db", str(self.db), "--fsdb", str(self.fsdb), "--fsdb-reader",
                     sys.executable, "--out", str(self.out)]
        self.params = dict(module="demo", signal="q", start="0", end="30", scope="tb.dut",
                           clock="clk", edge="posedge", select=["clk", "q"])

    @staticmethod
    def fake(helper, argv, mib, seconds):
        if argv[1] == "info":
            return "RTLENS_FSDB_INFO_1\t1ps\t0\t100"
        if argv[1] == "scopes":
            return "RTLENS_FSDB_SCOPES_1\nS\ttb.dut\nDONE\t0"
        if argv[1] == "owners":
            return "RTLENS_FSDB_OWNERS_1\nS\ttb.dut\nDONE\t0"
        rows = ["RTLENS_FSDB_1\t1ps"]
        for i, name in enumerate(argv[4:]):
            rows.append(f"S\t{i}\t1\t0")
            if name == "tb.dut.clk" and int(argv[1]) < 20 <= int(argv[2]):
                rows.append(f"V\t{i}\t20\t1")
            rows.append(f"E\t{i}\t0")
        return "\n".join(rows + ["DONE"])

    def run_direct(self, args, ok=True):
        stderr = io.StringIO()
        with patch("fsdb_reader._run", side_effect=self.fake) as helper, \
                redirect_stdout(io.StringIO()), redirect_stderr(stderr):
            status = review.main(args)
        self.assertEqual(status, 0 if ok else 2, stderr.getvalue())
        if not ok:
            self.assertFalse(self.out.exists())
        return [call.args[1][1:] for call in helper.call_args_list]

    def test_direct_reuses_identical_requests_without_intermediate_files(self):
        before = self.db.read_bytes()
        calls = self.run_direct(self.args + ["--read", json.dumps(self.params),
                                             "--read", json.dumps(self.params, sort_keys=True)])
        self.assertEqual(calls, [["info"], ["0", "30", "32", "tb.dut.clk", "tb.dut.q"]])
        report = json.loads((self.out / "review.json").read_text(encoding="utf-8"))
        self.assertEqual(report["selected_capture_id"], capture_id(self.fsdb))
        self.assertEqual(report["duplicate_inputs"], 1)
        self.assertEqual(report["cursor_tick"], "20")
        self.assertEqual(self.db.read_bytes(), before)
        self.assertEqual([p.name for p in (self.root / "rtl").iterdir()], ["demo.sv"])

    def test_direct_auto_uses_only_bound_log(self):
        log = self.root / "run.log"
        log.write_text("UVM_ERROR @ 25ps: mismatch\n", encoding="ascii")
        auto = dict(module="demo", signal="q", auto=True)
        calls = self.run_direct(self.args + ["--capture", str(log), "--read", json.dumps(auto)])
        self.assertIn(["owners", "demo", "q"], calls)
        report = json.loads((self.out / "review.json").read_text(encoding="utf-8"))
        self.assertEqual(report["windows"][0]["candidate_tick"], "25")
        self.assertEqual(report["cursor_tick"], "25")

    def test_invalid_direct_requests_never_call_helper(self):
        valid = json.dumps(self.params)
        for invalid in ("[]", "{}", '{"module":"a","module":"b"}', " " * 16385,
                        json.dumps(dict(self.params, command="probe"))):
            self.assertFalse(self.run_direct(self.args + ["--read", valid, "--read", invalid],
                                             ok=False))
        self.assertFalse(self.run_direct(self.args[2:] + ["--read", valid], ok=False))
        missing = json.dumps(dict(self.params, module="not_here"))
        self.assertFalse(self.run_direct(self.args + ["--read", missing], ok=False))
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            review.main(self.args + ["--read", valid, "--wave", "unused.json"])


class ReviewTcl(unittest.TestCase):
    """Use a Tcl interpreter without Tk or a display. Only the wv commands are doubles."""

    @classmethod
    def setUpClass(cls):
        try:
            import tkinter
        except ImportError:
            raise unittest.SkipTest("No optional Tcl interpreter")
        cls.tk = tkinter
        try:
            tkinter.Tcl()
        except tkinter.TclError as exc:
            raise unittest.SkipTest(str(exc))

    def play(self, path, *, stamp=None, error=None, **overrides):
        tcl = self.tk.Tcl()
        tcl.eval("rename puts original_puts; proc puts {args} {set ::message $args}")
        calls = []
        responses = {
            "wvCreateWindow": "W", "wvOpenFile": 1, "wvGetFileTimeUnit": "10ps",
            "wvSetWindowTimeUnit": 1, "wvGetWindowTimeUnit": "1ps",
            "wvAddSignal": 1, "wvSetCursor": 1, "wvSetMarker": 1, "wvZoom": 1,
            "wvGetCursor": "1 100 x 1ps",
            "wvGetDisplaySignals": "/tb/g[0]/v$ld tb.g[0].word[15:8] /tb/g[0]/d[2][7:0]",
            "probe": "unexpected",
        }
        for name, result in dict(responses, **overrides).items():
            def record(*args, name=name, result=result):
                calls.append((name, args))
                return result
            tcl.createcommand(name, record)
        signals = {"tb.g[0].v$ld": 1, "tb.g[0].word": 8, "tb.g[0].d[2][7:0]": 8}
        script = review._tcl(path, "10ps", signals, 1, 30, [10, 20], stamp=stamp)
        if error:
            with self.assertRaisesRegex(self.tk.TclError, error):
                tcl.eval(script)
            self.assertEqual(tcl.eval("set ew_review_ok"), "0")
            self.assertIn("EdgeWeave review failed", tcl.eval("set message"))
            if error != "cursor time":
                self.assertFalse(any(k == "wvSetCursor" for k, _ in calls))
        else:
            tcl.eval(script)
            self.assertEqual(tcl.eval("set ew_review_ok"), "1")
            self.assertIn(("wvOpenFile", ("-win", "W", str(path))), calls)
            self.assertIn(("wvAddSignal", ("-win", "W", "/tb/g[0]/d[2][7:0]")), calls)
            self.assertEqual([args[-2:] for k, args in calls if k == "wvSetMarker"],
                             [("EW01", "100"), ("EW02", "200")])
            self.assertIn(("wvSetCursor", ("-win", "W", "100")), calls)
            self.assertIn(("wvZoom", ("-win", "W", "10", "300")), calls)
        self.assertFalse(any(k == "probe" for k, _ in calls))
        return calls

    def test_file_names_and_bus_selectors_are_literal_data(self):
        for name in ('/tmp/a "b [probe] $x } ; probe; {\\q.fsdb', "/tmp/仿真 [probe].fsdb"):
            self.play(name)

    def test_display_and_units_must_match(self):
        self.play("/tmp/a.fsdb", error="FSDB time unit", wvGetFileTimeUnit="1ps")
        self.play("/tmp/a.fsdb", error="window time unit", wvGetWindowTimeUnit="1ns")
        for display in ("", "/tb/g[0]/v$ld /tb/g[0]/word[31:0] /tb/g[0]/d[2][7:0]",
                        "/tb/g[0]/V$ld /tb/g[0]/word[7:0] /tb/g[0]/d[2][7:0]"):
            self.play("/tmp/a.fsdb", error="missing", wvGetDisplaySignals=display)

    def test_merged_views_probe_the_signal_inside_its_own_observation(self):
        names = {"tb.bus": 12, "tb.ready": 1}
        windows = [dict(scope="tb", widths={"ready": 1}, start_tick="2"),
                   dict(scope="tb", widths={"bus": 12}, start_tick="102")]
        script = review._tcl("/tmp/a.fsdb", "10ps", names, 2, 120, [], windows=windows)
        self.assertIn("{/tb/bus} 12 1020", script)
        self.assertIn("{/tb/ready} 1 20", script)

    def test_outer_dimension_needs_a_full_binary_value_and_the_same_path(self):
        display = "/tb/g[0]/v$ld /tb/g[0]/word[1:0] /tb/g[0]/d[2][7:0]"
        for bits in ("00000010", "xX0011zZ"):
            calls = self.play("/tmp/a.fsdb", wvGetDisplaySignals=display,
                              wvGetSigValueByTime=bits)
            self.assertIn(("wvGetSigValueByTime", ("-win", "W", "/tb/g[0]/word",
                                                    "-format", "Bin", "-lz", "-time", "10")), calls)
        for bits in ("11", "000000000", "00xxxxx?", "1111 111", ""):
            self.play("/tmp/a.fsdb", error="missing", wvGetDisplaySignals=display,
                      wvGetSigValueByTime=bits)
        for invalid in ("word[2:0]", "word[15:0]", "other[1:0]"):
            self.play("/tmp/a.fsdb", error="missing",
                      wvGetDisplaySignals=display.replace("word[1:0]", invalid),
                      wvGetSigValueByTime="11111111")
        self.play("/tmp/a.fsdb", error="missing", wvGetDisplaySignals=display)

    def test_viewer_rejects_marker_or_moves_cursor(self):
        self.play("/tmp/a.fsdb", error="marker EW01", wvSetMarker=0)
        self.play("/tmp/a.fsdb", error="cursor time", wvGetCursor="1 200 x 1ps")

    def test_delayed_open_checks_physical_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp).resolve() / "a [probe].fsdb"
            path.write_bytes(b"closed")
            stamp = path.stat()
            self.play(path, stamp=stamp)
            path.write_bytes(b"different")
            self.play(path, stamp=stamp, error="FSDB changed")
            replacement = path.with_name("new.fsdb")
            replacement.write_bytes(b"other!")
            os.utime(replacement, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            replacement.replace(path)
            self.assertEqual(path.stat().st_size, stamp.st_size)
            self.assertEqual(path.stat().st_mtime_ns, stamp.st_mtime_ns)
            self.play(path, stamp=stamp, error="FSDB changed")
