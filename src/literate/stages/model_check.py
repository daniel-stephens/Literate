"""Run a model check: a candidate model screens papers the person has decided (H13-6b).

The screening agent's prompt, schema and read-only tools, with the adopted guide after the
protocol's criteria (as screening and the learning rounds use them, through
:func:`~literate.stages.criteria_trial.trial_screen`), on the sample of
:func:`~literate.core.model_check.model_sample`. Like the criteria trial (H7-2a) it records one
``model.checked`` event and never a decision, and moves no stage. Its agent runs and costs are
recorded under ``filter`` by :data:`~literate.core.model_check.MODEL_CHECK_AGENT`, so the cost
estimate's history of the filter agent (H13-5) is not mixed with another model's runs.
"""

from __future__ import annotations

from literate.core.calibration import agreement, cohen_kappa
from literate.core.flow import ProjectFlow
from literate.core.guide import adopted_guide
from literate.core.model_check import (
    CHECKPOINT,
    DEFAULT_SIZE,
    MODEL_CHECK_AGENT,
    MODEL_CHECKED,
    Disagreement,
    ModelCheck,
    ModelCheckError,
    decided_papers,
    model_sample,
)
from literate.core.models import DecisionValue, Event
from literate.core.protocol import protocol_from_yaml
from literate.runtime.base import AgentRuntime
from literate.runtime.cost import CostTracker
from literate.stages.base import AGENT_RUN
from literate.stages.criteria_trial import trial_screen


def check_model(
    flow: ProjectFlow,
    runtime: AgentRuntime,
    tracker: CostTracker,
    *,
    by: str,
    model: str | None = None,
    size: int = DEFAULT_SIZE,
    seed: int = 0,
    connection: int | None = None,
    connection_name: str | None = None,
    connection_host: str | None = None,
) -> ModelCheck:
    """Screen the check's sample with ``runtime`` and ``model`` and compare with the person.

    Agreement and Cohen's kappa are over the papers the model judged, as ``(model, person)``
    pairs (:func:`~literate.core.calibration.cohen_kappa`, the blind check's). A paper the model
    could not judge after a retry is listed in ``not_judged``; a budget stop ends the check with
    the papers done so far (``stopped: budget``). Either way one ``model.checked`` event is
    recorded and nothing else but the runs' ``agent.run`` events and costs.

    Raises:
        ModelCheckError: as :func:`~literate.core.model_check.model_sample`, or the project has
            no adopted protocol. Nothing is written.
    """
    store = flow.store
    papers = check_ready(flow, size, seed)
    version = store.meta.protocol_version
    protocol = protocol_from_yaml(store.read_version("protocol", version))
    guide = adopted_guide(store)
    person = decided_papers(store)
    pairs: list[tuple[DecisionValue, DecisionValue]] = []
    disagreements: list[Disagreement] = []
    not_judged: list[str] = []
    stopped: str | None = None
    cost = 0.0
    done: list[str] = []
    before = len(store.read("events"))
    for paper_id in papers:
        row, spent = trial_screen(
            store,
            protocol,
            paper_id,
            runtime,
            tracker,
            checkpoint=CHECKPOINT,
            guide=guide,
            model=model,
            seed=seed,
            agent_id=MODEL_CHECK_AGENT,
        )
        cost += spent
        if row is None:
            stopped = "budget"
            break
        done.append(paper_id)
        if row.decision is None:
            not_judged.append(paper_id)
            continue
        pairs.append((row.decision, person[paper_id]))
        if row.decision != person[paper_id]:
            disagreements.append(
                Disagreement(
                    paper_id=paper_id,
                    title=row.title,
                    person=person[paper_id],
                    model=row.decision,
                    reason=row.reason,
                )
            )
    check = ModelCheck(
        model=model or _model_used(flow, before),
        runtime=getattr(runtime, "name", "unknown"),
        connection=connection,
        connection_name=connection_name,
        connection_host=connection_host,
        by=by,
        seed=seed,
        size=size,
        papers=tuple(done),
        n=len(pairs),
        agreement=agreement(pairs),
        kappa=cohen_kappa(pairs),
        disagreements=tuple(disagreements),
        not_judged=tuple(not_judged),
        stopped=stopped,
        cost_usd=round(cost, 6),
        protocol_version=version,
        guide_version=guide.version if guide is not None else None,
    )
    store.append(
        "events",
        Event(
            kind=MODEL_CHECKED,
            stage=CHECKPOINT,
            by=MODEL_CHECK_AGENT,
            data=check.model_dump(mode="json", exclude={"time"}),
        ),
    )
    return check


def check_ready(flow: ProjectFlow, size: int = DEFAULT_SIZE, seed: int = 0) -> list[str]:
    """The check's sample, or why it cannot run, before a job starts.

    Raises:
        ModelCheckError: as :func:`check_model`.
    """
    if flow.store.meta.protocol_version < 1:
        raise ModelCheckError("a model check needs an adopted protocol and your screening")
    return model_sample(flow.store, size, seed)


def _model_used(flow: ProjectFlow, before: int) -> str | None:
    """The model this check's runs reported (the events after the first ``before``): the
    runtime's own default, when none was named. ``None`` when no run reported one (a runtime
    that raised records ``unknown``)."""
    for event in reversed(flow.store.read("events")[before:]):
        if event.kind == AGENT_RUN and event.by == MODEL_CHECK_AGENT:
            model = event.data.get("model")
            if model and model != "unknown":
                return str(model)
    return None
