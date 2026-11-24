"""The blind check: agreement measured on papers the guide did not learn from (H3-6, SPEC §7).

Agreement on the calibration papers is optimistic: the guide was learned from them. Once the
calibration sample is labelled, :func:`check_state` names :data:`HOLDOUT_SIZE` further papers in a
seeded order (outside the sample and earlier checks). The person labels them before the agent
screens them; the filter then screens the sample and these papers first and records the result
(:func:`record_check`, a ``holdout.done`` event). At kappa ≥ :data:`KAPPA_THRESHOLD` the agent goes
on alone; below, the person chooses another round (the learning target grows by 5, then a fresh
check), going ahead with a recorded reason (:func:`accept_check`), or screening the rest by hand
(DECISIONS 2026-11-18). Everything is read from the log.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict

from literate.core.calibration import (
    agreement,
    calibration_sample,
    cohen_kappa,
    seeded_order,
    since_send_back,
)
from literate.core.decisions import (
    FILTER,
    latest_agent_decisions,
    latest_human_decisions,
    require_person,
)
from literate.core.learning import HOLDOUT_ACCEPTED, HOLDOUT_DONE, learning_needs
from literate.core.machine import TransitionError
from literate.core.models import Event
from literate.core.store import ProjectStore
from literate.core.versions import screening_base, screening_versions

HOLDOUT_SIZE = 10
"""Papers in one blind check."""
KAPPA_THRESHOLD = 0.7
"""The agent screens alone only at a check kappa of at least this (DECISIONS 2026-11-18)."""
MAX_REASON = 1000

CheckStatus = Literal["pending", "passed", "failed", "accepted", "none"]


class Check(BaseModel):
    """A recorded blind check."""

    model_config = ConfigDict(frozen=True)

    papers: tuple[str, ...]
    n: int
    agreement: float | None
    kappa: float | None
    passed: bool
    sample_size: int
    accepted: str | None = None
    """The person's reason for going ahead after it failed, if they did."""


class CheckState(BaseModel):
    """Where the blind check stands for the current sample."""

    model_config = ConfigDict(frozen=True)

    status: CheckStatus
    """``pending``: a check is due on ``papers``; ``passed``/``accepted``: settled, screen on;
    ``failed``: below the threshold, the person must choose; ``none``: no paper left for one."""
    papers: tuple[str, ...] = ()
    latest: Check | None = None


def checks(store: ProjectStore) -> list[Check]:
    """The recorded checks under the current criteria, oldest first, each with any acceptance."""
    versions = screening_versions(store)
    since = since_send_back(store)  # a send-back voids the screening a check measured
    found: list[Check] = []
    for event in store.read("events"):
        if since is not None and event.time <= since:
            continue
        if event.kind == HOLDOUT_DONE and event.data.get("protocol_version") in versions:
            found.append(
                Check(
                    papers=tuple(event.data.get("papers", [])),
                    n=int(event.data.get("n", 0)),
                    agreement=event.data.get("agreement"),
                    kappa=event.data.get("kappa"),
                    passed=bool(event.data.get("passed")),
                    sample_size=int(event.data.get("sample_size", 0)),
                )
            )
        elif (
            event.kind == HOLDOUT_ACCEPTED
            and found
            and tuple(event.data.get("papers", [])) == found[-1].papers
        ):
            found[-1] = found[-1].model_copy(update={"accepted": str(event.data.get("reason"))})
    return found


def check_state(store: ProjectStore, sample: Sequence[str]) -> CheckState:
    """The check due for this (labelled) ``sample``, or how the latest one stands.

    A failed check stays the state until the sample grows (another round) or the person goes
    ahead; a grown sample needs a fresh check on new papers.
    """
    done = checks(store)
    latest = done[-1] if done else None
    if latest is not None:
        if latest.passed:
            return CheckState(status="passed", papers=latest.papers, latest=latest)
        if latest.accepted is not None:
            return CheckState(status="accepted", papers=latest.papers, latest=latest)
        if len(sample) <= latest.sample_size:
            return CheckState(status="failed", papers=latest.papers, latest=latest)
    used = set(sample) | {p for c in done for p in c.papers}
    seed = f"{store.slug}:holdout-v{screening_base(store)}-c{len(done) + 1}"
    papers = seeded_order(seed, [p for p in store.list_papers() if p not in used])[:HOLDOUT_SIZE]
    if not papers:
        return CheckState(status="none", latest=latest)
    return CheckState(status="pending", papers=tuple(papers), latest=latest)


def pending_check(store: ProjectStore) -> tuple[str, ...]:
    """The papers of a check due now, or ``()``: only once the calibration sample is labelled and
    the learning rounds (if any) are complete, so no paper is named before it can stay blind."""
    sample = calibration_sample(store)
    labelled = latest_human_decisions(store)
    if not sample or any(p not in labelled for p in sample):
        return ()
    if learning_needs(store, sample) is not None:
        return ()
    state = check_state(store, sample)
    return state.papers if state.status == "pending" else ()


def record_check(store: ProjectStore, papers: Sequence[str], sample_size: int) -> Check:
    """Measure the agent against the person's labels on ``papers`` and record it (``holdout.done``).

    An undefined kappa (both sides always gave one value) does not pass: it shows no agreement
    beyond chance.
    """
    agent = latest_agent_decisions(store)
    human = latest_human_decisions(store)
    both = [p for p in papers if p in agent and p in human]
    pairs = [(agent[p].decision, human[p].decision) for p in both]
    kappa = cohen_kappa(pairs)
    check = Check(
        papers=tuple(papers),
        n=len(both),
        agreement=agreement(pairs),
        kappa=kappa,
        passed=kappa is not None and kappa >= KAPPA_THRESHOLD,
        sample_size=sample_size,
    )
    store.append(
        "events",
        Event(
            kind=HOLDOUT_DONE,
            stage=FILTER,
            by="filter-agent",
            data={
                **check.model_dump(mode="json", exclude={"accepted"}),
                "papers": list(check.papers),
                "protocol_version": store.meta.protocol_version,
                "threshold": KAPPA_THRESHOLD,
            },
        ),
    )
    return check


def accept_check(store: ProjectStore, reason: str, by: str) -> Check:
    """A person goes ahead after a failed check, with a reason the checklist reports.

    Raises:
        DecisionError: ``by`` is not a person.
        TransitionError: the latest check did not fail, or the person already went ahead.
        ValueError: the reason is blank or longer than :data:`MAX_REASON` characters.
        Nothing is written in any case.
    """
    require_person(by)
    done = checks(store)
    if not done or done[-1].passed or done[-1].accepted is not None:
        raise TransitionError("there is no failed blind check to go ahead from")
    clean = " ".join(reason.split())
    if not clean:
        raise ValueError("say why you go ahead: the reason is reported in the checklist")
    if len(clean) > MAX_REASON:
        raise ValueError(f"the reason is longer than {MAX_REASON} characters")
    store.append(
        "events",
        Event(
            kind=HOLDOUT_ACCEPTED,
            stage=FILTER,
            by=by,
            data={"reason": clean, "kappa": done[-1].kappa, "papers": list(done[-1].papers)},
        ),
    )
    return done[-1].model_copy(update={"accepted": clean})


def below_message(check: Check) -> str:
    """Why screening stopped after a failed check, and the person's three choices."""
    kappa = "undefined" if check.kappa is None else f"{check.kappa:.2f}"
    return (
        f"below_threshold: Cohen's kappa {kappa} on the {check.n} blind check papers is below "
        f"{KAPPA_THRESHOLD}; choose another learning round (then a fresh check), go ahead with a "
        "reason, or screen the rest yourself"
    )
