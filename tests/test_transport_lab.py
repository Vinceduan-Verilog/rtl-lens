"""Transport roles, narrow dependency recovery and per-lane evidence."""
import unittest
from unittest.mock import Mock

import debug_intent
import debug_start
import wave_tools
from fsdb_reader import ReadFailure
from wave_recovery import ReadHint, planned_call, read_window
from wave_view import render


def net(initial, *changes):
    return dict(width=len(initial), initial=initial, changes=changes, truncated=False)


class TransportIntent(unittest.TestCase):
    def test_pair_storage_with_local_owner_without_crossing_files(self):
        import debug_excerpts
        src = dict(kind="driver", tier="full", file="bridge.sv", module="channel")
        signals = [dict(src, signal="rx_buffer", line=19),
                   dict(src, signal="free", line=33, module="other"),
                   dict(src, signal="mask_available", line=51, file="second.sv"),
                   dict(src, signal="free_tag", line=87)]
        case = dict(categories=["ordering"], signals=signals)
        self.assertEqual([(r, a["line"]) for r, a, _ in debug_excerpts._targets(case)],
                         [("lead", 19), ("ownership", 87)])
        self.assertEqual(len(list(debug_excerpts._targets(dict(case, categories=["data"])))), 1)

    def test_bounded_preview_requires_correct_direction_and_same_interface(self):
        role = debug_intent.parse("错序混入下一笔读响应，回包乱序")
        def port(name, side):
            return {"kind":"port", "name":name, "target":side}
        base = [port("s_rvalid_i","input"),port("s_rlast_i","input"),port("s_rready_o","output")]
        incoming = port("result_ready_i","input")
        good = base + [port("result_valid_o","output"),incoming]
        wrong = base + [port("other_valid_o","output"),incoming]
        flipped = base + [port("result_valid_i","input"),incoming]
        self.assertGreater(debug_start._transport_ports(good,role),
                           debug_start._transport_ports(wrong,role))
        self.assertEqual(debug_start._transport_ports(flipped,role),0)
        self.assertEqual(debug_start._transport_ports(good,debug_intent.parse("普通暂停")),0)

    def test_preview_does_not_join_an_error_output_and_unrelated_address(self):
        role = debug_intent.parse("读写同时错误，首错地址错误")
        def port(name, side):
            return {"kind":"port", "name":name, "target":side}
        base = [port("rresp","input"),port("bresp","input"),port("error","output"),port("ar_addr","output")]
        self.assertEqual(debug_start._transport_ports(base,role),0)
        self.assertGreater(debug_start._transport_ports(base+[port("first_error_address","output")],role),0)

    def test_returns_require_corruption_and_order_context(self):
        for s in ("读回包无异常，暂停指令未生效", "reset during read", "DMA responds after a stall",
                  "request accepted, out of order return", "寄存器诊断读写正常"):
            self.assertFalse({"response_order", "fault_priority", "stream_hold"} &
                             set(debug_intent.parse(s).roles))

    def test_renamed_release_candidates(self):
        for q in ("读响应乱序，恢复后数据串入下一条", "out of order reads, next request overwrites payload"):
            a = debug_intent.parse(q)
            self.assertIn("response_order", a.roles)
            rd = a.rank("bus", "free_read", "driver", "~rd_busy", "", "")[0]
            wr = a.rank("bus", "free_write", "driver", "~wr_busy", "", "")[0]
            self.assertGreater(rd, wr)
            self.assertEqual(a.rank("bus", "free_read", "port", "", "", "")[0], 0)

    def test_renamed_shared_resources(self):
        for s in ("两路交替，背压后出现旧数据", "stale payload after switching channels during a stall"):
            a = debug_intent.parse(s)
            self.assertIn("stream_hold", a.roles)
            self.assertGreater(a.rank("bridge", "held_payload", "driver", "bank_word", "v", "posedge clk")[0],
                               a.rank("bridge", "pause_mode", "driver", "1", "wr_en", "posedge clk")[0])

    def test_priority_context_and_normal_write(self):
        a = debug_intent.parse("simultaneous read and write errors, wrong first address")
        self.assertIn("fault_priority", a.roles)
        p = a.rank("log", "first_error_addr", "driver", "src_addr",
                   "read_error && !write_error", "posedge c")
        self.assertGreater(p[0], 60)
        self.assertNotIn("fault_priority", debug_intent.parse("同时读写同一个正常地址").roles)


class Bits(unittest.TestCase):
    def test_direction_nonzero_low_index(self):
        for sig, good, other in [("v[5:4]", "v[4]", "v[5]"), ("v[4:5]", "v[5]", "v[4]")]:
            signals = {"clk":net("0",(5,"1")), sig:net("01",(5,"10"))}
            out = render("dut", 0, 10, "1ps", signals, clock="clk", accept=[good])
            self.assertEqual(out["acceptance"]["first_accepted_tick"], "5")
            out = render("dut", 0, 10, "1ps", signals, clock="clk", accept=[other])
            self.assertEqual(out["acceptance"]["accepted"], 0)
            self.assertEqual(out["timeline"][0]["asserted_at"], [other])

    def test_ambiguous_width_and_range_mismatch(self):
        for values in [{"q[1:0]":net("000")}, {"q[2:1]":net("01")},
                       {"q[0:1]":net("01"), "q[1:0]":net("01")}, {"q":net("01")},
                       {"q[0]":net("0"), "q[1:0]":net("01")}]:
            with self.assertRaises(ValueError):
                render("dut",0,8,"1ps",dict(values,clk=net("0",(5,"1"))),clock="clk",accept=["q[0]"])

    def test_unknown_other_lane_and_hex(self):
        for bits, expected in (("x1","accepted"),("1z","unknown"),("z0","not_accepted"),
                               ("00000000001","accepted"),("00001000000","not_accepted")):
            sig = "v[%d:0]" % (len(bits)-1)
            w = {"clk":net("0",(3,"1")),sig:net(bits),"ready":net("1")}
            out = render("tb",0,5,"1ps",w,"clk",accept=["v[0]","ready"])
            self.assertEqual(out["timeline"][0]["acceptance"],expected)


class Subsets(unittest.TestCase):
    def setUp(self):
        self.w = Mock(max_signals=8,max_ticks=200,total_seconds=3)
        self.w.info.return_value=dict(time_unit="1ps",first_tick="0",last_tick="50")
        self.args=dict(scope="dut",signal="data",module="transport",start="1",end="40",
                       clock="c",edge="posedge")
        self.plan=dict(status="found",signals=["data","c","en","idx","a","b","u","v"],
                       roles={"c":["clock"]},indexed=[dict(base="data",index="idx")],
                       file="a.sv",coverage={"partial":False},freshness={"status":"verified"},
                       evidence=[])

    def test_only_one_smaller_automatic_retry(self):
        self.w.read.side_effect=[ReadFailure("dependency_limit"),ReadFailure("dependency_limit")]
        with self.assertRaises(ReadFailure):
            read_window(self.w,self.plan,dict(self.args,accept=["en"]))
        calls=self.w.read.call_args_list
        self.assertEqual(len(calls),2)
        self.assertEqual(calls[1].args[1],["data","c","en","idx"])
        self.assertEqual(calls[1].args[2:],calls[0].args[2:])

    def test_explicit_conditions_never_removed(self):
        for exc in ("dependency_limit","timeout","total_timeout","dump_off","load","protocol"):
            self.w.read.reset_mock()
            self.w.read.side_effect=ReadFailure(exc)
            with self.assertRaises(ReadFailure):
                read_window(self.w,self.plan,dict(self.args,select=["data","c","en"],accept=["en"]))
            self.w.read.assert_called_once()

    def test_explicit_overflow_only_suggests_an_exact_subset(self):
        self.plan["signals"] = ["data", "c", "v", "r", "other"]
        args = dict(self.args, select=["data[7]", "c", "v[1:0]", "r[1:0]", "other"],
                    accept=["v[0]", "r[0]"])
        self.w.read.side_effect = ReadFailure("dependency_limit")
        with self.assertRaises(ReadHint) as ctx:
            read_window(self.w, self.plan, args)
        self.w.read.assert_called_once()
        self.assertEqual(ctx.exception.retry, dict(args, select=args["select"][:-1]))
        self.assertIn("other", args["select"])
        retry = planned_call(self.w, self.plan, dict(args, select=args["select"] + ["unplanned"]), retry=True)
        self.assertEqual(retry["accept"], args["accept"])
        self.assertEqual(retry["select"], args["select"])
        self.assertIsNone(planned_call(self.w, self.plan, dict(args, accept=["v[4]"]), retry=True))

    def test_never_remove_a_required_lane_or_only_target(self):
        self.plan["signals"] = ["c","data","r"]
        args = dict(self.args, select=["data[7]", "c", "r[1:0]"], accept=["r[0]"])
        self.w.read.side_effect = ReadFailure("dependency_limit")
        with self.assertRaises(ReadFailure):
            read_window(self.w, self.plan, args)
        self.w.read.assert_called_once()

    def test_array_base_budget_keeps_target_and_clock(self):
        self.plan["indexed"] += [dict(base=n,index="idx") for n in "abu"]
        self.w.elements.return_value=([],False)
        self.w.read.side_effect=[ReadFailure("missing",4),ReadFailure("missing",4),
                                 (1,40,"1ps",dict(data=net("1"),c=net("0"),idx=net("01")))]
        _,recovery=read_window(self.w,self.plan,self.args)
        self.assertEqual(self.w.read.call_args.args[1],["data","c","idx"])
        self.assertIn("b",recovery[-1]["omitted"])

    def test_followup_restarts_at_the_last_complete_tick(self):
        self.plan["signals"]=["q","c","v","r"]
        args=dict(self.args,signal="q",accept=["v[0]","r[0]"],
                  select=["q","c","v[1:0]","r[1:0]"])
        q=net("0",(8,"1"),(15,"0"));q["truncated"]=True
        self.w.read.return_value=(1,40,"1ps",{"q":q,"c":net("0",(5,"1"),(10,"0"),(15,"1")),
            "v[1:0]":net("01"),"r[1:0]":net("11")})
        reply=wave_tools.invoke(self.w,"wave_read",args,lambda _:self.plan)
        self.assertEqual(reply["status"],"partial")
        self.assertEqual(reply["acceptance"]["first_accepted_tick"],"5")
        self.assertEqual(reply["next_call"]["arguments"],dict(args,start="14"))
