"""Query help (#960): the query agent drafts one query per picked database, with no tool and no
database called, and never moves the stage machine."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import jsonschema
import pytest

from literate.core.flow import ProjectFlow
from literate.core.machine import TransitionError
from literate.core.protocol import Criterion, Protocol, Question, protocol_to_yaml
from literate.core.queryplan import Concept, PlannedQuery, plan_from_yaml, plan_to_yaml
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate.stages.query_help import (
    AGENT_ID,
    DRAFTED,
    FAILED,
    KIND,
    latest_help,
    output_rules,
    output_schema,
    picked,
    run_query_help,
)

HUMAN = "dana"
PICKS = ["web_of_science", "google_scholar", "openalex"]


def _output(**changes: Any) -> dict[str, Any]:
    output: dict[str, Any] = {
        "concepts": [
            {"name": "sleep loss", "terms": ["sleep*", "insomnia"]},
            {"name": "memory", "terms": ["memor*", "recall"]},
        ],
        "queries": [
            {"database": "web_of_science", "query": "TS=((sleep* OR insomnia) AND memor*)",
             "rationale": "Topic search."},
            {"database": "google_scholar", "query": '"sleep loss" memory recall',
             "rationale": "Short: Scholar cuts long queries."},
            {"database": "openalex", "query": "(sleep OR insomnia) AND (memory OR recall)",
             "rationale": "No wildcard in OpenAlex."},
        ],
        "perspectives": [
            {"kind": "field", "name": "Neuroscience", "why": "Studies the same effect.",
             "terms": ["hippocampus"]},
        ],
    }  # fmt: skip
    output.update(changes)
    return output


def _protocol() -> Protocol:
    return Protocol(
        review_question="Does sleep loss impair memory in adults?",
        questions=(Question(id="Q1", text="Which memory task is used?"),),
        inclusion=(Criterion(id="I1", text="Adults"),),
    )


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    """A project at gather.upload, drafting (a person has started adding papers)."""
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    flow.approve("project", by=HUMAN)
    flow.start_drafting("scoping", by="scoping-agent")
    flow.store.write_version("protocol", protocol_to_yaml(_protocol()))
    flow.submit("scoping", by="scoping-agent")
    flow.approve("scoping", by=HUMAN)
    flow.start_drafting("gather.upload", by=HUMAN)
    return flow


def _state(flow: ProjectFlow) -> tuple[str, str]:
    machine = ProjectFlow(flow.store).machine  # read again from the store
    return machine.current_checkpoint, machine.status


def _events(flow: ProjectFlow, kind: str) -> list[Any]:
    return [e for e in flow.store.read("events") if e.kind == kind]


def test_a_draft_writes_the_plan_of_the_picked_databases(flow: ProjectFlow) -> None:
    runtime = FakeRuntime([FakeTurn.final(_output())], CostTracker(flow.store, budget_usd=5))
    before = _state(flow)
    outcome = run_query_help(flow, runtime, CostTracker(flow.store, budget_usd=5), PICKS)
    assert outcome.ok and outcome.version == 1
    assert _state(flow) == before  # not a checkpoint: the machine is where it was
    saved = latest_help(flow.store)
    assert saved is not None
    plan = saved[1]
    assert plan.databases == ("web_of_science", "google_scholar", "openalex")  # catalogue order
    assert plan.by == AGENT_ID and all(q.check is None for q in plan.queries)
    assert [p.name for p in plan.perspectives] == ["Neuroscience"]
    assert flow.store.read_latest("query_plan") is None  # gather.search's plan is untouched
    assert [e.data["version"] for e in _events(flow, DRAFTED)] == [1]
    task = runtime.tasks[0]
    assert task.tools == [] or all(t.name == "submit_output" for t in task.tools)
    first = task.messages[0].content
    assert first.startswith("Draft the queries for this review.")
    assert "Web of Science" in first and "256 characters" in first and "TS=(…)" in first
    assert "Scopus" not in first  # only the picked databases


def test_a_failed_run_writes_nothing_and_leaves_the_machine(flow: ProjectFlow) -> None:
    flow.submit("gather.upload", by=HUMAN)  # the library awaits review
    before = _state(flow)
    tracker = CostTracker(flow.store, budget_usd=5)
    runtime = FakeRuntime([FakeTurn.failure("the model is down")], tracker)
    outcome = run_query_help(flow, runtime, tracker, ["scopus"])
    assert not outcome.ok and outcome.reason and "the model is down" in outcome.reason
    assert _state(flow) == before
    assert latest_help(flow.store) is None
    assert len(_events(flow, FAILED)) == 1


def test_a_revision_starts_from_the_saved_keywords_and_keeps_the_persons_queries(
    flow: ProjectFlow,
) -> None:
    """The person edited a keyword and wrote a Scopus query; the revision picks only Web of
    Science. Its message shows the saved keywords and the person's query; the new plan keeps the
    person's Scopus query (no longer picked), drops the agent's Google Scholar and OpenAlex ones,
    and records the new pick."""
    saved = plan_from_yaml(plan_to_yaml(_plan()))
    flow.store.write_version(KIND, plan_to_yaml(saved))
    tracker = CostTracker(flow.store, budget_usd=5)
    wos_only = _output(queries=[_output()["queries"][0]])
    runtime = FakeRuntime([FakeTurn.final(wos_only)], tracker)
    outcome = run_query_help(flow, runtime, tracker, ["web_of_science"], request="Add rodents")
    assert outcome.ok and outcome.version == 2
    first = runtime.tasks[0].messages[0].content
    assert first.startswith("Revise the queries for this review.")
    assert "The person asks:\nAdd rodents" in first
    assert "- sleep loss: sleep*, insomnia, sleep deprivation" in first
    assert "- scopus: TITLE-ABS-KEY(sleep*)" in first
    plan = latest_help(flow.store)[1]  # type: ignore[index]
    assert [(q.database, q.by) for q in plan.queries] == [
        ("web_of_science", None),
        ("scopus", HUMAN),
    ]
    assert plan.databases == ("web_of_science",)


def _plan() -> Any:
    from literate.core.queryplan import QueryPlan

    return QueryPlan(
        protocol_version=1,
        concepts=(Concept(name="sleep loss", terms=("sleep*", "insomnia", "sleep deprivation")),),
        queries=(
            PlannedQuery(database="google_scholar", query='"sleep loss" memory'),
            PlannedQuery(database="openalex", query="sleep AND memory"),
            PlannedQuery(database="scopus", query="TITLE-ABS-KEY(sleep*)", by=HUMAN),
        ),
        databases=("google_scholar", "openalex"),
        by=HUMAN,
    )


@pytest.mark.parametrize(
    ("database", "query", "why"),
    [
        ("openalex", "sleep* AND memory", "holds a *"),
        ("google_scholar", "x" * 257, "longer than the 256 characters"),
        ("crossref", "(sleep) memory", "holds AND, OR, NOT or a bracket"),
    ],
)
def test_each_databases_rules_send_a_query_back(database: str, query: str, why: str) -> None:
    rules = output_rules([database])
    bad = {"queries": [{"database": database, "query": query, "rationale": "r"}]}
    with pytest.raises(jsonschema.ValidationError) as caught:
        jsonschema.validate(bad, rules)
    assert why in str(caught.value)
    good = {"queries": [{"database": database, "query": "sleep memory", "rationale": "r"}]}
    jsonschema.validate(good, rules)
    missing = {"queries": []}
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(missing, rules)


def test_the_output_schema_takes_only_the_picked_databases() -> None:
    schema = output_schema(["web_of_science"])
    items = schema["properties"]["queries"]
    assert items["items"]["properties"]["database"]["enum"] == ["web_of_science"]
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(_output(), schema)


def test_drafting_is_refused_outside_gather_upload_and_for_unknown_databases(
    tmp_path: Path, flow: ProjectFlow
) -> None:
    with pytest.raises(ValueError, match="unknown database"):
        picked(["scopus", "nowhere"])
    with pytest.raises(ValueError, match="at least one"):
        picked([])
    early = ProjectFlow.create(tmp_path / "early", "early", "Early review", "scoping")
    tracker = CostTracker(early.store, budget_usd=5)
    with pytest.raises(TransitionError, match="gather.upload"):
        run_query_help(early, FakeRuntime([], tracker), tracker, ["scopus"])

