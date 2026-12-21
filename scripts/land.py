#!/usr/bin/env python3
"""Whether a pull request may be merged (AGENTS.md §2, step 6). Used by ``scripts/land.sh``.

Reads the JSON of ``gh pr view --json comments,statusCheckRollup`` on standard input and, as its
argument, how many lines changed after the reviewed commit (``unknown`` when that cannot be told).
Prints the reason and exits 1 when the PR may not land.
"""

from __future__ import annotations

import json
import re
import sys
from typing import Any

VERDICT = "REVIEW VERDICT:"
APPROVE = "REVIEW VERDICT: APPROVE"
SMALL_FIX_LINES = 80
"""Most lines that may change after an approval without another review (minor fixes only)."""
GREEN = {"SUCCESS", "NEUTRAL", "SKIPPED"}


def latest_verdict(comments: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The newest comment that opens with a review verdict, or ``None``.

    Any commenter's verdict counts: the reviewer posts through the owner's account, so the author
    cannot tell them apart. With collaborators on the repository this gate would need the
    reviewer's own account."""
    verdicts = [c for c in comments if str(c.get("body", "")).startswith(VERDICT)]
    return max(verdicts, key=lambda c: str(c.get("createdAt", ""))) if verdicts else None


REVIEWED = re.compile(r"^Reviewed commit: ([0-9a-f]{7,40})\s*$", re.MULTILINE)


def reviewed_commit(pr: dict[str, Any]) -> str | None:
    """The commit the latest verdict says it reviewed (``scripts/review.sh`` writes it), if any.

    It comes from the verdict itself, never from commit dates: a rebase or an amend after the
    approval gives every commit a new date, and a commit made before the verdict may be pushed
    after it."""
    verdict = latest_verdict(pr.get("comments") or [])
    found = REVIEWED.findall(str(verdict["body"])) if verdict else []
    return str(found[-1]) if found else None


def decide(pr: dict[str, Any], lines_after_verdict: int | None) -> tuple[bool, str]:
    """Whether ``pr`` may be merged, with the reason.

    It may when the latest verdict is ``APPROVE``, at most :data:`SMALL_FIX_LINES` lines changed
    after the commit it reviewed, and every CI check on the head commit has finished green (and
    there is one). ``lines_after_verdict`` is ``None`` when the reviewed commit is not named in
    the verdict or cannot be compared with the head: the PR is then refused, never waved through.
    """
    verdict = latest_verdict(pr.get("comments") or [])
    if verdict is None:
        return False, "no review verdict yet: run scripts/review.sh"
    first = str(verdict["body"]).splitlines()[0].strip()
    if first != APPROVE:
        return False, f"the latest verdict is '{first}': fix the findings and review again"
    if lines_after_verdict is None or reviewed_commit(pr) is None:
        return False, "cannot tell what changed after the approval: review again"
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
        print(reviewed_commit(pr) or "")
        return 0
    if len(argv) == 2 and argv[0] == "decide":
        ok, reason = decide(pr, int(argv[1]) if argv[1].isdigit() else None)
        print(reason)
        return 0 if ok else 1
    sys.stderr.write("usage: land.py decide <lines-after-verdict> | land.py base\n")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
