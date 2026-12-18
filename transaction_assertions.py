"""Bounded, event-driven checks on the ownership ledger, never on example pages."""

from evidence import on_final_edge

_RULES = {
    "pick_free": "pick",
    "accept_free": "accept",
    "replay_after_return": "replay",
    "replay_data": "replay",
    "retire_after_return": "retire",
    "retire_after_replay": "retire",
}


class Checks:
    """Unknown is the residual. Evidence arriving later resolves the original trigger."""

    def __init__(self):
        self.evaluated = dict.fromkeys(_RULES, 0)
        self.failures = dict.fromkeys(_RULES, 0)
        self.first = {}
        self.excluded = 0
        self.handoffs = 0
        self.suspended = False
        self.initial_reset = False

    def check(self, rule, failed, event, owner=None, response=None):
        if self.suspended:
            return
        self.evaluated[rule] += 1
        if not failed:
            return
        self.failures[rule] += 1
        # A later response can confirm a chronologically earlier violation.
        old = self.first.get(rule)
        if old and (old["line"], old["slot"]) <= (event["line"], event["slot"]):
            return
        point = {
            k: event[k] for k in ("time", "line", "slot", "beat", "stream", "busy") if k in event
        }
        if owner:
            point.update(
                id=owner["id"], stream=owner["stream"], accept_line=owner["accept"]["line"]
            )
        if response:
            point.update(return_line=response["line"], return_time=response["time"])
        self.first[rule] = point

    def paired(self, replay, response, early):
        owner = replay["owner"]
        self.check("replay_after_return", early, replay, owner, response)
        if "matches_return" in replay:
            self.check("replay_data", not replay["matches_return"], replay, owner, response)

    def retired(self, tx, rule, response=None, failed=False):
        self.check(rule, failed, dict(tx.record["retire"], slot=tx.slot), tx.record, response)

    def restore(self, data, counts, line, check, integer, boolean, instant):
        """Accept a fixed scalar schema only, including for light checkpoints."""
        evaluated, failures, first, excluded, handoffs, suspended, initial = data
        check(evaluated.keys() == failures.keys() == _RULES.keys())
        check(first.keys() == {k for k in failures if failures[k]})
        for key, trigger in _RULES.items():
            integer(evaluated[key], 0, counts[trigger])
            integer(failures[key], 0, evaluated[key])
        for point in first.values():
            check(
                {"line", "time", "slot", "stream", "id", "accept_line"}
                <= point.keys()
                <= {
                    "line",
                    "time",
                    "slot",
                    "stream",
                    "id",
                    "accept_line",
                    "beat",
                    "return_time",
                    "return_line",
                    "busy",
                }
            )
            for k, v in point.items():
                if k in ("time", "return_time"):
                    check(type(v) is str and instant(v) is not None)
                elif k.endswith("line"):
                    integer(v, 1, line)
                elif k == "busy":
                    integer(v, 0, 1)
                else:
                    integer(v, int(k == "beat"))
        self.evaluated, self.failures, self.first = evaluated, failures, first
        self.excluded = integer(excluded, 0, evaluated["replay_after_return"])
        self.handoffs = integer(handoffs, 0, evaluated["accept_free"] - failures["accept_free"])
        self.suspended, self.initial_reset = boolean(suspended), boolean(initial)

    def snapshot(self):
        return (
            self.evaluated,
            self.failures,
            self.first,
            self.excluded,
            self.handoffs,
            self.suspended,
            self.initial_reset,
        )


def report(scan, check=False):
    """Global over committed ledger events, independent of candidate and page."""
    stream = scan.stream
    ledger = stream.ledger
    audit = ledger.checks
    counts = ledger.counts
    rules = {}
    for rule, channel in _RULES.items():
        triggers = counts[channel]
        row = {
            "triggers": triggers,
            "violations": audit.failures[rule],
            "unknown": triggers - audit.evaluated[rule],
        }
        if rule in scan.provisional_failures:
            row["provisional_violations"] = scan.provisional_failures[rule]
        if rule in audit.first:
            point = audit.first[rule]
            row["first_failure"] = (
                point.copy() if check else {"time": point["time"], "line": point["line"]}
            )
        rules[rule] = row

    gaps = []
    if not scan.complete or scan.failed or stream.errors or ledger.stopped or scan.warnings:
        gaps.append("incomplete_scan")
    if ledger.issues:
        gaps.append("accounting_issues")
    if stream.unknown:
        gaps.append("unknown_fields")
    if not audit.initial_reset:
        gaps.append("initial_state_assumed_empty")
    if counts["live_end"] or counts["bus_end"] or ledger._picks:
        gaps.append("open_at_end")
    if counts["flush"]:
        gaps.append("flush_limits_local_history")
    missing = [k for k in ("pick", "accept", "return", "replay", "retire") if not counts[k]]
    if missing:
        gaps.append("missing_events")
    if any(r["unknown"] for r in rules.values()):
        gaps.append("unresolved_triggers")
    violated = any(n > scan.provisional_failures.get(k, 0) for k, n in audit.failures.items())
    # Keep observations from complete captures without a final newline. A
    # violation based only on the last trigger or its late RETURN is provisional.
    tail = scan.confidence.get("unterminated")
    if tail:
        for rule, point in audit.first.items():
            if on_final_edge(tail, point["line"], point["time"]) or on_final_edge(
                tail, point.get("return_line"), point.get("return_time")
            ):
                rules[rule]["provisional"] = True
        if scan.provisional_failures:
            gaps.append("provisional_violations")
    # "observed" describes evaluated triggers only. Coverage can still be partial.
    status = "violated" if violated else "inconclusive" if gaps else "observed"
    if tail:
        gaps.append("unterminated_last_record")
    result = {
        "status": status,
        "partial": bool(gaps),
        "rules": rules,
        "cover": {
            "pick_released": counts["pick_released"],
            "accept_released": audit.handoffs,
            "replay_same_edge": counts["replay_same_edge"],
            "other_slot_debt_excluded": audit.excluded,
        },
        "gaps": gaps,
        "missing": missing,
    }
    if check:
        result.update(
            count_slot=ledger.slot,
            through=stream.committed,
            ignored_rows=stream.unmapped,
            channels=dict(stream.channels),
            issues=dict(ledger.issues),
            unknown_fields=dict(stream.unknown),
            unconfirmed_replays=counts["replay_unconfirmed"]
            + sum(ledger._selected(p["slot"]) for p in ledger._unconfirmed.values()),
            scope="All committed ledger events in count_slot (null = all), independent of focus. Raw channels include skipped rows. Observed is not proof of complete capture or RTL correctness.",
            semantics=[
                "Pick and accept require no prior live owner after simultaneous retirements. Pending reservations and busy are separate evidence. First failure identifies a surviving owner.",
                "Replay requires its own full-ID FIFO response beat by this edge. Same-stream replay FIFO. Equal time is allowed. Payload compares whole observed values only.",
                "other_slot_debt_excluded counts replays with this beat available despite another request on the SAME slot still awaiting a final return.",
                "Retirement requires final return and final replay by this edge. A later final return confirms early retirement. Partial replay violates retirement. No replay is unknown.",
                "Missing LAST defaults to single beat. Unknown includes unresolved or unreliable matches. Matching issues suspend checks to reset. No check of RAM writes or downstream consumption.",
            ],
        )
    return result
