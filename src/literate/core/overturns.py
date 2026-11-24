"""Learning from the person's overturns during screening (H3-7, SPEC §7).

While the person checks the agent's decisions (the bundle's checks), each paper they decide
differently is a place the guide missed. :func:`overturns` lists them: papers outside the
calibration sample and the blind checks, where the person's current decision differs from the
agent's and was made after it. The guide agent learns from them; once a new guide is adopted the
person may have the agent's own unchecked decisions screened again (:func:`stale_decisions`).
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict

from literate.core.calibration import calibration_sample
from literate.core.decisions import UNSCREENED, latest_agent_decisions, latest_human_decisions
from literate.core.guide import GUIDE_ADOPTED, GuideError, adopted_guide, read_guide
from literate.core.holdout import checks
from literate.core.models import DecisionValue
from literate.core.store import ProjectStore

OVERTURN_BATCH = 5
"""Overturns since the latest guide after which a new draft is suggested."""
GUIDE_DRAFTED = "guide.drafted"
"""The guide agent's draft event (``literate.stages.guide_agent``)."""
GUIDE_AGENT = "guide-agent"
"""The ``by`` of a guide the guide agent drafted (``literate.stages.guide_agent``)."""


class Overturn(BaseModel):
    """A paper the person decided differently after the agent had decided it."""

    model_config = ConfigDict(frozen=True)

    paper_id: str
    agent: DecisionValue
    agent_guide: int | None
    """The guide the agent read when it decided (``None``: no guide)."""
    human: DecisionValue
    reason: str
    time: datetime


def overturns(store: ProjectStore) -> list[Overturn]:
    """The person's overturns of the agent, oldest first (library papers only)."""
    agent = latest_agent_decisions(store)
    human = latest_human_decisions(store)
    excluded = set(calibration_sample(store)) | {p for c in checks(store) for p in c.papers}
    found = []
    for paper in store.list_papers():
        a, h = agent.get(paper), human.get(paper)
        if a is None or h is None or paper in excluded:
            continue
        if a.criterion == UNSCREENED:  # the agent could not screen it: no guide decided it
            continue
        if h.decision == a.decision or h.time <= a.time:
            continue
        found.append(
            Overturn(
                paper_id=paper,
                agent=a.decision,
                agent_guide=a.guide_version,
                human=h.decision,
                reason=h.reason,
                time=h.time,
            )
        )
    return sorted(found, key=lambda o: o.time)


def latest_guide_time(store: ProjectStore) -> datetime | None:
    """When the latest guide was drafted by the agent or written by a person (a written guide is
    adopted at once). Adopting a draft does not count: the draft saw nothing newer than itself."""
    times = []
    for event in store.read("events"):
        if event.kind == GUIDE_DRAFTED:
            times.append(event.time)
        elif event.kind == GUIDE_ADOPTED and isinstance(event.data.get("version"), int):
            try:
                written_by = read_guide(store, int(event.data["version"])).by
            except GuideError:
                continue
            if written_by != GUIDE_AGENT:
                times.append(event.time)
    return times[-1] if times else None


def overturns_since_guide(store: ProjectStore) -> list[Overturn]:
    """The overturns a new guide draft has not seen yet."""
    since = latest_guide_time(store)
    return [o for o in overturns(store) if since is None or o.time > since]


def stale_decisions(store: ProjectStore) -> list[str]:
    """Papers the agent decided alone (no person's decision) under another guide than the
    adopted one, in library order: what re-screening with the adopted guide would change. Empty
    when no guide is adopted."""
    guide = adopted_guide(store)
    if guide is None:
        return []
    agent = latest_agent_decisions(store)
    human = latest_human_decisions(store)
    return [
        p
        for p in store.list_papers()
        if p in agent and p not in human and agent[p].guide_version != guide.version
    ]
