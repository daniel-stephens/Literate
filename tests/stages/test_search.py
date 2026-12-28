"""The query agent with the fake runtime and replayed connectors (issue H2-4b): happy path, checks
and seed recall, send-back, tool error, invalid output, runtime failures and budget."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx2
import pytest

from literate.connectors.arxiv import ArxivConnector
from literate.connectors.base import Connector, ConnectorUnavailableError
from literate.connectors.openalex import OpenAlexConnector
from literate.core.flow import QUERIES_APPROVED, ProjectFlow, full_runs, queries_approval
from literate.core.machine import ApprovalError, TransitionError
from literate.core.models import PaperRecord, SearchRun
from literate.core.protocol import Criterion, Protocol, Question, protocol_to_yaml
from literate.core.queryplan import QUERY_AGENT_OUTPUT_SCHEMA, QueryPlanError, plan_from_yaml
from literate.runtime.base import AgentResult, AgentTask, ToolCall, ToolExecutor, check_submission
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate.stages.base import AGENT_RUN, NOTES_HEADING
from literate.stages.search import (
    AGENT_ID,
    CHECK_LIMIT,
    FULL_LIMIT,
    PLAN_EDITED,
    coverage_rules,
    edit_query_plan,
    run_query_agent,
    run_searches,
)
from literate.tools.search_tools import run_search

HUMAN = "dana"
FIXTURES = Path(__file__).parents[1] / "connectors" / "fixtures"
ANSWERS = {
    "openalex": (FIXTURES / "openalex_search.json").read_text(encoding="utf-8"),
    "arxiv": (FIXTURES / "arxiv_search.xml").read_text(encoding="utf-8"),
}
SEEDS = [
    # in the OpenAlex answer under 10.48550/arxiv.2501.15089: found by DOI, whatever the case
    PaperRecord(id="p-doi", title="Something else entirely", doi="10.48550/ARXIV.2501.15089"),
    # the first arXiv entry, without a DOI: found by its normalised title
    PaperRecord(id="p-title", title="PERK - long-context reasoning as test-time learning!"),
    PaperRecord(id="p-missed", title="A paper no query finds", doi="10.9/none"),
]


class Provider:
    """OpenAlex and arXiv replay their recorded answers; every other database is unavailable."""

    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []

    def __call__(self, name: str) -> Connector:
        if name not in ANSWERS:
            raise ConnectorUnavailableError(f"{name.upper()}_API_KEY is not set")

        def handler(request: httpx2.Request) -> httpx2.Response:
            self.requests.append(request)
            return httpx2.Response(200, text=ANSWERS[name])

        transport = httpx2.MockTransport(handler)
        if name == "openalex":
            return OpenAlexConnector(transport=transport)
        return ArxivConnector(transport=transport)


def _output(**changes: Any) -> dict[str, Any]:
    output: dict[str, Any] = {
        "concepts": [
            {"name": "large language models", "terms": ["large language model", "LLM"]},
            {"name": "long-context reasoning", "terms": ["long context", "multi-step reasoning"]},
        ],
        "queries": [
            {
                "database": "openalex",
                "query": '("large language model" OR LLM) AND "long context"',
                "rationale": "Full-text search across fields.",
            },
            {
                "database": "arxiv",
                "query": 'all:"long context" AND all:reasoning',
                "rationale": "Preprints dominate this field.",
            },
        ],
        "notes": "PubMed left out: little clinical work on this question.",
    }
    output.update(changes)
    return output


def _protocol() -> Protocol:
    return Protocol(
        review_question="How are LLMs evaluated on long-document reasoning?",
        questions=(Question(id="Q1", text="Which benchmark is used?"),),
        inclusion=(Criterion(id="I1", text="Evaluates an LLM"),),
    )


def _to_gather_search(flow: ProjectFlow, seeds: list[PaperRecord]) -> None:
    flow.approve("project", by=HUMAN)
    flow.start_drafting("scoping", by="scoping-agent")
    flow.store.write_version("protocol", protocol_to_yaml(_protocol()))
    flow.submit("scoping", by="scoping-agent")
    flow.approve("scoping", by=HUMAN)
    flow.start_drafting("gather.upload", by=HUMAN)
    for seed in seeds:
        flow.store.write_paper(seed)
    flow.submit("gather.upload", by=HUMAN)
    flow.approve("gather.upload", by=HUMAN)


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    _to_gather_search(flow, SEEDS)
    return flow


@pytest.fixture
def tracker(flow: ProjectFlow) -> CostTracker:
    return CostTracker(flow.store, budget_usd=5.0)


def _run(
    flow: ProjectFlow, tracker: CostTracker, *turns: FakeTurn, **kw: Any
) -> tuple[Any, FakeRuntime, Provider]:
    runtime = FakeRuntime(list(turns), tracker)
    provider = kw.pop("provider", Provider())
    return run_query_agent(flow, runtime, tracker, provider=provider, **kw), runtime, provider


def _events(flow: ProjectFlow, kind: str) -> list[Any]:
    return [e for e in flow.store.read("events") if e.kind == kind]


# ---- happy path ----------------------------------------------------------------------------------


def test_happy_path_writes_a_checked_plan_and_submits(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    outcome, runtime, provider = _run(flow, tracker, FakeTurn.final(_output()))
    assert outcome.ok and outcome.plan_version == 1 and outcome.stop_reason == "completed"
    assert flow.machine.current_checkpoint == "gather.search"
    assert flow.machine.status == "awaiting_review"
    latest = flow.store.read_latest("query_plan")
    assert latest is not None and latest[0] == 1
    plan = plan_from_yaml(latest[1])
    assert plan.protocol_version == 1 and plan.concepts[0].name == "large language models"
    openalex, arxiv = plan.queries
    assert openalex.check is not None and arxiv.check is not None
    assert openalex.check.status == "ok" and openalex.check.total == 287135
    assert arxiv.check.status == "ok" and arxiv.check.total == 982
    assert openalex.check.found_seeds == ("p-doi",)
    assert arxiv.check.found_seeds == ("p-title",)
    assert openalex.check.missed_seeds == ("p-missed", "p-title")  # library order (by id)
    assert plan.seeds == ("p-doi", "p-missed", "p-title")
    assert plan.recall == pytest.approx(2 / 3) and plan.missed_seeds == ("p-missed",)
    # each planned query was run once by code with the check limit, as a logged pilot
    assert [
        r.url.params.get("per-page") or r.url.params.get("max_results") for r in provider.requests
    ] == [
        str(CHECK_LIMIT),
        str(CHECK_LIMIT),
    ]
    runs = [flow.store.read_search_run(i) for i in flow.store.list_search_runs()]
    assert {r.run_id for r in runs} == {openalex.check.run_id, arxiv.check.run_id}
    assert all(r.kind == "pilot" and r.by == AGENT_ID and r.protocol_version == 1 for r in runs)
    (submit,) = [e for e in _events(flow, "stage.submit") if e.stage == "gather.search"]
    assert submit.by == AGENT_ID
    assert submit.data["summary"] == (
        "query plan v1: 2 queries (openalex 287135 hits, arxiv 982 hits); seed recall 2/3"
    )


def test_the_agent_sees_protocol_databases_and_seeds(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    _, runtime, _ = _run(flow, tracker, FakeTurn.final(_output()), request="favour recall")
    (task,) = runtime.tasks
    first = task.messages[0].content
    assert "favour recall" in first
    assert "The adopted protocol (v1)" in first and "Which benchmark is used?" in first
    assert "Databases available: arxiv, openalex" in first
    assert "Truncation in each:\n- arxiv: takes a trailing * (predict*)\n" in first
    assert "- openalex: no *: a query with one is refused." in first
    assert "Each query: at most 1000 characters." in first
    assert "- scopus: SCOPUS_API_KEY is not set" in first
    assert "PERK - long-context reasoning as test-time learning!" in first
    assert "(doi 10.48550/ARXIV.2501.15089)" in first
    assert [t.name for t in task.tools] == ["read_brief", "read_protocol", "search_database"]
    assert "# Project brief" in task.system


def test_agent_pilots_are_logged_too(flow: ProjectFlow, tracker: CostTracker) -> None:
    pilot = ToolCall(
        id="c1", name="search_database", arguments={"database": "openalex", "query": "LLM"}
    )
    outcome, _, _ = _run(flow, tracker, FakeTurn.calls(pilot), FakeTurn.final(_output()))
    assert outcome.ok
    (tool_event,) = _events(flow, "tool.call")
    assert tool_event.by == AGENT_ID and tool_event.data["ok"] is True
    assert len(flow.store.list_search_runs()) == 3  # the agent's pilot and the two checks


def test_a_query_for_an_unavailable_database_is_checked_as_skipped(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    scopus_query = {"database": "scopus", "query": "TITLE-ABS-KEY(llm)", "rationale": "Broad."}
    queries = [*_output()["queries"], scopus_query]
    outcome, _, _ = _run(flow, tracker, FakeTurn.final(_output(queries=queries)))
    assert outcome.ok
    plan = plan_from_yaml(flow.store.read_latest("query_plan")[1])  # type: ignore[index]
    (scopus,) = [q for q in plan.queries if q.database == "scopus"]
    assert scopus.check is not None and scopus.check.status == "skipped"
    assert scopus.check.reason == "SCOPUS_API_KEY is not set"


def test_a_plan_must_have_a_query_for_every_available_database(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    only_openalex = _output(queries=_output()["queries"][:1])
    problem = check_submission(
        only_openalex, QUERY_AGENT_OUTPUT_SCHEMA, coverage_rules(["openalex", "arxiv"])
    )
    assert problem is not None and "queries: has no query for arxiv" in problem
    assert check_submission(_output(), QUERY_AGENT_OUTPUT_SCHEMA, coverage_rules(["arxiv"])) is None
    assert coverage_rules([]) is None
    # in a run: rejected, then corrected
    outcome, _, _ = _run(flow, tracker, FakeTurn.final(only_openalex), FakeTurn.final(_output()))
    assert outcome.ok
    plan = plan_from_yaml(flow.store.read_latest("query_plan")[1])  # type: ignore[index]
    assert {q.database for q in plan.queries} == {"openalex", "arxiv"}


def test_a_plan_that_never_covers_every_database_fails(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "cover", "Cover", "scoping")
    _to_gather_search(flow, SEEDS)
    tracker = CostTracker(flow.store, budget_usd=5.0)
    only_openalex = _output(queries=_output()["queries"][:1])
    outcome, _, _ = _run(flow, tracker, FakeTurn.final(only_openalex))
    assert not outcome.ok and outcome.reason is not None
    assert "has no query for arxiv" in outcome.reason
    assert flow.store.read_latest("query_plan") is None


def test_no_seed_papers(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "empty", "Empty", "scoping")
    _to_gather_search(flow, [])
    tracker = CostTracker(flow.store, budget_usd=5.0)
    outcome, runtime, _ = _run(flow, tracker, FakeTurn.final(_output()))
    assert outcome.ok
    plan = plan_from_yaml(flow.store.read_latest("query_plan")[1])  # type: ignore[index]
    assert plan.seeds == () and plan.recall is None and plan.missed_seeds == ()
    assert "no seed papers in the library" in runtime.tasks[0].messages[0].content
    assert _events(flow, "stage.submit")[-1].data["summary"].endswith("; no seed papers")


# ---- send-back and resume ------------------------------------------------------------------------


def test_sent_back_path(flow: ProjectFlow, tracker: CostTracker) -> None:
    assert _run(flow, tracker, FakeTurn.final(_output()))[0].ok
    flow.send_back("gather.search", "add PubMed with MeSH terms", by=HUMAN)
    queries = [
        *_output()["queries"],
        {"database": "pubmed", "query": "llm[tiab]", "rationale": "Clinical angle."},
    ]
    outcome, runtime, _ = _run(flow, tracker, FakeTurn.final(_output(queries=queries)))
    assert outcome.ok and outcome.plan_version == 2
    (task,) = runtime.tasks
    assert NOTES_HEADING in task.system and "add PubMed with MeSH terms" in task.system
    first = task.messages[0].content
    assert "The latest plan (v1)" in first  # the agent can see what it is asked to revise
    assert "The person added or edited" not in first  # nothing in v1 is the person's
    assert '("large language model" OR LLM) AND "long context"' in first
    assert "total: 287135" in first and "found_seeds:" in first and "- p-doi" in first
    plan = plan_from_yaml(flow.store.read_latest("query_plan")[1])  # type: ignore[index]
    assert [q.database for q in plan.queries] == ["openalex", "arxiv", "pubmed"]
    assert flow.machine.status == "awaiting_review"


def test_resumes_a_crashed_draft(flow: ProjectFlow, tracker: CostTracker) -> None:
    flow.start_drafting("gather.search", by=AGENT_ID)  # a run that died before submitting
    outcome, _, _ = _run(flow, tracker, FakeTurn.final(_output()))
    assert outcome.ok and flow.machine.status == "awaiting_review"


# ---- failures ------------------------------------------------------------------------------------


def test_tool_error_is_returned_to_the_agent(flow: ProjectFlow, tracker: CostTracker) -> None:
    bad = ToolCall(id="c1", name="search_database", arguments={"database": "google", "query": "x"})
    outcome, _, _ = _run(flow, tracker, FakeTurn.calls(bad), FakeTurn.final(_output()))
    assert outcome.ok
    (tool_event,) = _events(flow, "tool.call")
    assert tool_event.data["ok"] is False and "database" in tool_event.data["error"]
    assert len(flow.store.list_search_runs()) == 2  # only the checks


@pytest.mark.parametrize(
    ("turns", "stop_reason", "reason", "run_stop"),
    [
        ([FakeTurn.final({"concepts": []})], "invalid_output", "invalid_output", "invalid_output"),
        (  # a repeated database is sent back by the rules (#595); here it is never corrected
            [FakeTurn.final(_output(queries=[_output()["queries"][0], *_output()["queries"]]))],
            "invalid_output",
            "has more than one query for openalex; give one query per database",
            "invalid_output",
        ),
        ([FakeTurn.failure("HTTP 500 from the API")], "error", "HTTP 500", "error"),
        (
            [FakeTurn.calls(ToolCall(id=f"c{n}", name="read_brief")) for n in range(3)],
            "max_turns",
            "max_turns",
            "max_turns",
        ),
        ([FakeTurn.final(_output())], "budget", "budget", "budget"),
    ],
)
def test_failures_fail_the_checkpoint(
    flow: ProjectFlow,
    tracker: CostTracker,
    turns: list[FakeTurn],
    stop_reason: str,
    reason: str,
    run_stop: str,
) -> None:
    model = "fake-1"
    if stop_reason == "budget":  # a priced model and a budget smaller than one call
        tracker, model = CostTracker(flow.store, budget_usd=0.001), "gpt-4o"
    provider = Provider()
    outcome = run_query_agent(
        flow, FakeRuntime(turns, tracker, model=model), tracker, provider=provider, max_turns=2
    )
    assert not outcome.ok and outcome.stop_reason == stop_reason
    assert outcome.reason is not None and reason in outcome.reason
    assert flow.machine.status == "failed"
    fail = _events(flow, "stage.fail")[-1]
    assert fail.by == AGENT_ID and reason in fail.data["reason"]
    assert flow.store.read_latest("query_plan") is None
    assert flow.store.list_search_runs() == [] and provider.requests == []  # nothing checked
    assert _events(flow, AGENT_RUN)[-1].data["stop_reason"] == run_stop
    # a failed checkpoint can be drafted again
    again = CostTracker(flow.store, budget_usd=5.0)
    assert _run(flow, again, FakeTurn.final(_output()))[0].ok


class _Exploding:
    """Raises from inside the runtime: an adapter bug."""

    name = "boom"

    def run(self, task: AgentTask, tools: ToolExecutor) -> AgentResult:
        raise RuntimeError("adapter bug")


def test_runtime_exception_fails_the_checkpoint(flow: ProjectFlow, tracker: CostTracker) -> None:
    outcome = run_query_agent(flow, _Exploding(), tracker, provider=Provider())
    assert not outcome.ok and outcome.reason == "error: runtime raised RuntimeError: adapter bug"
    assert flow.machine.status == "failed"
    (run,) = _events(flow, AGENT_RUN)
    assert run.data["usage_known"] is False


def test_wrong_checkpoint_status_or_no_protocol(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "early", "Early", "scoping")
    tracker = CostTracker(flow.store, budget_usd=5.0)
    with pytest.raises(TransitionError, match="not 'gather.search'"):
        _run(flow, tracker, FakeTurn.final(_output()))
    _to_gather_search(flow, [])
    flow.store.update_meta(protocol_version=0)  # as if scoping had adopted nothing
    with pytest.raises(TransitionError, match="no adopted protocol"):
        _run(flow, tracker, FakeTurn.final(_output()))
    assert flow.machine.status == "not_started"


def test_refused_while_awaiting_review(flow: ProjectFlow, tracker: CostTracker) -> None:
    assert _run(flow, tracker, FakeTurn.final(_output()))[0].ok
    with pytest.raises(TransitionError):
        _run(flow, tracker, FakeTurn.final(_output()))
    assert flow.store.list_versions("query_plan") == [1]


# ---- PR #63 round 1 ------------------------------------------------------------------------------


def test_a_broken_factory_makes_the_database_unavailable(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    class Broken(Provider):
        def __call__(self, name: str) -> Connector:
            if name == "crossref":
                raise RuntimeError("factory bug")
            return super().__call__(name)

    outcome, runtime, _ = _run(flow, tracker, FakeTurn.final(_output()), provider=Broken())
    assert outcome.ok
    assert (
        "- crossref: unexpected RuntimeError: factory bug" in runtime.tasks[0].messages[0].content
    )


def test_a_failure_after_the_agent_fails_the_checkpoint(
    flow: ProjectFlow, tracker: CostTracker, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full_disk(*args: Any, **kwargs: Any) -> int:
        raise OSError("no space left on device")

    monkeypatch.setattr(flow.store, "write_version", full_disk)
    outcome, _, _ = _run(flow, tracker, FakeTurn.final(_output()))
    assert not outcome.ok and outcome.stop_reason == "error"
    assert outcome.reason is not None and "no space left on device" in outcome.reason
    assert flow.machine.status == "failed"
    assert "no space left" in _events(flow, "stage.fail")[-1].data["reason"]
    assert _events(flow, AGENT_RUN)[-1].data["stop_reason"] == "completed"  # the run is recorded


# ---- approving the queries and running them (H2-4c) ---------------------------------------------


def _planned(flow: ProjectFlow, tracker: CostTracker, **changes: Any) -> None:
    assert _run(flow, tracker, FakeTurn.final(_output(**changes)))[0].ok


def test_approve_queries_reopens_with_the_plan_version(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    _planned(flow, tracker)
    assert flow.approve_queries(by=HUMAN) == 1
    assert flow.machine.current_checkpoint == "gather.search"
    assert flow.machine.status == "drafting"
    reopen = _events(flow, "stage.reopen")[-1]
    assert reopen.by == HUMAN and reopen.data[QUERIES_APPROVED] == 1
    assert queries_approval(flow.store) == (1, HUMAN)
    assert flow.machine.send_back_notes("gather.search") == []  # not the agent's context


def test_approve_queries_is_refused_otherwise(flow: ProjectFlow, tracker: CostTracker) -> None:
    with pytest.raises(TransitionError, match="awaits review"):
        flow.approve_queries(by=HUMAN)  # nothing drafted yet
    flow.start_drafting("gather.search", by=HUMAN)
    flow.submit("gather.search", by=HUMAN)  # submitted without a plan
    with pytest.raises(TransitionError, match="no query plan"):
        flow.approve_queries(by=HUMAN)
    flow.send_back("gather.search", "draft a plan", by=HUMAN)
    _planned(flow, tracker)
    with pytest.raises(ApprovalError):
        flow.approve_queries(by="agent")
    before = len(flow.store.read("events"))
    flow.approve_queries(by=HUMAN)
    run_searches(flow, Provider())
    with pytest.raises(TransitionError, match="already approved"):
        flow.approve_queries(by=HUMAN)  # the results await review now
    assert len(flow.store.read("events")) > before
    assert flow.machine.status == "awaiting_review"


def test_run_searches_runs_each_query_once_and_submits(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    _planned(flow, tracker)
    flow.approve_queries(by=HUMAN)
    provider = Provider()
    results = run_searches(flow, provider)
    assert results.plan_version == 1
    assert [r.database for r in results.runs] == ["openalex", "arxiv"]
    openalex, arxiv = results.runs
    assert openalex.kind == "full" and openalex.plan_version == 1 and openalex.by == HUMAN
    assert openalex.status == "ok" and openalex.total == 287135 and openalex.hits == 3
    assert [r.id for r in openalex.records] == openalex.raw_ids and openalex.records[0].title
    assert arxiv.total == 982 and len(arxiv.records) == 3
    assert [
        r.url.params.get("per-page") or r.url.params.get("max_results") for r in provider.requests
    ] == [
        str(FULL_LIMIT),
        str(FULL_LIMIT),
    ]
    stored = flow.store.read_search_run(openalex.run_id)
    assert stored.records == openalex.records  # the raw results are in the log
    assert results.summary == (  # the two seed papers are duplicates
        "results of plan v1: 6 records (openalex 3 of 287135, arxiv 3 of 982); "
        "4 new after removing 2 duplicates"
    )
    assert flow.machine.status == "awaiting_review"
    submit = _events(flow, "stage.submit")[-1]
    assert submit.by == HUMAN and submit.data["summary"] == results.summary
    # approving the checkpoint now approves the results and moves on
    flow.approve("gather.search", by=HUMAN)
    assert flow.machine.current_checkpoint == "gather.snowball"


class _ArxivOnly(Provider):
    """Only arXiv can run, so a plan of arXiv (and an unavailable database) covers it."""

    def __call__(self, name: str) -> Connector:
        if name == "openalex":
            raise ConnectorUnavailableError("turned off for this review")
        return super().__call__(name)


def test_unavailable_databases_are_recorded_runs(flow: ProjectFlow, tracker: CostTracker) -> None:
    queries = [
        {"database": "scopus", "query": "TITLE-ABS-KEY(llm)", "rationale": "Broad."},
        {"database": "arxiv", "query": "all:llm", "rationale": "Preprints."},
    ]
    planned = _run(flow, tracker, FakeTurn.final(_output(queries=queries)), provider=_ArxivOnly())
    assert planned[0].ok
    flow.approve_queries(by=HUMAN)
    results = run_searches(flow, Provider())
    scopus, _ = results.runs
    assert scopus.status == "skipped" and scopus.reason == "SCOPUS_API_KEY is not set"
    assert results.summary == (
        "results of plan v1: 3 records (scopus skipped, arxiv 3 of 982); "
        "2 new after removing 1 duplicates"
    )


def test_run_searches_resumes_after_a_crash(flow: ProjectFlow, tracker: CostTracker) -> None:
    _planned(flow, tracker)
    flow.approve_queries(by=HUMAN)
    run_search(  # the openalex query ran before the process died
        flow.store,
        Provider(),
        "openalex",
        _output()["queries"][0]["query"],  # a run belongs to its query (database and text)
        FULL_LIMIT,
        protocol_version=1,
        by=HUMAN,
        kind="full",
        plan_version=1,
    )
    provider = Provider()
    results = run_searches(flow, provider)
    assert len(provider.requests) == 1 and provider.requests[0].url.host == "export.arxiv.org"
    assert [r.database for r in results.runs] == ["openalex", "arxiv"]
    assert len(full_runs(flow.store, 1)) == 2


def test_run_searches_is_refused_without_an_approved_plan(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    with pytest.raises(TransitionError, match="drafting"):
        run_searches(flow, Provider())  # not_started
    flow.start_drafting("gather.search", by=AGENT_ID)
    with pytest.raises(TransitionError, match="not approved"):
        run_searches(flow, Provider())
    _planned(flow, tracker)
    with pytest.raises(TransitionError, match="drafting"):
        run_searches(flow, Provider())  # the plan awaits review
    assert full_runs(flow.store, 1) == []


def test_the_checkpoint_approves_results_not_plans(flow: ProjectFlow, tracker: CostTracker) -> None:
    _planned(flow, tracker)
    with pytest.raises(TransitionError, match="approve the queries first"):
        flow.approve("gather.search", by=HUMAN)
    flow.approve_queries(by=HUMAN)
    flow.submit("gather.search", by=HUMAN)  # submitted without running the queries
    with pytest.raises(TransitionError, match="have not run yet"):
        flow.approve("gather.search", by=HUMAN)
    assert flow.machine.current_checkpoint == "gather.search"


def test_sending_back_results_starts_a_new_plan(flow: ProjectFlow, tracker: CostTracker) -> None:
    _planned(flow, tracker)
    flow.approve_queries(by=HUMAN)
    run_searches(flow, Provider())
    flow.send_back("gather.search", "too many preprints; add PubMed", by=HUMAN)
    pubmed = {"database": "pubmed", "query": "llm[tiab]", "rationale": "Clinical."}
    queries = [*_output()["queries"], pubmed]
    outcome, runtime, _ = _run(flow, tracker, FakeTurn.final(_output(queries=queries)))
    assert outcome.ok and outcome.plan_version == 2
    assert "too many preprints" in runtime.tasks[0].system
    with pytest.raises(TransitionError, match="approve the queries first"):
        flow.approve("gather.search", by=HUMAN)  # plan v2 has not been approved
    assert flow.approve_queries(by=HUMAN) == 2


# ---- PR #65 round 1 ------------------------------------------------------------------------------


def test_a_send_back_voids_the_queries_approval(flow: ProjectFlow, tracker: CostTracker) -> None:
    _planned(flow, tracker)
    flow.approve_queries(by=HUMAN)
    run_searches(flow, Provider())
    flow.send_back("gather.search", "add PubMed", by=HUMAN)
    assert queries_approval(flow.store) is None
    # the query agent starts drafting plan v2 and the process dies before writing it
    flow.start_drafting("gather.search", by=AGENT_ID)
    with pytest.raises(TransitionError, match="not approved"):
        run_searches(flow, Provider())  # the rejected v1 results are not resubmitted
    assert flow.machine.status == "drafting"
    with pytest.raises(TransitionError):
        flow.approve("gather.search", by=HUMAN)


class _Flaky(Provider):
    """arXiv answers 404 (not retried, so no backoff) until ``healthy`` is set."""

    healthy = False

    def __call__(self, name: str) -> Connector:
        if name == "arxiv" and not self.healthy:
            return ArxivConnector(
                transport=httpx2.MockTransport(lambda r: httpx2.Response(404)),
            )
        return super().__call__(name)


def test_failed_runs_are_recorded_and_retried_on_resume(
    flow: ProjectFlow, tracker: CostTracker, monkeypatch: pytest.MonkeyPatch
) -> None:
    _planned(flow, tracker)
    flow.approve_queries(by=HUMAN)
    real_submit = flow.submit

    def broken_submit(*args: Any, **kwargs: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(flow, "submit", broken_submit)
    provider = _Flaky()
    with pytest.raises(OSError, match="disk full"):
        run_searches(flow, provider)
    assert flow.machine.status == "failed"
    assert "disk full" in _events(flow, "stage.fail")[-1].data["reason"]
    failed = [r for r in full_runs(flow.store, 1) if r.database == "arxiv"]
    assert [r.status for r in failed] == ["failed"] and "HTTP 404" in (failed[0].reason or "")
    # the disk is fixed and arXiv is back: resume
    monkeypatch.setattr(flow, "submit", real_submit)
    provider.healthy = True
    provider.requests.clear()
    results = run_searches(flow, provider)
    assert [r.url.host for r in provider.requests] == ["export.arxiv.org"]  # openalex stood
    assert [(r.database, r.status) for r in results.runs] == [("openalex", "ok"), ("arxiv", "ok")]
    assert flow.machine.status == "awaiting_review"


# ---- merging approved results and PRISMA identification (H2-5) ----------------------------------


def _approved_results(flow: ProjectFlow, tracker: CostTracker) -> None:
    _planned(flow, tracker)
    flow.approve_queries(by=HUMAN)
    run_searches(flow, Provider())
    flow.approve("gather.search", by=HUMAN)


def test_approving_results_merges_them_into_the_library_once(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    from literate.core.flow import PAPERS_MERGED

    before = set(flow.store.list_papers())
    _approved_results(flow, tracker)
    papers = set(flow.store.list_papers())
    added = papers - before
    assert len(added) == 4  # six records, two of them the seed papers
    assert "openalex-W4406880071" not in added  # merged into the seed p-doi
    seed = flow.store.read_paper("p-doi")
    assert seed.external_ids["openalex"] == "W4406880071"  # enriched, same id
    assert seed.title == "Something else entirely" and seed.source == "upload"
    (merged,) = _events(flow, PAPERS_MERGED)
    assert merged.by == HUMAN and merged.stage == "gather.search"
    assert merged.data["plan_version"] == 1 and merged.data["identified"] == 6
    assert merged.data["duplicates"] == 2 and merged.data["added"] == 4
    assert merged.data["enriched"] == 2
    assert ["openalex-W4406880071", "p-doi"] in merged.data["merges"]
    assert flow.machine.current_checkpoint == "gather.snowball"
    # the merge is idempotent: running it again (a retry) adds nothing
    flow._merge_results(1, HUMAN)
    assert set(flow.store.list_papers()) == papers
    assert _events(flow, PAPERS_MERGED)[-1].data["added"] == 0


def test_unapproved_records_never_enter_the_library(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    before = set(flow.store.list_papers())
    _planned(flow, tracker)  # pilot checks ran
    flow.approve_queries(by=HUMAN)
    run_searches(flow, Provider())  # full runs exist
    flow.send_back("gather.search", "start again", by=HUMAN)  # results rejected
    assert set(flow.store.list_papers()) == before


def test_a_failed_merge_is_recorded_and_the_approval_stands(
    flow: ProjectFlow, tracker: CostTracker, monkeypatch: pytest.MonkeyPatch
) -> None:
    from literate.core.flow import PAPERS_FAILED

    _planned(flow, tracker)
    flow.approve_queries(by=HUMAN)
    run_searches(flow, Provider())

    def full_disk(record: PaperRecord) -> None:
        raise OSError("no space left on device")

    monkeypatch.setattr(flow.store, "write_paper", full_disk)
    flow.approve("gather.search", by=HUMAN)
    assert flow.machine.current_checkpoint == "gather.snowball"
    (failed,) = _events(flow, PAPERS_FAILED)
    assert failed.data["plan_version"] == 1 and "no space left" in failed.data["error"]


def test_identification_counts_come_from_the_log(flow: ProjectFlow, tracker: CostTracker) -> None:
    from literate.core.prisma import identification

    assert identification(flow.store).databases == ()  # nothing approved yet
    _approved_results(flow, tracker)
    counts = identification(flow.store)
    assert [(d.database, d.records, d.total, d.status) for d in counts.databases] == [
        ("openalex", 3, 287135, "ok"),
        ("arxiv", 3, 982, "ok"),
    ]
    assert counts.records_from_databases == 6
    assert counts.records_from_uploads == 0  # the fixture's seeds were written, not uploaded
    assert counts.duplicates_removed == 2
    assert counts.records_after_duplicates_removed == 4


def test_ingest_event_name_matches() -> None:
    from literate.core import prisma
    from literate.ingest import ingest

    assert prisma.INGEST_DONE == ingest.INGEST_DONE


# ---- PR #68 round 1 ------------------------------------------------------------------------------


def test_a_repeated_merge_does_not_change_the_counts(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    from literate.core.prisma import identification

    _approved_results(flow, tracker)
    first = identification(flow.store)
    flow._merge_results(1, HUMAN)  # a retry: every record is now a duplicate
    assert identification(flow.store) == first


def test_counts_add_up_with_an_upload_a_search_also_found(tmp_path: Path) -> None:
    from literate.core.models import Event
    from literate.core.prisma import identification

    flow = ProjectFlow.create(tmp_path, "up", "Up", "scoping")
    upload = PaperRecord(
        id="p-upload", title="Uploaded copy", doi="10.48550/arxiv.2501.15089", source="upload"
    )
    _to_gather_search(flow, [upload])
    flow.store.append(  # what ingestion records for an uploaded PDF
        "events",
        Event(kind="ingest.done", stage="gather.upload", by=HUMAN, data={"paper_id": "p-upload"}),
    )
    tracker = CostTracker(flow.store, budget_usd=5.0)
    _approved_results(flow, tracker)
    counts = identification(flow.store)
    assert counts.records_from_databases == 6 and counts.records_from_uploads == 1
    assert counts.duplicates_removed == 1  # the OpenAlex record of the uploaded paper
    after = counts.records_from_databases + counts.records_from_uploads - counts.duplicates_removed
    assert counts.records_after_duplicates_removed == after == 6
    assert len(flow.store.list_papers()) == 6


def test_a_partly_written_failed_merge_retries_to_clean_counts(
    flow: ProjectFlow, tracker: CostTracker, monkeypatch: pytest.MonkeyPatch
) -> None:
    from literate.core.flow import PAPERS_FAILED
    from literate.core.prisma import identification

    before = set(flow.store.list_papers())
    _planned(flow, tracker)
    flow.approve_queries(by=HUMAN)
    run_searches(flow, Provider())
    real = flow.store.write_paper
    new_written: list[str] = []

    def fails_on_the_second_new_paper(record: PaperRecord) -> None:
        if record.id not in before:
            if new_written:
                raise OSError("no space left on device")
            new_written.append(record.id)
        real(record)

    monkeypatch.setattr(flow.store, "write_paper", fails_on_the_second_new_paper)
    flow.approve("gather.search", by=HUMAN)
    monkeypatch.undo()
    (failed,) = _events(flow, PAPERS_FAILED)
    assert failed.data["written"] == new_written and len(new_written) == 1
    assert flow.pending_merges() == [("plan_version", 1)]

    assert flow.retry_merges(by=HUMAN) == [("plan_version", 1, True)]
    assert flow.pending_merges() == []
    counts = identification(flow.store)
    # as a clean merge: the paper written first is not a duplicate
    assert counts.duplicates_removed == 2
    assert counts.records_after_duplicates_removed == counts.records_from_databases - 2
    assert len(set(flow.store.list_papers()) - before) == 4
    assert flow.retry_merges(by=HUMAN) == []  # nothing left to retry


def test_a_failed_retry_stays_pending(
    flow: ProjectFlow, tracker: CostTracker, monkeypatch: pytest.MonkeyPatch
) -> None:
    _planned(flow, tracker)
    flow.approve_queries(by=HUMAN)
    run_searches(flow, Provider())

    def full_disk(record: PaperRecord) -> None:
        raise OSError("no space left on device")

    monkeypatch.setattr(flow.store, "write_paper", full_disk)
    flow.approve("gather.search", by=HUMAN)
    assert flow.retry_merges(by=HUMAN) == [("plan_version", 1, False)]
    assert flow.pending_merges() == [("plan_version", 1)]


def test_a_retry_keeps_what_a_later_merge_added_to_a_written_paper(
    flow: ProjectFlow, tracker: CostTracker, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = set(flow.store.list_papers())
    _planned(flow, tracker)
    flow.approve_queries(by=HUMAN)
    run_searches(flow, Provider())
    real = flow.store.write_paper
    new_written: list[str] = []

    def fails_on_the_second_new_paper(record: PaperRecord) -> None:
        if record.id not in before:
            if new_written:
                raise OSError("no space left on device")
            new_written.append(record.id)
        real(record)

    monkeypatch.setattr(flow.store, "write_paper", fails_on_the_second_new_paper)
    flow.approve("gather.search", by=HUMAN)
    monkeypatch.undo()
    (paper_id,) = new_written
    later = flow.store.read_paper(paper_id).model_copy(
        update={"abstract": "added by a later merge", "external_ids": {"pmid": "123"}}
    )
    flow.store.write_paper(later)  # what a snowball merge before the retry could do
    assert flow.retry_merges(by=HUMAN) == [("plan_version", 1, True)]
    kept = flow.store.read_paper(paper_id)
    assert kept.abstract == "added by a later merge" and kept.external_ids.get("pmid") == "123"


def test_retry_merges_needs_a_person(flow: ProjectFlow) -> None:
    from literate.core.machine import ApprovalError

    with pytest.raises(ApprovalError):
        flow.retry_merges(by="search-agent")


# ---- the person edits the queries (H2-14a) -------------------------------------------------------


def test_the_person_edits_queries_and_they_are_checked_again(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    _planned(flow, tracker)
    before = set(flow.store.list_search_runs())
    provider = Provider()
    version = edit_query_plan(
        flow,
        {"arxiv": "ti:benchmark AND abs:reasoning", "pubmed": "benchmark[tiab]"},
        by=HUMAN,
        provider=provider,
    )
    assert version == 2 and flow.machine.status == "awaiting_review"
    plan = plan_from_yaml(flow.store.read_version("query_plan", 2))
    by_db = {q.database: q for q in plan.queries}
    assert by_db["openalex"].query == '("large language model" OR LLM) AND "long context"'
    assert by_db["openalex"].rationale == "Full-text search across fields."
    assert by_db["arxiv"].query == "ti:benchmark AND abs:reasoning"
    assert by_db["arxiv"].rationale == f"Edited by {HUMAN}."
    assert by_db["pubmed"].rationale == f"Added by {HUMAN}."
    assert by_db["pubmed"].check is not None and by_db["pubmed"].check.status == "skipped"
    assert all(q.check is not None for q in plan.queries)  # every query checked again
    new_runs = [flow.store.read_search_run(i) for i in set(flow.store.list_search_runs()) - before]
    assert len(new_runs) == 3 and {r.by for r in new_runs} == {HUMAN}
    (event,) = _events(flow, PLAN_EDITED)
    assert event.by == HUMAN
    assert event.data == {
        "version": 2,
        "from": 1,
        "databases": ["arxiv", "pubmed"],
        "edited": 1,
        "added": 1,
        "removed": 0,
        "concepts": False,
        "checked": True,
    }
    assert flow.approve_queries(by=HUMAN) == 2  # approving now approves the edited plan


VIEWS: list[dict[str, Any]] = [
    {
        "kind": "field",
        "name": "Cognitive science",
        "why": "Studies the same limits as working memory in people.",
        "terms": ["working memory", "discourse comprehension"],
    },
    {"kind": "opposing", "name": "Critiques of benchmarks", "why": "May not say 'reasoning'."},
]


def test_the_plan_keeps_the_perspectives_through_a_persons_edit(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    # H13-1a: what the agent says its queries miss is in the plan, and an edit does not drop it
    _planned(flow, tracker, perspectives=VIEWS)
    plan = plan_from_yaml(flow.store.read_version("query_plan", 1))
    assert [(v.kind, v.name) for v in plan.perspectives] == [
        ("field", "Cognitive science"),
        ("opposing", "Critiques of benchmarks"),
    ]
    edit_query_plan(flow, {"arxiv": "ti:benchmark"}, by=HUMAN, provider=Provider())
    edited = plan_from_yaml(flow.store.read_version("query_plan", 2))
    assert edited.perspectives == plan.perspectives


# ---- the person's own queries and keywords (H13-1b) ---------------------------------------------

OPENALEX = '("large language model" OR LLM) AND "long context"'
ARXIV = 'all:"long context" AND all:reasoning'


def test_a_second_query_on_a_database_is_checked_run_and_merged(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    from literate.core.flow import plan_runs
    from literate.stages.search import PlanChanges, QueryChange

    _planned(flow, tracker)
    own = QueryChange(database="arxiv", query="ti:benchmark AND abs:context")
    version = edit_query_plan(flow, PlanChanges(queries=(own,)), by=HUMAN, provider=Provider())
    plan = plan_from_yaml(flow.store.read_version("query_plan", version))
    # after its database's other query, saying who added it, and checked like the rest
    assert [(q.database, q.query) for q in plan.queries] == [
        ("openalex", OPENALEX),
        ("arxiv", ARXIV),
        ("arxiv", "ti:benchmark AND abs:context"),
    ]
    assert plan.queries[2].rationale == f"Added by {HUMAN}."
    assert all(q.check is not None and q.check.status == "ok" for q in plan.queries)
    event = _events(flow, PLAN_EDITED)[-1]
    assert (event.data["edited"], event.data["added"], event.data["removed"]) == (0, 1, 0)
    assert event.data["databases"] == ["arxiv"] and event.data["checked"] is True

    flow.approve_queries(by=HUMAN)
    results = run_searches(flow, Provider())
    assert [(r.database, r.query) for r in results.runs] == [
        ("openalex", OPENALEX),
        ("arxiv", ARXIV),
        ("arxiv", "ti:benchmark AND abs:context"),
    ]
    assert results.summary.count("arxiv ") == 2  # both arXiv queries are in the summary
    assert [r.run_id for r in plan_runs(flow.store, version)] == [r.run_id for r in results.runs]
    flow.approve("gather.search", by=HUMAN)  # the merge takes all three runs' records
    from literate.core.flow import PAPERS_MERGED

    (merged,) = _events(flow, PAPERS_MERGED)
    assert merged.data["identified"] == sum(len(r.records) for r in results.runs)
    assert len(results.runs[2].records) > 0  # the second arXiv query's records are among them


def test_resuming_runs_only_the_query_whose_run_failed(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    from literate.stages.search import PlanChanges, QueryChange

    _planned(flow, tracker)
    own = QueryChange(database="arxiv", query="ti:benchmark")
    version = edit_query_plan(flow, PlanChanges(queries=(own,)), by=HUMAN, provider=Provider())
    flow.approve_queries(by=HUMAN)
    earlier = ((OPENALEX, "ok"), (ARXIV, "ok"), ("ti:benchmark", "failed"))
    for n, (query, status) in enumerate(earlier, start=1):
        database = "openalex" if query == OPENALEX else "arxiv"
        flow.store.create_search_run(
            SearchRun(
                run_id=f"full-2020010{n}T000000-{database}-aaaaaa",  # before any run made now
                database=database,
                query=query,
                status=status,  # type: ignore[arg-type]
                reason="HTTP 500" if status == "failed" else None,
                kind="full",
                plan_version=version,
                by=HUMAN,
            )
        )
    provider = Provider()
    results = run_searches(flow, provider)
    # one request: the failed arXiv query; the other arXiv query's ok run stands
    assert len(provider.requests) == 1 and "benchmark" in str(provider.requests[0].url)
    assert [(r.query, r.status) for r in results.runs] == [
        (OPENALEX, "ok"),
        (ARXIV, "ok"),
        ("ti:benchmark", "ok"),
    ]
    assert len(full_runs(flow.store, version)) == 4  # the failed run is kept


def test_a_person_replaces_and_removes_named_queries(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    from literate.stages.search import PlanChanges, QueryChange, QueryRef, prepare_plan_edit

    _planned(flow, tracker)
    add = PlanChanges(queries=(QueryChange(database="arxiv", query="ti:benchmark"),))
    edit_query_plan(flow, add, by=HUMAN, provider=Provider())
    changes = PlanChanges(
        queries=(QueryChange(database="arxiv", query="ti:evaluation", was="ti:benchmark"),),
        remove=(QueryRef(database="openalex", query=OPENALEX),),
    )
    version = edit_query_plan(flow, changes, by=HUMAN, provider=Provider())
    plan = plan_from_yaml(flow.store.read_version("query_plan", version))
    assert [(q.database, q.query, q.rationale) for q in plan.queries] == [
        ("arxiv", ARXIV, "Preprints dominate this field."),
        ("arxiv", "ti:evaluation", f"Edited by {HUMAN}."),
    ]
    event = _events(flow, PLAN_EDITED)[-1]
    assert (event.data["edited"], event.data["added"], event.data["removed"]) == (1, 0, 1)
    assert event.data["databases"] == ["arxiv", "openalex"]
    # a removal and an unrelated addition are recorded as that, not as one edit
    swap = PlanChanges(
        queries=(QueryChange(database="openalex", query="long context"),),
        remove=(QueryRef(database="arxiv", query="ti:evaluation"),),
    )
    edit_query_plan(flow, swap, by=HUMAN, provider=Provider())
    event = _events(flow, PLAN_EDITED)[-1]
    assert (event.data["edited"], event.data["added"], event.data["removed"]) == (0, 1, 1)
    assert event.data["databases"] == ["arxiv", "openalex"] and event.data["checked"] is True
    version = flow.store.list_versions("query_plan")[-1]
    plan = plan_from_yaml(flow.store.read_version("query_plan", version))

    def refused(edit: Any, match: str) -> None:
        with pytest.raises(QueryPlanError, match=match):
            prepare_plan_edit(flow, edit, HUMAN)

    everything = tuple(QueryRef(database=q.database, query=q.query) for q in plan.queries)
    refused(PlanChanges(remove=everything), "needs at least one query")
    gone = QueryRef(database="openalex", query=OPENALEX)
    refused(PlanChanges(remove=(gone,)), "no such query on openalex to remove")
    edit_query_plan(  # two arXiv queries again, for the refusal below
        flow,
        PlanChanges(queries=(QueryChange(database="arxiv", query="ti:two"),)),
        by=HUMAN,
        provider=Provider(),
    )
    version = flow.store.list_versions("query_plan")[-1]
    missing = QueryChange(database="arxiv", query="x", was="never there")
    refused(PlanChanges(queries=(missing,)), "no such query on arxiv to replace")
    again = QueryChange(database="arxiv", query=ARXIV)
    refused(PlanChanges(queries=(again,)), "the same query twice on arxiv")
    refused(PlanChanges(), "no queries to change")
    # every change is checked, not the last one per database; an overlong query is refused too
    blank = (QueryChange(database="arxiv", query="  "), QueryChange(database="arxiv", query="x"))
    refused(PlanChanges(queries=blank), "the query for arxiv is empty")
    long = QueryChange(database="arxiv", query="x" * 1001)
    refused(PlanChanges(queries=(long,)), "the query for arxiv: query: String should have at most")
    edited_long = QueryChange(database="arxiv", query="y" * 1001, was=ARXIV)
    refused(PlanChanges(queries=(edited_long,)), "the query for arxiv: query: String should have")
    # the form from before H13-1b cannot say which of two arXiv queries it replaces
    refused({"arxiv": "ti:other"}, "arxiv has 2 queries; say which one to replace")
    assert flow.store.list_versions("query_plan")[-1] == version  # refusals wrote nothing


def test_after_a_send_back_the_agent_is_told_which_queries_are_the_persons(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    from literate.stages.search import PlanChanges, QueryChange

    _planned(flow, tracker)
    own = PlanChanges(queries=(QueryChange(database="arxiv", query="ti:benchmark"),))
    edit_query_plan(flow, own, by=HUMAN, provider=Provider())
    flow.send_back("gather.search", "tighten openalex", by=HUMAN)
    outcome, runtime, _ = _run(flow, tracker, FakeTurn.final(_output()))
    first = runtime.tasks[0].messages[0].content
    assert "The person added or edited these queries themselves" in first
    assert "- arxiv: ti:benchmark" in first and f"- arxiv: {ARXIV}" not in first
    assert "They are kept in the new plan as they are; do not repeat them." in first
    assert outcome.ok
    # the person's query is carried into the new plan by code, after the agent's on its database
    latest = flow.store.read_latest("query_plan")
    assert latest is not None
    plan = plan_from_yaml(latest[1])
    assert [(q.database, q.query, q.by) for q in plan.queries] == [
        ("openalex", OPENALEX, None),
        ("arxiv", ARXIV, None),
        ("arxiv", "ti:benchmark", HUMAN),
    ]
    assert plan.queries[2].rationale == f"Added by {HUMAN}."
    assert plan.queries[2].check is not None  # checked afresh with the rest
    # and again after another send-back: it is not doubled
    flow.send_back("gather.search", "once more", by=HUMAN)
    assert _run(flow, tracker, FakeTurn.final(_output()))[0].ok
    again = plan_from_yaml(flow.store.read_latest("query_plan")[1])  # type: ignore[index]
    assert [q.query for q in again.queries] == [OPENALEX, ARXIV, "ti:benchmark"]


def test_a_person_replaces_the_keywords_and_no_search_runs(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    from literate.core.queryplan import Concept
    from literate.stages.search import PlanChanges

    _planned(flow, tracker)
    before = plan_from_yaml(flow.store.read_version("query_plan", 1))
    runs = set(flow.store.list_search_runs())
    concepts = (
        Concept(name="large language models", terms=("LLM", "foundation model")),
        Concept(name="evaluation", terms=("benchmark",)),
    )
    provider = Provider()
    version = edit_query_plan(flow, PlanChanges(concepts=concepts), by=HUMAN, provider=provider)
    plan = plan_from_yaml(flow.store.read_version("query_plan", version))
    assert plan.concepts == concepts
    assert plan.queries == before.queries  # with their checks: nothing was run again
    assert provider.requests == [] and set(flow.store.list_search_runs()) == runs
    event = _events(flow, PLAN_EDITED)[-1]
    assert event.data["concepts"] is True and event.data["checked"] is False
    assert event.data["databases"] == [] and event.data["edited"] == 0
    assert flow.approve_queries(by=HUMAN) == version


def test_the_agent_is_told_to_use_the_questions_and_name_missed_perspectives() -> None:
    from literate.core.queryplan import PERSPECTIVE_KINDS
    from literate.stages.search import SYSTEM_PROMPT

    prompt = " ".join(SYSTEM_PROMPT.split())
    assert "its research questions, the questions asked of each paper" in prompt
    assert "list keywords for each" in prompt
    # #678: few required concepts, and terms that match every word form
    assert "name the core concepts the search must combine: the two or three ideas" in prompt
    assert (
        "Every concept is ANDed with the others, so each extra one loses relevant papers" in prompt
    )
    for facet in ("study design or validation", "its setting or context", "its data sets", "dates"):
        assert facet in prompt
    assert "When one concept joins two ideas, make it two concepts" in prompt
    assert "write a word with several endings once as a stem with a trailing * (predict*" in prompt
    assert "Use single words, not phrases, wherever a single word carries the idea" in prompt
    assert "Do not make one of the general field either" in prompt
    assert "keep the stems' * in every database the list below says takes one" in prompt
    assert "replace each stem in that one query with its two or three commonest forms" in prompt
    assert "always write them with stems, whatever the databases" in prompt
    assert "prefer the query that finds too much" in prompt
    assert "A query may be at most 1000 characters, and a longer one is sent back" in prompt
    assert "leave out its least useful terms; do not abbreviate words or drop a concept" in prompt
    assert "Name the perspectives your queries leave out, in `perspectives`" in prompt
    for kind in PERSPECTIVE_KINDS:  # each kind the schema takes is explained
        assert f"(`{kind}`)" in prompt or f"use `{kind}`" in prompt


def test_a_plan_of_stemmed_core_concepts_is_stored_and_approved(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    from literate.core.queryplan import plan_from_yaml

    concepts = [
        {"name": "faults", "terms": ["fault*", "defect*", "bug*"]},
        {"name": "prediction", "terms": ["predict*", "estimat*"]},
    ]
    full = "(fault OR faults OR defect OR defects OR bug OR bugs) AND (predict OR prediction)"
    stemmed = "all:(fault* OR defect* OR bug*) AND all:predict*"
    rationale = "Stems where the database takes them."

    def plan(openalex: str) -> dict[str, Any]:
        queries = [
            {"database": "openalex", "query": openalex, "rationale": rationale},
            {"database": "arxiv", "query": stemmed, "rationale": rationale},
        ]
        return _output(concepts=concepts, queries=queries)

    # a * in the query for a database that takes none is sent back with the reason (#678)
    outcome, runtime, _ = _run(
        flow,
        tracker,
        FakeTurn.final(plan("(fault* OR defect* OR bug*) AND predict*")),
        FakeTurn.final(plan(full)),
    )
    assert outcome.ok and len(runtime.tasks) == 1  # corrected within the one run
    latest = flow.store.read_latest("query_plan")
    assert latest is not None
    stored = plan_from_yaml(latest[1])
    assert [c.terms for c in stored.concepts] == [
        ("fault*", "defect*", "bug*"),
        ("predict*", "estimat*"),
    ]
    by_database = {q.database: q.query for q in stored.queries}
    assert by_database == {"openalex": full, "arxiv": stemmed}  # the corrected plan, stems kept
    assert flow.approve_queries(by=HUMAN) == 1


def _long_plan(length: int) -> dict[str, Any]:
    """A plan whose OpenAlex query has ``length`` characters."""
    words = " OR ".join(f"term{n:03d}" for n in range(200))[:length]
    queries = [
        {"database": "openalex", "query": words, "rationale": "Every word form."},
        {"database": "arxiv", "query": "all:reasoning", "rationale": "Preprints."},
    ]
    return _output(queries=queries)


def test_an_over_long_query_is_sent_back_and_corrected_in_the_run(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    # #707: 1,053 characters ended a live run; the agent is told the limit and can correct it
    from literate.core.queryplan import MAX_QUERY, QUERY_AGENT_OUTPUT_SCHEMA, plan_from_yaml
    from literate.runtime.base import validate_output

    assert MAX_QUERY == 1000
    problem = validate_output(_long_plan(1053), QUERY_AGENT_OUTPUT_SCHEMA)
    assert problem is not None
    assert "queries/0/query: has 1053 characters, needs at most 1000" in problem
    seen: list[str] = []

    def script(messages: list[Any]) -> FakeTurn:
        """The over-long plan, then a corrected one once the rejection has come back."""
        seen.extend(m.tool_result.error or "" for m in messages if m.tool_result is not None)
        return FakeTurn.final(_long_plan(1000 if seen else 1053))

    runtime = FakeRuntime(script, tracker)
    outcome = run_query_agent(flow, runtime, tracker, provider=Provider())
    assert outcome.ok and len(runtime.tasks) == 1 and flow.machine.status == "awaiting_review"
    # the count and the limit reached the agent in the run, as the rejection of its submission
    assert any("has 1053 characters, needs at most 1000" in text for text in seen)
    assert all(text.startswith("rejected: ") for text in seen if text)
    latest = flow.store.read_latest("query_plan")
    assert latest is not None
    assert len(plan_from_yaml(latest[1]).queries[0].query) == 1000


def test_the_limit_is_stated_when_no_database_is_available(tmp_path: Path) -> None:
    # the evals run the agent with every connector unavailable, and it still writes queries
    from literate.stages.search import _first_message

    flow = ProjectFlow.create(tmp_path, "none", "None", "scoping")
    flow.store.write_version("protocol", "review_question: q\n")
    availability = dict.fromkeys(("arxiv", "openalex"), "switched off")
    first = _first_message(flow.store, 1, availability, [], "")
    assert "Databases available: none" in first and "Truncation in each" not in first
    assert "Each query: at most 1000 characters." in first


def test_a_query_never_shortened_fails_the_checkpoint_with_its_length(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    turns = [FakeTurn.final(_long_plan(1053)) for _ in range(4)]  # more than the corrections
    outcome, _, _ = _run(flow, tracker, *turns)
    assert not outcome.ok and outcome.stop_reason == "invalid_output"
    assert outcome.reason is not None
    assert "queries/0/query: has 1053 characters, needs at most 1000" in outcome.reason
    assert flow.machine.status == "failed" and flow.store.read_latest("query_plan") is None


def test_the_truncation_rules_name_the_database_and_cover_every_one() -> None:
    import jsonschema

    from literate.connectors.base import FACTORIES
    from literate.runtime.base import validate_output
    from literate.stages.search import NO_TRUNCATION, TRUNCATION, plan_rules

    assert set(TRUNCATION) == set(FACTORIES)  # a new connector must say whether it takes a *
    assert NO_TRUNCATION == ("openalex", "semantic_scholar", "crossref")
    rules = plan_rules(["arxiv", "openalex"])
    assert rules is not None
    good = {
        "queries": [
            {"database": "arxiv", "query": "all:predict*"},
            {"database": "openalex", "query": "predict OR prediction"},
        ]
    }
    jsonschema.validate(good, rules)
    bad = {"queries": [good["queries"][0], {"database": "openalex", "query": "predict*"}]}
    problem = validate_output(bad, rules)
    assert problem is not None
    assert "the query for openalex holds a *, which openalex does not take" in problem
    only_arxiv = plan_rules(["arxiv"])
    assert only_arxiv is not None and "items" not in only_arxiv["properties"]["queries"]
    nothing = plan_rules([])  # no database available: only the one-per-database rules (#595)
    assert len(nothing["properties"]["queries"]["allOf"]) == len(FACTORIES)


@pytest.mark.parametrize(
    ("queries", "by", "error", "match"),
    [
        ({"arxiv": "x"}, "agent", ApprovalError, "human id"),
        ({}, HUMAN, QueryPlanError, "no queries"),
        ({"nowhere": "x"}, HUMAN, QueryPlanError, "unknown database"),
        # #958: query help's databases without a connector never reach gather.search's plan
        ({"web_of_science": "TS=(x)"}, HUMAN, QueryPlanError, "unknown database 'web_of_science'"),
        ({"google_scholar": "x"}, HUMAN, QueryPlanError, "unknown database 'google_scholar'"),
        ({"arxiv": "   "}, HUMAN, QueryPlanError, "the query for arxiv is empty"),
    ],
)
def test_bad_edits_write_nothing(
    flow: ProjectFlow,
    tracker: CostTracker,
    queries: dict[str, str],
    by: str,
    error: type[Exception],
    match: str,
) -> None:
    _planned(flow, tracker)
    events = flow.store.read("events")
    with pytest.raises(error, match=match):
        edit_query_plan(flow, queries, by=by, provider=Provider())
    assert flow.store.read("events") == events
    assert flow.store.list_versions("query_plan") == [1]


def test_an_added_query_on_a_database_without_a_connector_is_refused(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    """#958: an added query (``PlanChanges``) on Web of Science is refused like an unknown one."""
    from literate.stages.search import PlanChanges, QueryChange

    _planned(flow, tracker)
    edit = PlanChanges(queries=(QueryChange(database="web_of_science", query="TS=(x)"),))
    with pytest.raises(QueryPlanError, match="unknown database 'web_of_science'"):
        edit_query_plan(flow, edit, by=HUMAN, provider=Provider())
    assert flow.store.list_versions("query_plan") == [1]


def test_edits_are_refused_outside_the_queries_review(
    flow: ProjectFlow, tracker: CostTracker, tmp_path: Path
) -> None:
    at_project = ProjectFlow.create(tmp_path / "other", "early", "Early", "scoping")
    with pytest.raises(TransitionError, match="the project is at project"):
        edit_query_plan(at_project, {"arxiv": "x"}, by=HUMAN, provider=Provider())
    with pytest.raises(TransitionError, match="awaits review"):
        edit_query_plan(flow, {"arxiv": "x"}, by=HUMAN, provider=Provider())  # nothing drafted
    _planned(flow, tracker)
    flow.approve_queries(by=HUMAN)
    run_searches(flow, Provider())  # the results now await review
    with pytest.raises(TransitionError, match="approved and have run"):
        edit_query_plan(flow, {"arxiv": "x"}, by=HUMAN, provider=Provider())
    assert flow.store.list_versions("query_plan") == [1]


def test_going_back_voids_the_queries_approval(flow: ProjectFlow, tracker: CostTracker) -> None:
    _planned(flow, tracker)
    flow.approve_queries(by=HUMAN)
    run_searches(flow, Provider())
    flow.go_back("gather.upload", "one more paper", by=HUMAN)
    assert queries_approval(flow.store) is None
    flow.approve("gather.upload", by=HUMAN)  # the library again; the queries are drafted again
    assert (flow.machine.current_checkpoint, flow.machine.status) == (
        "gather.search",
        "not_started",
    )


def test_going_back_to_the_search_reopens_its_queries(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    _planned(flow, tracker)
    flow.approve_queries(by=HUMAN)
    run_searches(flow, Provider())
    flow.approve("gather.search", by=HUMAN)  # on to gather.snowball
    flow.go_back("gather.search", "change the arXiv query", by=HUMAN)
    assert queries_approval(flow.store) is None
    assert (flow.machine.current_checkpoint, flow.machine.status) == (
        "gather.search",
        "awaiting_review",
    )
    assert edit_query_plan(flow, {"arxiv": "ti:reasoning"}, by=HUMAN, provider=Provider()) == 2
    assert flow.approve_queries(by=HUMAN) == 2
    run_searches(flow, Provider())
    flow.approve("gather.search", by=HUMAN)
    assert flow.machine.current_checkpoint == "gather.snowball"


# ---- a person's own queries through a redraft (#595) ---------------------------------------------


def test_keep_own_queries_keeps_the_persons_over_the_agents() -> None:
    from literate.core.queryplan import (
        MAX_QUERIES_PER_DATABASE,
        Concept,
        PlannedQuery,
        QueryPlan,
        keep_own_queries,
        own_queries,
    )

    concepts = (Concept(name="c", terms=("t",)),)

    def plan(*queries: PlannedQuery) -> QueryPlan:
        return QueryPlan(protocol_version=1, concepts=concepts, queries=queries)

    agent = PlannedQuery(database="arxiv", query="all:x")
    mine = PlannedQuery(database="arxiv", query="ti:mine", rationale="Added by dana.", by="dana")
    legacy = PlannedQuery(database="openalex", query="old one", rationale="Edited by dana.")
    previous = plan(agent, mine, legacy)
    assert [q.query for q in own_queries(previous)] == ["ti:mine", "old one"]  # the field, or
    assert keep_own_queries(plan(agent), None) == plan(agent)  # the rationale of an older plan
    kept = keep_own_queries(plan(PlannedQuery(database="arxiv", query="all:new")), previous)
    assert [(q.database, q.query) for q in kept.queries] == [
        ("arxiv", "all:new"),
        ("arxiv", "ti:mine"),
        ("openalex", "old one"),
    ]
    # the agent repeats the person's query (spacing aside): the person's entry replaces it, so
    # it stays marked as theirs and is carried over the next time too
    repeated = plan(PlannedQuery(database="arxiv", query="ti:mine ", rationale="The agent's."))
    same = keep_own_queries(repeated, previous)
    arxiv = [q for q in same.queries if q.database == "arxiv"]
    assert [(q.query, q.by, q.rationale) for q in arxiv] == [("ti:mine", "dana", "Added by dana.")]
    assert [q.query for q in own_queries(keep_own_queries(repeated, same))] == [
        "ti:mine",
        "old one",
    ]
    # the person owns all five on a database: theirs fill it and the agent's query is left out
    five = [
        PlannedQuery(database="arxiv", query=f"mine {n}", by="dana")
        for n in range(MAX_QUERIES_PER_DATABASE)
    ]
    crowded = keep_own_queries(plan(agent), plan(*five))
    assert [q.query for q in crowded.queries] == [q.query for q in five]
    # four of theirs: the agent's one fits before them
    roomy = keep_own_queries(plan(agent), plan(*five[:4]))
    assert [q.query for q in roomy.queries] == ["all:x", *[q.query for q in five[:4]]]
    assert all(q.check is None for q in roomy.queries)


def test_a_repeated_database_is_corrected_in_the_run(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    seen: list[str] = []
    twice = _output(queries=[_output()["queries"][0], *_output()["queries"]])

    def script(messages: list[Any]) -> FakeTurn:
        seen.extend(m.tool_result.error or "" for m in messages if m.tool_result is not None)
        return FakeTurn.final(_output() if seen else twice)

    runtime = FakeRuntime(script, tracker)
    outcome = run_query_agent(flow, runtime, tracker, provider=Provider())
    assert outcome.ok and len(runtime.tasks) == 1
    (rejection,) = [text for text in seen if text]
    assert "has more than one query for openalex; give one query per database" in rejection


def test_the_summary_says_when_the_agents_query_was_left_out_for_the_persons(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    from literate.stages.search import PlanChanges, QueryChange

    _planned(flow, tracker)
    edits = [
        QueryChange(database="arxiv", query=ARXIV + " AND x", was=ARXIV)
    ]  # the agent's, edited
    edits += [QueryChange(database="arxiv", query=f"ti:mine{n}") for n in range(4)]  # and four more
    edit_query_plan(flow, PlanChanges(queries=tuple(edits)), by=HUMAN, provider=Provider())
    flow.send_back("gather.search", "tighten openalex", by=HUMAN)
    assert _run(flow, tracker, FakeTurn.final(_output()))[0].ok
    plan = plan_from_yaml(flow.store.read_latest("query_plan")[1])  # type: ignore[index]
    arxiv = [q for q in plan.queries if q.database == "arxiv"]
    assert len(arxiv) == 5 and all(q.by == HUMAN for q in arxiv)  # the agent's new one is not there
    summary = _events(flow, "stage.submit")[-1].data["summary"]
    assert summary.endswith("; the agent's query on arxiv was left out (your own fill it)")
    # the first plan, with no query of a person's, said nothing of the kind
    assert "left out" not in _events(flow, "stage.submit")[0].data["summary"]


# ---- the databases that read plain words only (#704) --------------------------------------------


def test_a_plain_word_database_takes_no_operators() -> None:
    """Semantic Scholar's relevance search and Crossref's ``query=`` read no operators (their
    documentation; no live call here): AND, OR, NOT and brackets are sent back for plain words."""
    from literate.runtime.base import validate_output
    from literate.stages.search import PLAIN_WORDS, TRUNCATION, plan_rules

    assert PLAIN_WORDS == ("semantic_scholar", "crossref")
    for name in PLAIN_WORDS:
        assert "no AND, OR or brackets: the query is plain words" in TRUNCATION[name]
    assert "a hyphen finds nothing" in TRUNCATION["semantic_scholar"]
    assert "at least a fifth of them" in TRUNCATION["crossref"]
    rules = plan_rules(["arxiv", "crossref", "semantic_scholar"])
    assert rules is not None

    def problem(database: str, query: str) -> str | None:
        queries = [
            {"database": "arxiv", "query": "all:(fault OR defect) AND all:predict*"},
            {"database": "crossref", "query": "fault defect prediction"},
            {"database": "semantic_scholar", "query": "fault defect prediction"},
        ]
        queries = [q if q["database"] != database else {**q, "query": query} for q in queries]
        return validate_output({"queries": queries}, rules)

    assert problem("crossref", "fault defect prediction predicting") is None
    assert (
        problem("arxiv", "all:(fault OR defect) AND NOT all:hardware") is None
    )  # it has operators
    for name in PLAIN_WORDS:
        operators = ("fault OR defect", "fault AND prediction", "fault NOT hardware")
        for query in (*operators, "(fault defect) prediction"):
            found = problem(name, query)
            assert found is not None, (name, query)
            assert f"the query for {name} holds AND, OR, NOT or a bracket" in found
        # a lower-case word is a word, not an operator
        assert problem(name, "nor and or android") is None
        # a * there is corrected towards plain words too, not towards an OR list
        starred = problem(name, "fault predict*")
        assert starred is not None and "give plain words there" in starred


def test_the_agent_is_told_which_databases_read_plain_words() -> None:
    from literate.stages.search import SYSTEM_PROMPT

    prompt = " ".join(SYSTEM_PROMPT.split())
    assert (
        "Where the list says a database reads plain words, give that query as words alone" in prompt
    )
