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
from answer_numbers import _POWERS, _TIME, _convert
from reset_barrier import affects
from sample_check import _number
from sampled_cdc import _DECIMAL


def _time_cell(header, cells, *, single=False):
    """Require a single explicit time with no competing source or phase."""
    refs, times, phases = [], [], set()
    for label, (_, cell) in zip(header, cells):
        key = label.replace(" ", "")
        if table._LINE.fullmatch(key) or key.lower() in table._CITATION:
            if key.lower() in table._CITATION and not re.match(r"[Ll#第]", cell):
                return
            refs.append(table._references(cell))
        elif (match := table._time_header(key)):
            unit = next((u for u in match.groups() if u), "")
            stamp, tag = table._sample_stamp(cell)
            if (not stamp or tag == "post" or not (unit or stamp[2])
                    or (unit and stamp[2] and unit != stamp[2])):
                return
            times.append((stamp[1], unit or stamp[2], tag))
        else:
            phases.update(table._PHASE[p.lower()] for p in table._PHASE_WORD.findall(cell))
            if (chain_coverage._SOURCE_COLUMN.fullmatch(key) or chain_coverage._INLINE.search(cell)
                    or table._IGNORE.search(cell) or table._NEGATED.search(cell)):
                return
    if len(refs) == 1 and refs[0] and len(times) == 1 and phases != {"post"}:
        stamp, unit, tag = times[0]
        if len(refs[0]) == 2:
            return (*refs[0], stamp, unit)
        if single and len(refs[0]) == 1 and tag != "mixed" and "post" not in phases:
            return (refs[0][0], None, stamp, unit)


def _pre_times(draft, window, *, single=False):
    """Retain a matched time, never transfer a row's other claims between citations."""
    def lookup(line):
        return table._record(window[line][0].row) if line in window else None

    hidden = set(table._forecast_lines(draft.splitlines()))
    for n, header, cells in table._cited_tables(draft, lookup):
        if n in hidden or not cells or len(cells) != len(header):
            continue
        claim = _time_cell(header, cells, single=single)
        if not claim:
            continue
        first, second, stamp, unit = claim
        if first not in window:
            continue
        pre, group = window[first]
        if pre.phase != "pre" or pre.unit not in _POWERS or unit not in _POWERS:
            continue
        places = _POWERS[unit] - _POWERS[pre.unit]
        if _convert(stamp, places) != _convert(pre.row["time"], 0):
            continue
        if second is None:
            if not any(p.phase == "@barrier" and p.tick == pre.tick
                       and affects(p.scope, pre.scope) for p in group):
                yield first, pre.row["time"], None, None, pre.unit
            continue
        if second != first + 1 or second not in window:
            continue
        post, other = window[second]
        if (group is not other or post.phase != "post"
                or pre.scope != post.scope or pre.clock != post.clock
                or pre.fields.get("edge") != post.fields.get("edge")
                or pre.tick >= post.tick):
            continue
        if "cycle" in pre.fields or "cycle" in post.fields:
            cycle = _number(pre.fields.get("cycle"))
            if cycle is None or cycle != _number(post.fields.get("cycle")):
                continue
        if any(p.phase == "@barrier" and p.tick in (pre.tick, post.tick)
               and affects(p.scope, pre.scope) for p in group):
            continue
        yield first, pre.row["time"], second, post.row["time"], pre.unit


def lost_times(previous, current, samples):
    """A row may retain its L number and operands but lose its verified pre time."""
    if not samples or len(samples) > 512 or "|" not in previous:
        return []
    window = reverse_transaction._window(samples)
    original = {p[0] for p in _pre_times(previous, window, single=True)}
    if not original:
        return []
    revised = {p[0] for p in _pre_times(current, window, single=True)}
    return sorted(original - revised)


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


def conflict_times(result):
    """Quote only the physical times paired by table_review, never draft text."""
    pairs = []
    for issue in result.get("issues", [])[:16]:
        if issue.get("check") != "table" or issue.get("kind") != "time":
            continue
        refs, actual = issue.get("log_lines"), issue.get("actual")
        if (not isinstance(refs, list) or not isinstance(actual, list)
                or len(refs) != len(actual)):
            continue
        for line, value in zip(refs[:4], actual[:4]):
            if (not reverse_transaction._line(line) or not isinstance(value, str)
                    or not re.fullmatch(_TIME, value)):
                continue
            pair = f"L{line}={value}"
            if pair not in pairs and len(pairs) < 4 and len("，".join(pairs + [pair])) <= 96:
                pairs.append(pair)
    if pairs:
        return "日志实测 " + "，".join(pairs) + "。核对所引事件，勿混用采样阶段。"
    return ""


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
    if identity.get("status") == "candidate" or identity.get("routes"):
        parts.append(cdc_identity.hint(identity))
    start = result.get("early_state", {})
    if start:
        parts.append(early_state.hint(start))
    return [s for s in parts if s]


def earlier_gap(result):
    """A single earlier equal value is too weak to justify a new turn."""
    report = result.get("early_state", {})
    missing = report.get("missing_lines", [])
    for item in report.get("items", []):
        if not item.get("later_line"):
            continue
        stalled = item.get("kind") == "blocked_change"
        if item.get("line") in missing and (stalled or item.get("start_line") and item.get("post_line")):
            return True
        turns = item.get("turns", {})
        # Repetition of the same choice during a wait is not a new anomaly.
        if stalled and any(n in turns.get("missing", ()) for key in ("changed_choice", "decrease")
                           for n in turns.get(key, ())):
            return True
    return False
