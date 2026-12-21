#!/usr/bin/env python3
"""Whether a pull request may be merged (AGENTS.md §2, step 6). Used by ``scripts/land.sh``.

Reads the JSON of ``gh pr view --json comments,commits,statusCheckRollup`` on standard input and,
as its argument, how many lines changed after the latest verdict. Prints the reason and exits 1
when the PR may not land.
"""

from __future__ import annotations

import json
import sys
from typing import Any

VERDICT = "REVIEW VERDICT:"
APPROVE = "REVIEW VERDICT: APPROVE"
SMALL_FIX_LINES = 80
"""Most lines that may change after an approval without another review (minor fixes only)."""
GREEN = {"SUCCESS", "NEUTRAL", "SKIPPED"}


def latest_verdict(comments: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The newest comment that opens with a review verdict, or ``None``."""
    verdicts = [c for c in comments if str(c.get("body", "")).startswith(VERDICT)]
    return max(verdicts, key=lambda c: str(c.get("createdAt", ""))) if verdicts else None


def commit_at_verdict(pr: dict[str, Any]) -> str | None:
    """The newest commit made no later than the latest verdict (what the reviewer saw), if any."""
    verdict = latest_verdict(pr.get("comments") or [])
    if verdict is None:
        return None
    seen = [
        c
        for c in pr.get("commits") or []
        if str(c.get("committedDate", "")) <= str(verdict.get("createdAt", ""))
    ]
    return str(seen[-1]["oid"]) if seen else None


def decide(pr: dict[str, Any], lines_after_verdict: int) -> tuple[bool, str]:
    """Whether ``pr`` may be merged, with the reason.

    It may when the latest verdict is ``APPROVE``, at most :data:`SMALL_FIX_LINES` lines changed
    after it, and every CI check on the head commit has finished green (and there is one).
    """
    verdict = latest_verdict(pr.get("comments") or [])
    if verdict is None:
        return False, "no review verdict yet: run scripts/review.sh"
    first = str(verdict["body"]).splitlines()[0].strip()
    if first != APPROVE:
        return False, f"the latest verdict is '{first}': fix the findings and review again"
    if lines_after_verdict > SMALL_FIX_LINES:
        return False, (
            f"{lines_after_verdict} lines changed after the approval (more than "
            f"{SMALL_FIX_LINES}): review again"
        )
    checks = pr.get("statusCheckRollup") or []
    if not checks:
        return False, "CI has not reported on the head commit"
    for check in checks:
        name = check.get("name") or check.get("context") or "check"
        state = str(check.get("conclusion") or check.get("state") or "")
        if str(check.get("status", "COMPLETED")) != "COMPLETED" or not state:
            return False, f"CI check '{name}' has not finished"
        if state not in GREEN:
            return False, f"CI check '{name}' is {state}"
    return True, "approved and CI is green"


def main(argv: list[str]) -> int:
    """``land.py decide <lines>`` or ``land.py base``, with the PR's JSON on standard input."""
    pr = json.load(sys.stdin)
    if argv == ["base"]:
        print(commit_at_verdict(pr) or "")
        return 0
    if len(argv) == 2 and argv[0] == "decide":
        ok, reason = decide(pr, int(argv[1]))
        print(reason)
        return 0 if ok else 1
    sys.stderr.write("usage: land.py decide <lines-after-verdict> | land.py base\n")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
