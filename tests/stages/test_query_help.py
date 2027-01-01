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
from literate.core.queryplan import (
    Concept,
    PlannedQuery,
    QueryPlanError,
    plan_from_yaml,
    plan_to_yaml,
)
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
    assert _events(flow, DRAFTED)[-1].data["left_out"] == []


def test_a_database_the_persons_queries_fill_is_said_to_be_left_out(flow: ProjectFlow) -> None:
    """Review of #969, R1-4: five queries of the person's own on Web of Science leave no room
    for the agent's; the event says so, so the page can."""
    mine = tuple(
        PlannedQuery(database="web_of_science", query=f"TS=(sleep* AND memor{n}*)", by=HUMAN)
        for n in range(5)
    )
    saved = _plan().model_copy(update={"queries": mine, "databases": ("web_of_science",)})
    flow.store.write_version(KIND, plan_to_yaml(saved))
    tracker = CostTracker(flow.store, budget_usd=5)
    wos_only = _output(queries=[_output()["queries"][0]])
    runtime = FakeRuntime([FakeTurn.final(wos_only)], tracker)
    assert run_query_help(flow, runtime, tracker, ["web_of_science"]).ok
    plan = latest_help(flow.store)[1]  # type: ignore[index]
    assert [q.query for q in plan.queries] == [q.query for q in mine]
    assert _events(flow, DRAFTED)[-1].data["left_out"] == ["web_of_science"]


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


def _wildcard_in_openalex() -> dict[str, Any]:
    queries = _output()["queries"]
    queries[2] = {**queries[2], "query": "(sleep* OR insomnia) AND memor*"}
    return _output(queries=queries)


def _two_for_wos() -> dict[str, Any]:
    queries = _output()["queries"]
    # as many queries as picks (the schema's cap), but two on Web of Science
    return _output(queries=[*queries[:2], {**queries[0], "query": "TS=(sleep* AND recall)"}])


@pytest.mark.parametrize(
    ("bad", "why"),
    [
        (_wildcard_in_openalex, "the query for openalex"),
        (_two_for_wos, "has two queries for web_of_science"),
    ],
)
def test_a_breaking_query_is_sent_back_in_the_run(flow: ProjectFlow, bad: Any, why: str) -> None:
    """Review of #969, R1-1: the run gives the agent the rules; a breaking submission is rejected
    with its reason, and only the corrected plan is saved."""
    tracker = CostTracker(flow.store, budget_usd=5)
    turns = [FakeTurn.final(bad()), FakeTurn.final(_output())]
    seen: list[list[Any]] = []

    def script(messages: list[Any]) -> FakeTurn:
        seen.append(list(messages))
        return turns[len(seen) - 1]

    outcome = run_query_help(flow, FakeRuntime(script, tracker), tracker, PICKS)
    assert outcome.ok and outcome.version == 1
    rejected = [m.tool_result for m in seen[1] if m.tool_result is not None]
    assert len(rejected) == 1 and why in (rejected[0].error or "")
    saved = latest_help(flow.store)
    assert saved is not None
    assert [q.query for q in saved[1].queries] == [q["query"] for q in _output()["queries"]]


def test_a_query_never_corrected_fails_and_writes_nothing(flow: ProjectFlow) -> None:
    before = _state(flow)
    tracker = CostTracker(flow.store, budget_usd=5)
    runtime = FakeRuntime([FakeTurn.final(_wildcard_in_openalex())], tracker)
    outcome = run_query_help(flow, runtime, tracker, PICKS)
    assert not outcome.ok and outcome.stop_reason == "invalid_output"
    assert outcome.reason is not None and "the query for openalex" in outcome.reason
    assert latest_help(flow.store) is None and len(_events(flow, FAILED)) == 1
    assert _state(flow) == before


def test_drafting_is_refused_without_an_adopted_protocol(flow: ProjectFlow) -> None:
    """Review of #969, R1-2: at gather.upload with no adopted protocol, nothing runs."""
    flow.store.update_meta(protocol_version=0)
    tracker = CostTracker(flow.store, budget_usd=5)
    runtime = FakeRuntime([], tracker)
    with pytest.raises(TransitionError, match="no adopted protocol"):
        run_query_help(flow, runtime, tracker, PICKS)
    assert runtime.tasks == [] and latest_help(flow.store) is None


def test_a_failed_write_is_recorded(flow: ProjectFlow, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review of #969, R1-5: the run is paid for, so a failed write is a failure event."""
    tracker = CostTracker(flow.store, budget_usd=5)
    runtime = FakeRuntime([FakeTurn.final(_output())], tracker)

    def broken(*_: Any) -> int:
        raise OSError("disk full")

    monkeypatch.setattr(flow.store, "write_version", broken)
    outcome = run_query_help(flow, runtime, tracker, PICKS)
    assert not outcome.ok and outcome.stop_reason == "error"
    assert outcome.reason is not None and "disk full" in outcome.reason
    (failed,) = _events(flow, FAILED)
    assert "disk full" in failed.data["reason"]


def test_the_e2e_script_answers_a_draft_and_a_revision(flow: ProjectFlow) -> None:
    """The browser tests' fake runtime (web/e2e/script.json) answers query help when Scopus and
    PubMed are picked: a revision rule first, then a draft rule, each within the rules, and each
    matching the message the agent is really sent (review of #972, R1-4)."""
    import json

    from literate.stages.query_help import request_message

    script = Path(__file__).parents[2] / "web" / "e2e" / "script.json"
    rules = [r for r in json.loads(script.read_text()) if r.get("stage") == "gather.upload"]
    assert [r["contains"][0] for r in rules[:2]] == [
        "Revise the queries for this review.",
        "Draft the queries for this review.",
    ]
    for rule in rules[:2]:
        jsonschema.validate(rule["output"], output_schema(["scopus", "pubmed"]))
        jsonschema.validate(rule["output"], output_rules(["scopus", "pubmed"]))
    picks = ["scopus", "pubmed"]
    draft = request_message(flow.store, 1, picks, "")
    _saved(flow)
    revision = request_message(flow.store, 1, picks, "")
    for rule, message in zip(rules[:2], (revision, draft), strict=True):
        assert all(text in message for text in rule["contains"]), rule["contains"]
    assert rules[0]["contains"][0] not in draft  # the revision rule never answers a draft


def _saved(flow: ProjectFlow) -> int:
    return flow.store.write_version(KIND, plan_to_yaml(_plan()))


def test_a_save_writes_the_persons_edits_as_the_next_version(flow: ProjectFlow) -> None:
    from literate.stages.query_help import EDITED, save_query_help

    _saved(flow)
    before = _state(flow)
    version, plan = save_query_help(
        flow,
        1,
        HUMAN,
        queries=[
            ("openalex", "sleep AND (memory OR recall)", None, False),  # its one query, replaced
            ("web_of_science", "TS=(sleep* AND memor*)", None, False),  # none there: added
            ("scopus", "TITLE-ABS-KEY(sleep* AND memor*)", None, True),  # a second Scopus query
        ],
        remove=[("google_scholar", '"sleep loss" memory')],
        concepts=[("sleep loss", ["sleep*", "insomnia"]), ("memory", ["memor*"])],
    )
    assert version == 2 and _state(flow) == before
    assert [(q.database, q.by) for q in plan.queries] == [
        ("openalex", HUMAN),
        ("scopus", HUMAN),
        ("scopus", HUMAN),
        ("web_of_science", HUMAN),
    ]
    assert [c.name for c in plan.concepts] == ["sleep loss", "memory"]
    assert plan.by == HUMAN and plan.databases == ("google_scholar", "openalex")  # picks stay
    assert latest_help(flow.store)[0] == 2  # type: ignore[index]
    assert [e.data for e in _events(flow, EDITED)] == [{"version": 2, "from": 1}]


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        ({}, "no queries to change"),
        ({"queries": [("nowhere", "x", None, False)]}, "unknown database"),
        ({"queries": [("scopus", "  ", None, False)]}, "is empty"),
        ({"queries": [("scopus", "x", "TITLE-ABS-KEY(sleep*)", True)]}, "either added or"),
        ({"queries": [("scopus", "x", "not there", False)]}, "no such query on scopus"),
        ({"remove": [("arxiv", "nothing")]}, "no such query on arxiv"),
        ({"queries": [("scopus", "x" * 1001, None, True)]}, "the query for scopus"),
        ({"concepts": [("sleep", [])]}, "concepts"),
        (  # review of #972, R1-2: the first would be lost without a word
            {"queries": [("scopus", "A", None, False), ("scopus", "B", None, False)]},
            "scopus named twice without was or add",
        ),
    ],
)
def test_a_save_the_plan_refuses_writes_nothing(
    flow: ProjectFlow, edit: dict[str, Any], message: str
) -> None:
    from literate.core.queryplan import QueryPlanError
    from literate.stages.query_help import save_query_help

    _saved(flow)
    with pytest.raises(QueryPlanError, match=message):
        save_query_help(flow, 1, HUMAN, **edit)
    assert flow.store.list_versions(KIND) == [1]


def test_a_save_on_an_older_version_or_by_no_person_is_refused(flow: ProjectFlow) -> None:
    from literate.core.machine import ApprovalError
    from literate.stages.query_help import QueryHelpConflictError, save_query_help

    with pytest.raises(TransitionError, match="no query plan yet"):
        save_query_help(flow, 1, HUMAN, remove=[("scopus", "x")])
    _saved(flow)
    _saved(flow)
    with pytest.raises(QueryHelpConflictError, match="v2 is the latest"):
        save_query_help(flow, 1, HUMAN, remove=[("scopus", "TITLE-ABS-KEY(sleep*)")])
    with pytest.raises(ApprovalError):
        save_query_help(flow, 2, "agent", remove=[("scopus", "TITLE-ABS-KEY(sleep*)")])
    assert flow.store.list_versions(KIND) == [1, 2]


def test_an_add_then_an_unmarked_query_reads_the_saved_plan(flow: ProjectFlow) -> None:
    """Review of #972, R1-2: an unmarked query replaces the database's one query as saved, even
    after an added one in the same save, as gather.search's plan edit reads it."""
    from literate.stages.query_help import save_query_help

    _saved(flow)  # Scopus has one query, the person's
    _, plan = save_query_help(
        flow,
        1,
        HUMAN,
        queries=[("scopus", "TITLE(sleep)", None, True), ("scopus", "ABS(sleep)", None, False)],
    )
    assert sorted(q.query for q in plan.queries if q.database == "scopus") == [
        "ABS(sleep)",
        "TITLE(sleep)",
    ]


def test_a_person_records_what_each_query_returned_and_a_redraft_keeps_it(
    flow: ProjectFlow,
) -> None:
    """#1047: the person runs the agent's Google Scholar query on its site and records 340
    records on 2027-01-02. The result is saved as the next version with who recorded it, and the
    agent's next draft keeps that query as it is: it is a search that was run."""
    from datetime import date

    from literate.stages.query_help import EDITED, save_query_help

    _saved(flow)
    scholar = '"sleep loss" memory'
    version, plan = save_query_help(
        flow, 1, HUMAN, results=[("google_scholar", scholar, 340, date(2027, 1, 2))]
    )
    assert version == 2
    ran = next(q for q in plan.queries if q.database == "google_scholar")
    assert (ran.retrieved, ran.searched_on, ran.recorded_by, ran.by) == (
        340,
        date(2027, 1, 2),
        HUMAN,
        None,  # still the agent's query: only its result is the person's
    )
    assert _events(flow, EDITED)[-1].data == {"version": 2, "from": 1}
    assert latest_help(flow.store)[1] == plan  # type: ignore[index]

    tracker = CostTracker(flow.store, budget_usd=5)
    wos_only = _output(queries=[_output()["queries"][0]])
    runtime = FakeRuntime([FakeTurn.final(wos_only)], tracker)
    assert run_query_help(flow, runtime, tracker, ["web_of_science"]).ok
    redrafted = latest_help(flow.store)[1]  # type: ignore[index]
    kept = [q for q in redrafted.queries if q.database == "google_scholar"]
    assert [(q.query, q.retrieved) for q in kept] == [(scholar, 340)]


def test_a_result_is_cleared_and_a_bad_one_is_refused(flow: ProjectFlow) -> None:
    from literate.stages.query_help import save_query_help

    _saved(flow)
    scholar = '"sleep loss" memory'
    save_query_help(flow, 1, HUMAN, results=[("google_scholar", scholar, 12, None)])
    _, cleared = save_query_help(flow, 2, HUMAN, results=[("google_scholar", scholar, None, None)])
    ran = next(q for q in cleared.queries if q.database == "google_scholar")
    assert (ran.retrieved, ran.recorded_by) == (None, None)
    with pytest.raises(QueryPlanError, match="no such query on scopus"):
        save_query_help(flow, 3, HUMAN, results=[("scopus", "not in the plan", 5, None)])
    with pytest.raises(QueryPlanError, match="google_scholar"):
        save_query_help(flow, 3, HUMAN, results=[("google_scholar", scholar, -1, None)])
    assert latest_help(flow.store)[0] == 3  # type: ignore[index]  # nothing written


def test_a_date_needs_a_count_may_not_be_in_the_future_and_a_changed_query_drops_its_result(
    flow: ProjectFlow,
) -> None:
    """#1048 R1-4, R1-5, R1-8."""
    from datetime import date, timedelta

    from literate.stages.query_help import save_query_help

    _saved(flow)
    scholar = '"sleep loss" memory'
    with pytest.raises(QueryPlanError, match="records retrieved with the date"):
        save_query_help(flow, 1, HUMAN, results=[("google_scholar", scholar, None, date.today())])
    later = date.today() + timedelta(days=5)
    with pytest.raises(QueryPlanError, match="in the future"):
        save_query_help(flow, 1, HUMAN, results=[("google_scholar", scholar, 9, later)])
    save_query_help(flow, 1, HUMAN, results=[("google_scholar", scholar, 9, date.today())])
    _, changed = save_query_help(
        flow, 2, HUMAN, queries=[("google_scholar", '"sleep loss" recall', scholar, False)]
    )
    now = next(q for q in changed.queries if q.database == "google_scholar")
    assert (now.query, now.retrieved, now.searched_on) == ('"sleep loss" recall', None, None)
