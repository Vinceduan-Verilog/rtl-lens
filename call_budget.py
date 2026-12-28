"""Small per-stdio budget for MCP tool calls. No arguments or results are cached."""

import hashlib
import json
from collections import deque


class CallBudget:
    """Charge before dispatch. Only mark a reminder sent after it fits in a reply."""

    def __init__(self, limit=20, hard=False):
        if type(limit) is not int or not 0 <= limit <= 10000 or (hard and not limit):
            raise ValueError("Expected a call budget of 0..10000, positive for a hard limit")
        self.limit = limit
        self.hard = hard
        self.inline = False
        self.used = self.errors = self.repeats = 0
        self._stage = 0
        self._recent = deque(maxlen=32)
        self._warned = set()

    def configure_client(self, info):
        """Select presentation only. Reinitialization never resets the quota."""
        name = info.get("name") if isinstance(info, dict) else None
        self.inline = name == "claude-code"

    def take(self):
        """Include errors and repeats. A denied request must not reach the reader."""
        self.used += 1
        return not self.hard or self.used <= self.limit

    def _milestone(self):
        if self.used >= self.limit:
            return 3
        if self.used >= self.limit * 9 // 10:
            return 2
        if self.used >= self.limit * 7 // 10:
            return 1
        return 0

    def _repeat(self, name, args, result):
        if not isinstance(name, str):
            return False
        freshness = result.get("freshness")
        stale = isinstance(freshness, dict) and freshness.get("status") == "stale"
        if name.startswith("index_"):
            if name != "index_status" or stale or result.get("state") != "ready":
                self._recent.clear()
            return False
        if result.get("state") or stale:
            self._recent.clear()
            return False
        scan = result.get("scan")
        pending = isinstance(scan, dict) and scan.get("resumable")
        if pending or result.get("status") in ("indexing", "seeking"):
            return False
        try:
            data = json.dumps(
                [name, args], sort_keys=True, separators=(",", ":"), ensure_ascii=False
            )
            key = hashlib.sha256(data.encode("utf8")).digest()
        except (TypeError, ValueError, RecursionError):
            # Accounting must never change validation of malformed requests.
            return False
        repeated = key in self._recent
        self._recent.append(key)
        if repeated:
            self.repeats += 1
        return repeated and key not in self._warned and len(self._warned) < 2

    def notice(self, name, args, result):
        if not self.limit or self._stage == 3:
            return None
        repeated = self._repeat(name, args, result)
        stage = self._milestone()
        if stage > self._stage:
            advice = self._advice(stage, name, args, result)
        elif repeated and result.get("isError"):
            advice = "Repeated failed request. Fix the arguments or state what remains unknown."
        elif repeated:
            advice = "Repeated request. Reuse the prior evidence if current or narrow the question."
        else:
            return None
        return {
            "used": self.used,
            "limit": self.limit,
            "remaining": max(0, self.limit - self.used),
            "mode": "hard" if self.hard else "soft",
            "errors": self.errors,
            "repeats": self.repeats,
            "advice": advice,
        }

    def _advice(self, stage, name, args, result):
        """Use spare space at the same milestones. Never relay source or draft text."""
        if stage == 3:
            limit = "Hard limit reached. " if self.hard else "Suggested budget used. "
            return limit + "Use existing evidence only, including on revision. Mark unresolved claims."
        review = name == "transaction_chain" and isinstance(args, dict) and "answer_review" in args
        if result.get("isError"):
            if stage == 2:
                return "Finish from verified results. This call failed. Leave unverified claims open."
            if review:
                return "Check available parameters. Only for an explicit review, try a shorter draft."
            return "This call failed. Correct only the failed arguments if decisive. Avoid broad retries."
        submission = result.get("submission")
        if review and isinstance(submission, dict):
            if submission.get("conflicts"):
                return "Fix cited conflicts from existing evidence. Keep verified claims. Avoid another full review."
            return "Apply the review actions now. Keep unverified points open. Avoid repeating the full draft."
        if stage == 2:
            return "Finish now. Reuse evidence for revisions. Separate observed facts from open questions."
        return "Draft now. Reserve one lookup for a decisive gap and one check. Reuse verified evidence."

    def sent(self):
        stage = self._milestone()
        if stage == self._stage:
            # Only a repeat can prompt another notice within a stage.
            self._warned.add(self._recent[-1])
        self._stage = stage
        if self._stage == 3:
            self._recent.clear()
            self._warned.clear()
