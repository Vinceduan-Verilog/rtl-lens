"""Stop should protect a checked pre timestamp without binding the other cells."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import answer_audit
import evidence
import final_review
import review_focus


_ROWS = (
    "ps=260 BUS scope=u clock=k sample=pre fire=1",
    "ps=261 STATE scope=u clock=k sample=post count=3",
    "ps=280 NEXT scope=u clock=k sample=pre valid=1 ready=1",
)
_DRAFT = """| 日志行 | 时刻(ps)/域 | 事件 |
| --- | --- | --- |
| L1/L2 | 260 | fire=1 |
| L3 | 280 | ready=1 |"""


def _audit(text, rows=_ROWS):
    with TemporaryDirectory() as folder:
        log = Path(folder) / "sample.log"
        log.write_text("\n".join(rows) + "\n", encoding="utf8")
        return answer_audit.audit(text, evidence.Source(log))


class PreserveSampleTimes(unittest.TestCase):
    def test_stop_preserves_individual_timestamps_only_on_existing_retry(self):
        clean = _audit(_DRAFT)
        self.assertNotIn("decision", answer_audit._hook(clean, True, True))
        report = _audit(_DRAFT + "\n\n1 ns = 2 ps")
        reply = answer_audit._hook(report, True, True, remaining=0)
        self.assertEqual(reply["decision"], "block")
        reason = reply["reason"]
        self.assertIn("L1 pre=260ps，L2 post=261ps", reason)
        self.assertIn("后续握手", reason)
        self.assertIn("不再调用工具", reason)
        for unwanted in ("post=260", "280ps", "fire", "ready", "count", "scope"):
            self.assertNotIn(unwanted, reason)
        self.assertNotIn("pre=", str(answer_audit._hook(report, False, True)))
        report["window"]["limited"] = True
        self.assertNotIn("pre=", final_review.feedback(report))

    def test_units_and_coordinates_are_exact(self):
        draft = _DRAFT.replace("时刻(ps)/域", "时刻").replace("260", "**0.260 ns**")
        for text in (draft, _DRAFT.replace("260", "260 pre/post"),
                     _DRAFT.replace("fire=1", "沿前/沿后")):
            self.assertIn("L1 pre=260ps，L2 post=261ps", review_focus.time_hint(_audit(text)))
        for stamp in ("0.261 ns", "0.280 ns", "0.260000000000000001 ns", "260", "0.260/0.261 ns"):
            self.assertNotIn("time_anchors", _audit(draft.replace("0.260 ns", stamp)), stamp)

    def test_ambiguous_or_unverified_pairs_stay_unbound(self):
        for draft in (
            _DRAFT.replace("L1/L2", "L1/L2/L3"),
            _DRAFT.replace("L1/L2", "L2/L1"),
            _DRAFT.replace("L1/L2", "L1/L3"),
            _DRAFT.replace("L1/L2", "L1/L1"),
            _DRAFT.replace("时刻(ps)/域", "时刻(ns)"),
            _DRAFT.replace("260", "260 ns"),
            _DRAFT.replace("260", "260 post"),
            _DRAFT.replace("事件", "时间(ps)"),
            _DRAFT.replace("事件", "源码"),
            _DRAFT.replace("fire=1", "修复后 fire=1"),
            _DRAFT.replace("fire=1", "post"),
            _DRAFT.replace("fire=1", "见 L3"),
            "~~~\n" + _DRAFT + "\n~~~",
        ):
            self.assertNotIn("time_anchors", _audit(draft), draft)
        for post in (_ROWS[1].replace("scope=u", "scope=v"), _ROWS[1].replace("clock=k", "clock=q"),
                     _ROWS[1].replace("post", "pre"), _ROWS[1].replace("post", "unknown"),
                     _ROWS[1] + " phase=pre", _ROWS[1] + " edge=negedge", _ROWS[1] + " reset=1",
                     _ROWS[1].replace("261", "260")):
            self.assertNotIn("time_anchors", _audit(_DRAFT, (_ROWS[0], post)), post)

    def test_repeated_rows_cannot_expand_or_inject_into_hints(self):
        logs, lines = [], _DRAFT.splitlines()[:2]
        for i in range(10):
            logs.extend((_ROWS[0].replace("260", str(10 * i)),
                         _ROWS[1].replace("261", str(10 * i + 1))))
            lines.append(f"| L{2*i+1}/L{2*i+2} | {10*i} | fire=1 |")
        report = _audit("\n".join(lines), logs)
        hint = review_focus.time_hint(report)
        self.assertLessEqual(len(hint), 130)
        self.assertIn("L1 pre=0ps", hint)
        self.assertIn("L20 post=91ps", hint)
        self.assertEqual(hint.count("pre="), 2)
        for key in ("time", "post_time", "unit", "pre", "post"):
            bad = dict(report["time_anchors"][0], **{key: "untrusted"})
            self.assertEqual(review_focus.time_hint({"time_anchors": [bad]}), "")

    def test_ignore_predictive_headings_cycle_conflicts_and_simultaneous_reset(self):
        self.assertNotIn("time_anchors", _audit("## 修复后预测\n\n" + _DRAFT))
        first = _ROWS[0] + " cycle=11"
        for suffix in ("", " cycle=12", " cycle=x"):
            rows = (first, _ROWS[1] + suffix, _ROWS[2])
            self.assertNotIn("time_anchors", _audit(_DRAFT, rows))
        rows = (first, _ROWS[1] + " cycle=11", _ROWS[2])
        self.assertIn("time_anchors", _audit(_DRAFT, rows))
        reset = "ps=261 RESET scope=u clock=k sample=post reset=1"
        self.assertNotIn("time_anchors", _audit(_DRAFT, (*_ROWS[:2], reset)))
        other = reset.replace("scope=u", "scope=other")
        self.assertIn("time_anchors", _audit(_DRAFT, (*_ROWS[:2], other)))
