"""The synthesis plan, its approval, and what the report says of it (H8-6, contract C9).

In a review type with ``quality_scoring`` (systematic), synthesis without meta-analysis follows a
plan a person approved before it is drafted. The plan covers what the SWiM reporting guideline
asks (Campbell M et al., "Synthesis without meta-analysis (SWiM) in systematic reviews", BMJ
2020;368:l6890, Table 1): the groups and why (item 1), the standardised metric or the outcome
metric compared (item 2; PRISMA 2020 item 12), the method per group (item 3; SWiM Table 2 names
"summarising effect estimates", "combining P values" and "vote counting based on direction of
effect"), how heterogeneity is examined (item 5; PRISMA 2020 item 13e), sensitivity checks
(PRISMA 2020 item 13f) and how reporting bias is considered (PRISMA 2020 item 14). Literate
offers vote counting only by direction of effect, never by P values or significance, and a
structured narrative for groups whose results cannot be compared numerically.

Certainty rows key on the protocol's ``outcomes``. When the protocol has none, the plan proposes
them and a person approves them with the plan (DECISIONS 2026-12-13). Approval is an event
``synthesis_plan.approved`` naming the version and whether extraction (``review``) was already
approved, which the methods paragraph states. :func:`synthesis_plan_gate` refuses to approve
``synthesis`` without an approved plan, a certainty version under it for every outcome, and a
report rendered from that certainty version.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from literate.core import certainty as cert
from literate.core.decisions import require_person
from literate.core.gates import approval_check
from literate.core.machine import StageMachine, TransitionError
from literate.core.models import Event
from literate.core.protocol import Outcome, Protocol, protocol_from_yaml
from literate.core.store import UnknownRecordError
from literate.core.store_api import Store

APPROVED = "synthesis_plan.approved"
"""The event kind of a person's approval of a plan version."""
Method = Literal["vote_counting_direction_of_effect", "summarising_effect_estimates", "narrative"]
METHODS: dict[str, str] = {
    "vote_counting_direction_of_effect": "vote counting based on direction of effect",
    "summarising_effect_estimates": "summarising effect estimates",
    "narrative": "structured narrative, without a statistical synthesis",
}
Text = Annotated[str, StringConstraints(min_length=1, max_length=2000, pattern=r"\S")]


class PlanError(ValueError):
    """A plan that breaks its rules or the protocol, or an approval that cannot be recorded."""


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PlanGroup(_Frozen):
    """One synthesis group: the outcomes it compares, the metric and the method, with reasons."""

    id: str = Field(pattern=r"^G[1-9]\d*$")
    name: Text
    rationale: Text
    outcome_ids: tuple[str, ...] = Field(min_length=1)
    metric: Text
    method: Method
    method_reason: Text


class SynthesisPlan(_Frozen):
    """A ``synthesis_plan`` version (see the module doc for the items each field answers)."""

    groups: tuple[PlanGroup, ...] = Field(min_length=1)
    heterogeneity: Text
    sensitivity: Text
    reporting_bias: Text
    outcomes: tuple[Outcome, ...] = ()
    """Outcomes proposed by the plan; only when the protocol has none."""


class ApprovedPlan(BaseModel):
    """The plan version a person approved, with who, when and whether after extraction."""

    version: int
    plan: SynthesisPlan
    by: str
    time: datetime
    after_extraction: bool


def plan_problems(plan: SynthesisPlan, protocol: Protocol) -> list[str]:
    """What is wrong with ``plan`` for ``protocol`` (empty when nothing is): outcomes proposed
    beside the protocol's or missing without them, repeated ids, a group naming an unknown
    outcome, or an outcome in no group."""
    problems = []
    if protocol.outcomes and plan.outcomes:
        problems.append("the protocol names the outcomes; the plan must not propose others")
    outcomes = [o.id for o in protocol.outcomes or plan.outcomes]
    if not outcomes:
        problems.append("the protocol has no outcomes, so the plan proposes them")
    if len(set(outcomes)) != len(outcomes):
        problems.append("outcome ids must be unique")
    groups = [g.id for g in plan.groups]
    if len(set(groups)) != len(groups):
        problems.append("group ids must be unique")
    named = {o for g in plan.groups for o in g.outcome_ids}
    if unknown := sorted(named - set(outcomes)):
        problems.append(f"groups name unknown outcomes: {unknown}")
    if missing := [o for o in outcomes if o not in named]:
        problems.append(f"outcomes in no group: {missing}")
    return problems


def outcomes_of(protocol: Protocol, plan: SynthesisPlan) -> tuple[Outcome, ...]:
    """The outcomes certainty is rated for: the protocol's, else the plan's."""
    return protocol.outcomes or plan.outcomes


def adopted_protocol(store: Store) -> Protocol:
    """The adopted protocol.

    Raises:
        TransitionError: no protocol is adopted yet.
    """
    if store.meta.protocol_version < 1:
        raise TransitionError("the project has no adopted protocol; approve scoping first")
    return protocol_from_yaml(store.read_version("protocol", store.meta.protocol_version))


def to_yaml(plan: SynthesisPlan) -> str:
    """``plan`` as the YAML of a ``synthesis_plan`` version."""
    return yaml.safe_dump(plan.model_dump(mode="json"), sort_keys=False, allow_unicode=True)


def read_plan(store: Store, version: int) -> SynthesisPlan:
    """One plan version.

    Raises:
        PlanError: the version does not exist.
    """
    try:
        text = store.read_version("synthesis_plan", version)
    except UnknownRecordError as exc:
        raise PlanError(f"synthesis plan v{version} does not exist") from exc
    return SynthesisPlan.model_validate(yaml.safe_load(text))


def write_plan(store: Store, plan: SynthesisPlan, by: str) -> int:
    """Check ``plan`` against the adopted protocol and write it as the next version.

    Raises:
        PlanError: the plan breaks a rule of :func:`plan_problems`.
        TransitionError: the review type has no synthesis plan, no protocol is adopted, or
            synthesis is approved.
    """
    not_closed(store)
    if problems := plan_problems(plan, adopted_protocol(store)):
        raise PlanError("; ".join(problems))
    version = store.write_version("synthesis_plan", to_yaml(plan))
    store.append("events", Event(kind="synthesis_plan.written", by=by, data={"version": version}))
    return version


def approve_plan(store: Store, version: int, by: str) -> ApprovedPlan:
    """Record a person's approval of plan ``version``.

    Raises:
        DecisionError: ``by`` is not a person.
        PlanError: the version does not exist or breaks a rule.
        TransitionError: no protocol is adopted, synthesis awaits review (send it back first,
            so the report is drafted again under the new plan), or synthesis is approved.
    """
    require_person(by)
    not_closed(store)
    machine = StageMachine(store)
    if machine.current_checkpoint == "synthesis" and machine.status == "awaiting_review":
        raise TransitionError(
            "the synthesis report awaits review under the approved plan; send it back before "
            "approving another plan"
        )
    plan = read_plan(store, version)
    if problems := plan_problems(plan, adopted_protocol(store)):
        raise PlanError("; ".join(problems))
    order = machine.checkpoints
    after = order.index(machine.current_checkpoint) > order.index("review")
    data = {"version": version, "after_extraction": after}
    event = Event(kind=APPROVED, stage=machine.current_checkpoint, by=by, data=data)
    store.append("events", event)
    return ApprovedPlan(version=version, plan=plan, by=by, time=event.time, after_extraction=after)


def approved_plan(store: Store) -> ApprovedPlan | None:
    """The plan version most recently approved, or ``None``."""
    for event in reversed(store.read("events")):
        if event.kind == APPROVED:
            version = int(event.data["version"])
            return ApprovedPlan(
                version=version,
                plan=read_plan(store, version),
                by=event.by or "",
                time=event.time,
                after_extraction=bool(event.data.get("after_extraction")),
            )
    return None


def require_plan(store: Store, before: str = "synthesis is drafted") -> ApprovedPlan | None:
    """The approved plan of a review type with ``quality_scoring``; ``None`` for other types.

    ``before`` names what is waiting for the plan, for the refusal (#444).

    Raises:
        TransitionError: the review needs a plan and none is approved, or the approved one no
            longer fits the protocol (an amendment changed its outcomes).
    """
    if not store.settings.quality_scoring:
        return None
    approved = approved_plan(store)
    if approved is None:
        raise TransitionError(f"approve a synthesis plan before {before}")
    if reason := _stale(store, approved):
        raise TransitionError(reason)
    return approved


def _stale(store: Store, approved: ApprovedPlan) -> str | None:
    """Why the approved plan no longer fits the adopted protocol (an amendment changed its
    outcomes), or ``None``."""
    if problems := plan_problems(approved.plan, adopted_protocol(store)):
        return (
            f"synthesis plan v{approved.version} no longer fits protocol "
            f"v{store.meta.protocol_version} ({'; '.join(problems)}); approve a new plan"
        )
    return None


def not_closed(store: Store) -> None:
    """Refuse a change to the plan in a review type without one, or once synthesis is approved.

    Raises:
        TransitionError: the review type has no synthesis plan, or synthesis is approved.
    """
    if not store.settings.quality_scoring:
        raise TransitionError(f"a {store.meta.review_type} review has no synthesis plan")
    machine = StageMachine(store)
    if machine.is_done:
        raise TransitionError("synthesis is approved; the plan can no longer change")


def methods_lines(approved: ApprovedPlan) -> list[str]:
    """The report's "Synthesis methods" paragraph from the approved plan."""
    from literate.core.synthesis import _plain

    plan = approved.plan
    when = approved.time.date().isoformat()
    after = " It was approved after data extraction." if approved.after_extraction else ""
    groups = " ".join(
        f"{g.id} ({_plain(g.name)}; outcomes {', '.join(g.outcome_ids)}): "
        f"{METHODS[g.method]}, because {_plain(g.method_reason)}; metric: {_plain(g.metric)}."
        for g in plan.groups
    )
    return [
        "### Synthesis methods",
        "",
        (
            f"Results were synthesised without meta-analysis, following synthesis plan "
            f"v{approved.version}, approved by {_plain(approved.by)} on {when}.{after} "
            f"Groups: {groups} Heterogeneity: {_plain(plan.heterogeneity)} "
            f"Sensitivity: {_plain(plan.sensitivity)} "
            f"Reporting bias: {_plain(plan.reporting_bias)} Certainty of each outcome was rated "
            f"with GRADE as adapted for software engineering by Dybå and Dingsøyr (2008): the "
            f"starting level comes from study design and is lowered for study quality, "
            f"consistency, directness, imprecise or sparse data and reporting bias."
        ),
    ]


def report_sections(store: Store, protocol: Protocol) -> tuple[list[str], list[str]]:
    """The methods paragraph and the summary-of-findings table a ``quality_scoring`` report
    adds; both empty for other review types, so their reports are unchanged."""
    if not store.settings.quality_scoring:
        return [], []
    approved = approved_plan(store)
    if approved is None:
        return [], []
    names = {o.id: o.name for o in outcomes_of(protocol, approved.plan)}
    found = cert.latest(store)
    if found is None or found[1].plan_version != approved.version:
        sof = [f"## Summary of findings ({cert.LABEL})", "", "Certainty is not yet rated."]
    else:
        sof = cert.summary_of_findings(found[1], found[0], names)
    return ["", *methods_lines(approved)], ["", *sof]


@approval_check("synthesis")
def synthesis_plan_gate(store: Store, by: str) -> str | None:
    """Refuse to approve ``synthesis`` in a ``quality_scoring`` review without an approved plan
    that fits the adopted protocol or when the latest report followed another plan version, and
    without a certainty version under it rating every outcome and a report showing it."""
    if not store.settings.quality_scoring:
        return None
    approved = approved_plan(store)
    if approved is None:
        return "no synthesis plan is approved"
    if reason := _stale(store, approved):
        return reason
    report = store.read_latest("report")
    followed = None if report is None else plan_version_of(report[1])
    if report is not None and followed != approved.version:
        return (
            f"report v{report[0]} follows synthesis plan v{followed}, but v{approved.version} "
            f"is approved; run synthesis again"
        )
    found = cert.latest(store)
    if found is None or found[1].plan_version != approved.version:
        return f"certainty is not rated under synthesis plan v{approved.version}"
    protocol = adopted_protocol(store)
    wanted = {o.id for o in outcomes_of(protocol, approved.plan)}
    if missing := sorted(wanted - {r.outcome_id for r in found[1].rows}):
        return f"certainty does not rate {missing}"
    if report is None or cert.report_version_of(report[1]) != found[0]:
        return f"the report does not show certainty v{found[0]}; run synthesis again"
    return None


def plan_version_of(report: str) -> int | None:
    """The plan version a rendered report's "Synthesis methods" paragraph names, if any: the
    paragraph's opening line, as :func:`methods_lines` writes it (keep the two in step)."""
    match = re.search(
        r"^Results were synthesised without meta-analysis, following synthesis plan v(\d+),",
        report,
        re.MULTILINE,
    )
    return int(match.group(1)) if match else None


def refresh_report(store: Store, protocol: Protocol) -> int | None:
    """Write the latest report again with its summary of findings re-rendered from the newest
    certainty version, so a rating or override shows without a new synthesis run; returns the
    new version, or ``None`` when there is no report with that section."""
    found = store.read_latest("report")
    if found is None:
        return None
    text = found[1]
    head = f"\n## Summary of findings ({cert.LABEL})"
    start = text.find(head)
    # up to the next section: the quote and claim checks (H13-10), or Evidence in older reports
    ends = [text.find(f"\n## {name}", start) for name in ("Quote and claim checks", "Evidence")]
    end = min((e for e in ends if e >= 0), default=-1)
    if start < 0 or end < 0:
        return None
    _, sof = report_sections(store, protocol)
    return store.write_version("report", text[:start] + "\n".join(sof) + "\n" + text[end:])


def plan_view(store: Store) -> dict[str, Any]:
    """The plan and certainty state for the API: the latest plan, the approved one, the outcomes
    and the latest certainty version."""
    latest = store.read_latest("synthesis_plan")
    approved = approved_plan(store)
    found = cert.latest(store)
    return {
        "latest": None
        if latest is None
        else {"version": latest[0], "plan": read_plan(store, latest[0]).model_dump(mode="json")},
        "approved": None if approved is None else approved.model_dump(mode="json"),
        "certainty": None
        if found is None
        else {"version": found[0], **found[1].model_dump(mode="json")},
    }
