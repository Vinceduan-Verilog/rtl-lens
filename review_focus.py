"""Coordinate sample and index checks, keeping uncertainty separate from conflicts."""

import re
from decimal import Decimal

import cdc_identity
import chain_coverage
import early_state
import index_claims
import observation_gaps
import reverse_transaction
import table_review as table
from answer_numbers import _POWERS, _convert
from reset_barrier import affects
from sample_check import _number
from sampled_cdc import _DECIMAL


def _time_cell(header, cells):
    """Require a single explicit time and a pair of log references in one row."""
    refs, times = [], []
    for label, (_, cell) in zip(header, cells):
        key = label.replace(" ", "")
        if table._LINE.fullmatch(key) or key.lower() in table._CITATION:
            if key.lower() in table._CITATION and not re.match(r"[Ll#第]", cell):
                return
            refs.append(table._references(cell))
        elif (match := table._TIME.fullmatch(re.sub(r"/(?:时钟)?域$", "", key))):
            unit = next((u for u in match.groups() if u), "")
            stamp = table._STAMP.fullmatch(re.sub(r"\s+(?:pre/post|沿前/沿后)$", "", cell, flags=re.I))
            if not stamp or not (unit or stamp[2]) or (unit and stamp[2] and unit != stamp[2]):
                return
            times.append((stamp[1], unit or stamp[2]))
        else:
            phase = table._PHASE_WORD.search(cell)
            if (chain_coverage._SOURCE_COLUMN.fullmatch(key) or chain_coverage._INLINE.search(cell)
                    or table._IGNORE.search(cell) or table._NEGATED.search(cell)
                    or (phase and table._PHASE[phase[0].lower()] == "post")):
                return
    if len(refs) == 1 and len(refs[0]) == 2 and len(times) == 1:
        return (*refs[0], *times[0])


def _pre_times(draft, window):
    """Retain a matched time, never transfer a row's other claims between citations."""
    hidden = set(table._forecast_lines(draft.splitlines()))
    for n, header, cells in table._tables(draft):
        if n in hidden or not cells or len(cells) != len(header):
            continue
        claim = _time_cell(header, cells)
        if not claim:
            continue
        first, second, stamp, unit = claim
        if second != first + 1 or first not in window or second not in window:
            continue
        pre, group = window[first]
        post, other = window[second]
        if (group is not other or pre.phase != "pre" or post.phase != "post"
                or pre.scope != post.scope or pre.clock != post.clock
                or pre.fields.get("edge") != post.fields.get("edge")
                or pre.unit not in _POWERS or pre.tick >= post.tick):
            continue
        if "cycle" in pre.fields or "cycle" in post.fields:
            cycle = _number(pre.fields.get("cycle"))
            if cycle is None or cycle != _number(post.fields.get("cycle")):
                continue
        if any(p.phase == "@barrier" and p.tick in (pre.tick, post.tick)
               and affects(p.scope, pre.scope) for p in group):
            continue
        places = _POWERS[unit] - _POWERS[pre.unit]
        if _convert(stamp, places) == _convert(pre.row["time"], 0):
            yield first, pre.row["time"], second, post.row["time"], pre.unit


def sample_checks(result, draft, samples):
    if not samples:
        return
    # Use one per-request window. A global cache could mix captures or epochs.
    window = reverse_transaction._window(samples) if len(samples) <= 512 else None
    if (window and "checks" in result and not result.get("window", {}).get("limited")
            and not result.get("unclosed_fence") and not result.get("skipped_lines")):
        # Local Stop only. Do not crowd the MCP response or turn a match into a verdict.
        times = list(dict.fromkeys(_pre_times(draft, window)))
        if times:
            result["time_anchors"] = [
                dict(pre=n, time=t, post=m, post_time=u, unit=unit)
                for n, t, m, u, unit in times[:1] + times[1:][-1:]
            ]
    for name, engine in (("cdc_identity", cdc_identity), ("early_state", early_state)):
        report = engine.review(samples, draft, window_index=window)
        if report:
            result[name] = report
    observation_gaps.attach_earlier(result, samples)


def time_hint(result):
    """Quote only bounded physical coordinates. Neither citation establishes causality."""
    pairs = []
    for item in result.get("time_anchors", [])[:2]:
        first, second = item.get("pre"), item.get("post")
        before, after, unit = item.get("time"), item.get("post_time"), item.get("unit")
        if (not reverse_transaction._line(first) or not reverse_transaction._line(second)
                or second != first + 1 or not isinstance(unit, str) or unit not in _POWERS
                or not all(isinstance(t, str) and _DECIMAL.fullmatch(t) for t in (before, after))
                or Decimal(before) >= Decimal(after)):
            continue
        pair = f"L{first} pre={before}{unit}，L{second} post={after}{unit}"
        if len("；".join(pairs + [pair])) <= 88:
            pairs.append(pair)
    if not pairs:
        return ""
    return "日志 " + "；".join(pairs) + "。保留原稿与 pre 相符的时刻，勿套给 post 或改成后续握手时刻。"


def indexed(result, reader, draft, samples, module=""):
    if not draft or reader is None:
        return
    report = index_claims.review(reader, draft, samples, module)
    record(result, report)


def record(result, report):
    if not report:
        return
    result["index_claims"] = report
    if "checks" not in result:  # MCP collects section verdicts in final_review.
        return
    count = report.get("conflicts", 0)
    result["checks"]["index_claims"] = dict(
        checked=report.get("checked", 0), unchecked=report.get("unchecked", 0), conflicts=count)
    if count:
        result["status"] = "contradicted"
        result["conflicts"] += count
        result["issues"].extend(dict(issue, check="index_claims")
                                for issue in report.get("issues", [])[:16-len(result["issues"])])
        result["omitted_issues"] = result["conflicts"] - len(result["issues"])


def guidance(result, *, soft=True):
    """Only local, bounded templates. Never quote a free-form claim."""
    parts = []
    index = result.get("index_claims", {})
    if index and (soft or index.get("conflicts")):
        parts.append(index_claims.hint(index))
    if not soft or result.get("window", {}).get("limited") or result.get("unclosed_fence"):
        return [s for s in parts if s]
    identity = result.get("cdc_identity", {})
    if identity.get("status") == "candidate":
        parts.append(cdc_identity.hint(identity))
    start = result.get("early_state", {})
    if start:
        parts.append(early_state.hint(start))
    return [s for s in parts if s]


def earlier_gap(result):
    """A single earlier equal value is too weak to justify a new turn."""
    report = result.get("early_state", {})
    missing = report.get("missing_lines", [])
    return any(item.get("line") in missing and item.get("later_line") and (
        item.get("kind") == "blocked_change" or item.get("start_line") and item.get("post_line")
    ) for item in report.get("items", []))
