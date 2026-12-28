"""Find independent evidence for omitted portions of a sampled route.

A route is an inspection list. Adjacency is never an ownership relation.
"""
import re
from collections import Counter

import channel_review
import reverse_transaction as rev
from consumption_review import _CONFLICT, _SUPPORTED, _gates, _phases, _REPORT, _assertion

_ACTION = re.compile(r"(?:^|_)(?:load|init|start|enable|commit|capture|publish|append|"
                     r"fence|accept|launch|grant|issue|enqueue|retire|push)(?:_|$)", re.I)
_ACCESS = {"APB", "CSR", "ACCESS", "READBACK", "REG_READ"}


def _accepted(p):
    if p.phase != "pre" or _assertion(p.label, p.fields) or _REPORT.search(p.label):
        return []
    if any(_REPORT.search(str(p.fields.get(k, ""))) for k in ("kind", "type", "severity", "level")):
        return []
    return sorted(k for k, bits in channel_review.groups(p.fields).items()
                  if _gates(bits)[0] == _SUPPORTED)


def _readback(p):
    return (p.label.upper() in _ACCESS and set(_phases(p.fields)) == {"pre"}
            and p.scope and p.clock and p.get("write") == 0 and p.get("addr") is not None
            and not _assertion(p.label, p.fields) and rev._transfer(p.fields)[0] == _SUPPORTED
            and not any(_REPORT.search(str(p.fields.get(k, "")))
                        for k in ("kind", "type", "severity", "level")))


def _epochs(groups, anchor):
    # Include only one contiguous reset-free slice. A scoped reset may affect an
    # intermediate hop even if it does not affect either endpoint.
    base, group = groups[anchor]
    barriers = [p.tick for p in group if p.phase == "@barrier"]
    if base.tick in barriers:
        return []
    left = max((t for t in barriers if t < base.tick), default=None)
    right = min((t for t in barriers if t > base.tick), default=None)
    return [p for p in group if (left is None or left < p.tick) and (right is None or p.tick < right)]


def _crossing(probes, anchor, path, seen):
    """Validate both ends, even if the anchor is an upstream change or later state."""
    lookup = {p.line: p for p in probes}
    # Drafts may cite only the destination. Let reverse validate the unique
    # endpoint even if an earlier write is far outside the cited lines.
    if not path:
        reads = [p for p in probes if p.line in seen and p.port == "r"]
        accepts = [p for p in reads if p.gate == _SUPPORTED]
        if (reads and len(accepts) <= 1 and len({p.scope for p in reads}) == 1
                and (accepts or all(p.gate == _CONFLICT for p in reads))):
            end = (accepts or reads)[0].line
            path = rev.trace([p.row for p in probes], [end], anchor=end)
            if path.get("write"):
                return path, []
    end = path.get("consume", {}).get("line")
    if not end:
        candidates = path.get("consume_candidates", [])
        if len(candidates) == 1 and not path.get("consume_candidates_omitted"):
            end = candidates[0]["line"]
    if end:
        if end not in lookup:
            return {}, []
        pair = rev.trace([p.row for p in probes], [end], anchor=end)
        if pair.get("write"):
            return pair, []
        # Never silently substitute a different transaction for the selected edge.
        return {}, []
    # A downstream FIFO must have an accepted write near the anchor or
    # explicit citations. Inspect only a small number of plausible endpoints.
    writes = [p for p in probes if p.port == "w" and p.gate == _SUPPORTED
              and (p.line in seen or 0 <= p.line - anchor <= 12
                   or any(n in seen for n in range(p.line - 4, p.line)))]
    if not writes:
        return {}, []
    candidates = [p for p in probes if p.port == "r" and p.gate == _SUPPORTED
                  and any(w.scope == p.scope and w.tick < p.tick for w in writes[:6])]
    if len(writes) > 6 or len(candidates) > 8:
        return {}, [w.line for w in writes[:4]]
    results = []
    for p in candidates:
        # Reuse parsed rows and enforce the same unique endpoint as reverse.trace.
        scoped = [q for q in probes if q.scope == p.scope and q.port]
        if sum(q.tick == p.tick and q.port in ("r", "?") for q in scoped) != 1:
            continue
        candidate = {"consume": p.point(), "gaps": []}
        rev._source([q for q in scoped if q.tick < p.tick], p, seen, candidate)
        if candidate.get("write", {}).get("line") in {w.line for w in writes}:
            results.append(candidate)
    if len(results) == 1:
        return results[0], []
    return {}, [w.line for w in writes[:4]]


def _delta(probes, read, post):
    """Show shared fields on an adjacent state observation, without inferring cause."""
    import chain_coverage

    options = [p for p in probes if p.tick == read.tick and p.scope == post.scope
               and p.phase == "pre" and chain_coverage._related(p, post)]
    if len(options) != 1:
        return {}
    before = options[0]
    exclude = {"ps", "ns", "fs", "ms", "us", "s", "time", "cycle", "timestamp"}
    fields = {}
    for name in sorted(before.fields.keys() & post.fields.keys() - exclude):
        a, b = before.get(name), post.get(name)
        if a is None or b is None or len(name) > 64:
            continue
        fields[name] = [hex(a), hex(b)]
        if len(fields) == 6:
            break
    return dict(pre=before.line, post=post.line, fields=fields) if fields else {}


def review(rows, args, out, samples, *, references=None, contexts=None):
    import chain_coverage

    draft = args.get("draft", "")
    mentions = chain_coverage._mentions(draft) if references is None else references
    seen = set(mentions)
    valid = {r["line"] for r in samples}
    focus = set(args.get("consume_lines", [])) | {c["line"] for c in args.get("channels", [])}
    anchor = args.get("anchor") or args.get("assertion", {}).get("line")
    if not (anchor or focus or seen):
        return {}
    groups = rev._window(rows)
    if not anchor:
        anchor = min((focus or seen) & groups.keys() & valid, default=None)
    if anchor not in groups or anchor not in valid:
        return {}
    probes = _epochs(groups, anchor)
    if not probes:
        return {}
    by_line = {p.line: p for p in probes if p.line in valid}
    if any(p.line not in valid for p in probes):
        return {}
    pair, ambiguous = _crossing(probes, anchor, out.get("reverse", {}), seen | focus)
    result = dict(status="inspect", anchor=anchor, partial=True, stages=[],
                  scope="Independent leads only. Confirm RTL ownership and reset history. "
                        "Separate pre, post, register reads and first enabled comparison.")
    if ambiguous:
        result["write_candidates"] = ambiguous

    def stage(name, lines, **details):
        selected = sorted(set(lines) & by_line.keys() & valid)
        if not selected:
            return
        details.update(stage=name, lines=selected, missing=[n for n in selected if n not in seen])
        result["stages"].append(details)

    stage("anchor", [anchor])
    if pair:
        w, r = pair["write"]["line"], pair["consume"]["line"]
        stage("enqueue", [w])
        evidence = chain_coverage._visibility(probes, pair, mentions, contexts=contexts)
        if evidence:
            import cdc_edges

            result["visibility"] = evidence
            edges = cdc_edges.timeline(probes, w, r)
            if edges:
                result["cdc_edges"] = edges
            waits = [s.get("cited", s["line"]) for s in evidence["waits"]]
            stage("visible_blocked", waits, omitted=evidence.get("omitted_waits", 0),
                  verify="Show sampled data bits and the blocking gate separately from acceptance.")
            unexplained = [g["line"] for g in evidence["gaps"]
                           if g["code"] in ("unexplained_wait", "conflicting_wait")]
            if unexplained:
                result["unexplained_waits"] = unexplained
        elif pair.get("not_consumed"):
            stage("blocked", [p["line"] for p in pair["not_consumed"]],
                  verify="Check control consistency, identity and history before attributing data.")
        stage("accept", [r])
        read = by_line[r]
        same = [p for p in probes if p.phase == "post" and p.tick == read.tick and rev._near(read, p)]
        post = None
        if len(same) == 1 and same[0].scope in (read.scope, read.scope.rpartition(".")[0]) and (
                chain_coverage._related(read, same[0])):
            post = same[0]
            stage("post", [post.line])
        elif not same:
            later = [p for p in probes if p.tick > by_line[r].tick]
            if later:
                tick = later[0].tick
                after = [p for p in later if p.tick == tick]
                if (len(after) == 1 and after[0].phase == "post" and rev._near(by_line[r], after[0])
                        and after[0].scope in (by_line[r].scope, by_line[r].scope.rpartition(".")[0])
                        and chain_coverage._related(by_line[r], after[0])):
                    stage("later_state_candidate", [after[0].line])
                    post = after[0]
        if post:
            diff = _delta(probes, read, post)
            if diff:
                result["state_comparison"] = diff
                stage("sample_before_update", [diff["pre"]])
    # Keep controls preceding an accepted handoff, including a preload on the
    # previous edge. Do not report active level alone as a transfer.
    launches, transfers = set(), {}
    targets = focus | seen | {anchor}
    import precompute

    pipeline = precompute.review(probes, anchor, targets, seen)
    if pipeline:
        result["precompute"] = pipeline
        stage("precompute", pipeline["lines"])
    for p in probes:
        if p.line not in targets or p.line not in valid:
            continue
        accepted = _accepted(p)
        if not accepted or p.port in ("w", "r") and p.label.upper() in rev._WRITES | rev._READS | {"FIFO"}:
            continue
        transfers[p.line] = accepted[:4]
        for k in (p.line - 1, p.line - 2, p.line - 3):
            q = by_line.get(k)
            if not q or q.line not in valid:
                break
            if q.phase != "pre" or not rev._same_clock(p, q):
                continue
            if q.scope == p.scope and any(_ACTION.search(f) and q.get(f) == 1 for f in q.fields):
                launches.add(k)
            gates = _accepted(q)
            if gates and q.scope != p.scope and len(gates) >= 2:
                transfers[k] = gates[:4]
    if launches:
        stage("prior_control", sorted(launches, key=lambda n: (n in seen, -n))[:6])
    if transfers:
        keys = sorted(transfers, key=lambda n: (n in seen, -n))[:6]
        stage("transfers", keys, channels={str(n): transfers[n] for n in sorted(keys)})
    boundary = max(by_line[anchor].tick, by_line[r].tick) if pair else by_line[anchor].tick
    reads = [p for p in probes if p.tick >= boundary and _readback(p)]
    counts = Counter((p.tick, p.scope) for p in reads)
    reads = [p.line for p in reads if counts[p.tick, p.scope] == 1]
    if reads:
        stage("readback_candidates", reads[-6:], omitted=max(0, len(reads) - 6))
    reports = [p.line for p in probes if p.tick >= by_line[anchor].tick and _REPORT.search(p.label)]
    stage("report_candidates", reports[:3])
    if len(result["stages"]) == 1 and not ambiguous:
        return {}
    result["stages"].sort(key=lambda x: x["lines"][0])
    result["missing"] = sorted({n for s in result["stages"] for n in s["missing"]})
    result["next"] = ("Check missing lines. Citing a range cannot explain a handoff. "
                      "Trace payload through update and readback to the first enabled checker in source.")
    return result
