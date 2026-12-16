"""Independent expression and symptom-only tests, with no design fixture."""

import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import catalog
from debug_intent import parse
from navigate import Reader
from protocol import invoke


class OperationRanking(unittest.TestCase):
    def test_shift_operand_is_not_the_amount(self):
        for text in (
            "未对齐时几个字节变零",
            "头部丢失了两个字节",
            "末尾字节为 0",
            "剩余数据丢失",
            "Output bytes expected 0x91, got 0x0000",
            "Unaligned bytes disappear",
            "Misaligned copy fails",
            "Reassembled fragments appear shifted",
        ):
            intent = parse(text)

            def rank(expr, intent=intent):
                return intent.rank("u", "z", "driver", expr, "", "")

            with self.subTest(text=text):
                score, why = rank("(word[start +: SIZE]) >> delta")
                self.assertIn("part-select before right shift", why)
                self.assertIn("part-select before left shift", rank("word[HI:LO] << n")[1])
                for expr in (
                    "word >> delta[3:0]",
                    "word >> (delta[3:0] << 3)",
                    "word << ((delta[5:0]) >> 1)",
                    "word[sel] >> n",
                    "word[pkg::SEL] >> n",
                    "word >> delta[hi ? 3 : 1]",
                    "word[HI:LO] + (word >> n)",
                    'show("word[HI:LO] >> delta")',
                ):
                    points, reason = rank(expr)
                    self.assertLess(points, score, expr)
                    self.assertNotIn("part-select before", reason)

    def test_neutral_reports_and_nonzero_values(self):
        for text in (
            "Byte read from address 0x0",
            "Output bytes expected as zero but observed 0x11",
            "No missing bytes",
            "read 0 bytes",
            "没有丢失字节",
            "读回0个字节",
            "Expected byte 0x00, actual 0x0010",
            "字节期望为零，实际为0x0c",
            "Register read returned zero",
            "Third queue is empty",
            "The stride is configured",
        ):
            self.assertFalse(parse(text).roles.keys() & {"packing", "address", "dependency"}, text)

    def test_residual_counter_is_not_automatically_a_payload(self):
        for text in ("Remaining bytes counter stuck", "剩余字节计数器卡死"):
            intent = parse(text)
            self.assertIn("count", intent.roles)
            self.assertNotIn("packing", intent.roles)
            counter = intent.rank(
                "u", "remaining_bytes", "driver", "remaining_bytes - 1", "dispatch", "posedge clk"
            )
            data = intent.rank("u", "tail_data", "driver", "data[31:0] >> n", "", "")
            self.assertGreater(counter[0], data[0])
        self.assertIn("packing", parse("剩余字节计数正确，但数据丢失").roles)

    def test_guarded_mask_clear_requires_feedback(self):
        intent = parse("Queued requests stall after submission")
        feedback = intent.rank(
            "u", "blocked", "driver", "blocked[i] & ~done", "issue", "posedge clock"
        )
        self.assertGreater(feedback[0], 0)
        for rhs in ("blocked && ~done", "unrelated & ~done | blocked", "blocked | ~done"):
            self.assertEqual(
                intent.rank("u", "blocked", "driver", rhs, "issue", "posedge clock"), (0, "")
            )


class FirstResponse(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        # Put the actual packing logic between unrelated indexed name ranges.
        noise = "\n".join(
            f"wire {prefix}{i} = strobe;" for prefix in ("a", "z") for i in range(100)
        )
        source = (
            """
module gearbox(input [119:0] series, input [23:0] extension,
               input [6:0] advance, available, input strobe);
wire [119:0] payload_old = series >> advance[5:0];
wire [119:0] carry_word = (series[47:8]) >> advance;
wire [119:0] joined = {extension, carry_word[95:0]};
wire [6:0] remaining_bytes = available - advance;
"""
            + noise
            + """
endmodule
module progress(input clk, dispatch, input [63:0] data, input [4:0] n);
wire [31:0] tail_data = data[31:0] >> n;
logic [9:0] remaining_bytes;
always @(posedge clk) if (dispatch) remaining_bytes <= remaining_bytes - 1;
endmodule
module raster(input scan, final_pixel, input [30:0] cursor, pitch);
logic [30:0] base;
always @(posedge scan)
    if (final_pixel) base <= cursor + pitch;
    else base <= base + 1;
endmodule
module picker(input tick, retire, refill, input [9:0] incoming, freed);
logic [9:0] blocked;
always @(posedge tick)
    if (refill) blocked <= incoming;
    else if (retire) blocked <= blocked & ~freed;
endmodule
"""
        )
        (root / "mix.sv").write_text(source, encoding="utf-8")
        args = SimpleNamespace(
            root=root,
            db=root / "lens.db",
            mode="full",
            no_uvm_auto=True,
            max_mib=None,
            checkpoint=0,
            source=[],
            detail=[],
            structure=[],
            exclude=[],
            filelist=[],
            incdir=[],
            scripts=[],
            rebuild=False,
            verify=False,
        )
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            catalog.index(args)
        self.reader = Reader(args.db)
        self.addCleanup(self.reader.db.close)

    def ask(self, symptom):
        return invoke(self.reader, "debug_start", {"symptom": symptom})

    def test_data_mismatch(self):
        for symptom in (
            "接收数据局部为零",
            "Some bytes are missing",
            "Remaining bytes are corrupt",
        ):
            with self.subTest(symptom=symptom):
                result = self.ask(symptom)
                self.assertGreater(result["coverage"]["driver_scopes_sliced"], 0)
                rows = result["signals"]
                self.assertEqual(rows[0]["signal"], "carry_word", rows)
                self.assertIn("part-select before right shift", rows[0]["reason"])
                self.assertIn("joined", [row["signal"] for row in rows])
                self.assertIn("remaining_bytes", [row["signal"] for row in rows])

    def test_count_regression(self):
        for text in ("Remaining bytes counter stuck", "剩余字节计数器卡死"):
            result = invoke(self.reader, "debug_start", {"module": "progress", "symptom": text})
            self.assertEqual(result["signals"][0]["signal"], "remaining_bytes")

    def test_progress_updates(self):
        for symptom, signal, fragment in (
            ("Wrong address after a page boundary", "base", "cursor + pitch"),
            ("多条任务入队后卡住", "blocked", "blocked & ~ freed"),
        ):
            row = self.ask(symptom)["signals"][0]
            self.assertEqual(row["signal"], signal, row)
            self.assertIn(fragment, row["detail"])
