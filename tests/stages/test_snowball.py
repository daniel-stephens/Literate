"""The snowball step with the fake runtime and replayed lookups (issue H2-6b)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from literate.connectors.base import (
    Connector,
    ConnectorError,
    ConnectorUnavailableError,
    SearchPage,
)
from literate.core.flow import ProjectFlow
from literate.core.machine import TransitionError
from literate.core.models import PaperRecord
from literate.core.snowball import LookupCounts, draft_from_yaml
from literate.runtime.base import ToolCall
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate.stages import snowball
from literate.stages.base import AGENT_RUN, NOTES_HEADING
from literate.stages.snowball import AGENT_ID, run_snowball
from tests.connectors.test_citations import _openalex, _s2
from tests.stages.test_search import HUMAN, SEEDS, _to_gather_search

GO = "openalex-W2257979135"  # "Mastering the game of Go…", cites the Nature paper
LLAMA = "semantic_scholar-9da8ea6466d7142703d8771d8dcea44e19304abb"  # "The Llama 3 Herd of Models"


def provider(name: str) -> Connector:
    if name == "openalex":
        return _openalex([])
    if name == "semantic_scholar":
        return _s2([])
    raise ConnectorUnavailableError(f"{name} is off")


def off(name: str) -> Connector:
    raise ConnectorUnavailableError("offline")


def _to_snowball(flow: ProjectFlow) -> None:
    _to_gather_search(flow, SEEDS)
    machine = flow.machine  # skip the searches: the machine alone moves on
    machine.start_drafting("gather.search", by=HUMAN)
    machine.submit("gather.search", by=HUMAN)
    machine.approve("gather.search", by=HUMAN)


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    _to_snowball(flow)
    return flow


@pytest.fixture
def tracker(flow: ProjectFlow) -> CostTracker:
    return CostTracker(flow.store, budget_usd=5.0)


def _selection(*ids: str) -> dict[str, Any]:
    return {"selected": [{"id": i, "reason": f"I1: evaluates an LLM ({i})"} for i in ids]}


def _run(flow: ProjectFlow, tracker: CostTracker, *turns: FakeTurn, **kw: Any) -> Any:
    runtime = FakeRuntime(list(turns), tracker)
    kw.setdefault("provider", provider)
    return run_snowball(flow, runtime, tracker, limit=3, **kw), runtime


def _events(flow: ProjectFlow, kind: str) -> list[Any]:
    return [e for e in flow.store.read("events") if e.kind == kind]


def _latest(flow: ProjectFlow) -> Any:
    latest = flow.store.read_latest("snowball")
    assert latest is not None
    return draft_from_yaml(latest[1])


# ---- happy path ----------------------------------------------------------------------------------


def test_happy_path(flow: ProjectFlow, tracker: CostTracker) -> None:
    outcome, runtime = _run(flow, tracker, FakeTurn.final(_selection(GO, LLAMA)))
    assert outcome.ok and outcome.draft_version == 1 and outcome.stop_reason == "completed"
    assert outcome.candidates == 12 and outcome.selected == 2
    assert flow.machine.current_checkpoint == "gather.snowball"
    assert flow.machine.status == "awaiting_review"
    draft = _latest(flow)
    assert len(draft.lookups) == 12  # 3 seeds, 2 sources, 2 directions
    runs = [flow.store.read_search_run(i) for i in draft.lookups]
    assert all(r.by == AGENT_ID and r.kind in ("references", "citations") for r in runs)
    assert sum(r.status == "skipped" for r in runs) == 4  # p-title has no DOI or arXiv id
    assert [s.id for s in draft.selected] == [GO, LLAMA]
    go = next(c for c in draft.candidates if c.id == GO)
    assert {(f.seed, f.direction, f.database) for f in go.found_by} == {
        ("p-doi", "citations", "openalex"),
        ("p-missed", "citations", "openalex"),
    }
    assert all(c.shown for c in draft.candidates)
    submit = _events(flow, "stage.submit")[-1]
    assert submit.by == AGENT_ID and submit.stage == "gather.snowball"
    assert submit.data["summary"] == (
        "snowball v1: 12 lookups (8 ok, 0 failed, 4 skipped), 12 new candidates, 2 selected"
    )
    (task,) = runtime.tasks
    first = task.messages[0].content
    assert "The adopted protocol (v1)" in first and "Which benchmark is used?" in first
    assert f"- {GO}: Mastering the game of Go" in first and "found as: citations of p-doi" in first
    assert "Candidates (12 shown):" in first
    assert "abstract: " in first and "…" in first  # abstracts are cut
    assert [t.name for t in task.tools] == [
        "fetch_citations",
        "fetch_references",
        "list_papers",
        "read_brief",
    ]


class _Echo:
    """A citation source whose every lookup succeeds and returns ``records``."""

    name = "echo"

    def __init__(self, records: list[PaperRecord]) -> None:
        self.records = records

    def resolve(self, paper: PaperRecord) -> list[str]:
        return [paper.id]

    def references(self, source_id: str, limit: int = 20) -> SearchPage:
        return SearchPage(records=list(self.records), total=len(self.records))

    citations = references

    def close(self) -> None:
        pass


def test_nothing_new_skips_the_agent(flow: ProjectFlow, tracker: CostTracker) -> None:
    library = [flow.store.read_paper(i) for i in flow.store.list_papers()]
    outcome, runtime = _run(flow, tracker, provider=lambda name: _Echo(library))
    assert outcome.ok and outcome.stop_reason == "no_candidates" and outcome.candidates == 0
    assert runtime.tasks == [] and _events(flow, AGENT_RUN) == []
    draft = _latest(flow)
    assert draft.candidates == () and draft.selected == () and len(draft.lookups) == 12
    assert draft.lookup_counts == LookupCounts(ok=12)
    assert flow.machine.status == "awaiting_review"
    summary = _events(flow, "stage.submit")[-1].data["summary"]
    assert (
        summary
        == "snowball v1: 12 lookups (12 ok, 0 failed, 0 skipped), 0 new candidates, 0 selected"
    )


def test_every_lookup_skipped_is_submitted_and_says_so(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    outcome, runtime = _run(flow, tracker, provider=off)  # both sources switched off
    assert outcome.ok and outcome.stop_reason == "no_lookups" and runtime.tasks == []
    assert _latest(flow).lookup_counts == LookupCounts(skipped=12)
    summary = _events(flow, "stage.submit")[-1].data["summary"]
    assert "(0 ok, 0 failed, 12 skipped), none succeeded, so nothing was looked up" in summary


def test_every_lookup_failing_fails_the_checkpoint(flow: ProjectFlow, tracker: CostTracker) -> None:
    def down(name: str) -> Connector:
        raise ConnectorError(f"{name}: HTTP 503 Service Unavailable")

    outcome, runtime = _run(flow, tracker, FakeTurn.final(_selection()), provider=down)
    assert not outcome.ok and outcome.stop_reason == "error" and runtime.tasks == []
    assert outcome.reason is not None
    assert "no lookup succeeded (0 ok, 12 failed, 0 skipped)" in outcome.reason
    assert "openalex: HTTP 503" in outcome.reason
    assert flow.machine.status == "failed" and flow.store.read_latest("snowball") is None


def test_partial_failures_are_counted_in_the_draft(flow: ProjectFlow, tracker: CostTracker) -> None:
    def s2_down(name: str) -> Connector:
        if name == "semantic_scholar":
            raise ConnectorError("semantic_scholar: HTTP 429 Too Many Requests")
        return provider(name)

    outcome, _ = _run(flow, tracker, FakeTurn.final(_selection(GO)), provider=s2_down)
    assert outcome.ok
    draft = _latest(flow)
    assert draft.lookup_counts == LookupCounts(ok=4, failed=6, skipped=2)
    (problem,) = draft.lookup_problems  # six failures, one reason
    assert "semantic_scholar: HTTP 429 Too Many Requests" in problem
    assert "(4 ok, 6 failed, 2 skipped)" in _events(flow, "stage.submit")[-1].data["summary"]


def test_a_bad_limit_is_refused_before_anything_is_written(flow: ProjectFlow) -> None:
    tracker = CostTracker(flow.store, budget_usd=5.0)
    events = len(flow.store.read("events"))
    with pytest.raises(ValueError, match="limit"):
        run_snowball(flow, FakeRuntime([], tracker), tracker, provider=provider, limit=51)
    assert len(flow.store.read("events")) == events and flow.machine.status == "not_started"


def test_the_abstract_comes_from_the_merged_record(flow: ProjectFlow, tracker: CostTracker) -> None:
    bare = PaperRecord(id="openalex-W1", title="A shared paper on long documents", doi="10.1/x")
    full = PaperRecord(
        id="semantic_scholar-S1",
        title="A shared paper on long documents",
        doi="10.1/X",
        abstract="Only the second source has this abstract.",
    )

    def two(name: str) -> Connector:
        return _Echo([bare] if name == "openalex" else [full])  # type: ignore[return-value]

    outcome, runtime = _run(flow, tracker, FakeTurn.final(_selection()), provider=two)
    assert outcome.ok and outcome.candidates == 1
    (candidate,) = _latest(flow).candidates
    assert candidate.id == "openalex-W1"
    assert candidate.abstract == "Only the second source has this abstract."
    assert "abstract: Only the second source" in runtime.tasks[0].messages[0].content


def test_only_the_first_candidates_are_shown(
    flow: ProjectFlow, tracker: CostTracker, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(snowball, "MAX_SHOWN", 5)
    outcome, runtime = _run(flow, tracker, FakeTurn.final(_selection(GO)))
    assert outcome.ok
    draft = _latest(flow)
    assert sum(c.shown for c in draft.candidates) == 5 and len(draft.candidates) == 12
    assert "Candidates (5 shown, 7 more not shown):" in runtime.tasks[0].messages[0].content


# ---- send-back and resume ------------------------------------------------------------------------


def test_sent_back_path(flow: ProjectFlow, tracker: CostTracker) -> None:
    assert _run(flow, tracker, FakeTurn.final(_selection(GO)))[0].ok
    flow.send_back("gather.snowball", "Go is off-topic; add the Llama paper", by=HUMAN)
    outcome, runtime = _run(flow, tracker, FakeTurn.final(_selection(LLAMA)))
    assert outcome.ok and outcome.draft_version == 2
    (task,) = runtime.tasks
    assert NOTES_HEADING in task.system and "Go is off-topic" in task.system
    first = task.messages[0].content
    assert "The latest snowball draft (v1)" in first and f"id: {GO}" in first
    assert [s.id for s in _latest(flow).selected] == [LLAMA]


def test_resumes_a_crashed_draft(flow: ProjectFlow, tracker: CostTracker) -> None:
    flow.start_drafting("gather.snowball", by=AGENT_ID)
    assert _run(flow, tracker, FakeTurn.final(_selection()))[0].ok


# ---- failures ------------------------------------------------------------------------------------


def test_tool_error_is_returned_to_the_agent(flow: ProjectFlow, tracker: CostTracker) -> None:
    bad = ToolCall(
        id="c1", name="fetch_references", arguments={"paper_id": "p-nope", "database": "openalex"}
    )
    outcome, _ = _run(flow, tracker, FakeTurn.calls(bad), FakeTurn.final(_selection(GO)))
    assert outcome.ok
    (tool_event,) = _events(flow, "tool.call")
    assert tool_event.by == AGENT_ID and tool_event.data["ok"] is False


@pytest.mark.parametrize(
    ("turns", "stop_reason", "reason"),
    [
        ([FakeTurn.final({"selected": [{"id": GO}]})], "invalid_output", "invalid_output"),
        ([FakeTurn.final(_selection("openalex-W0"))], "invalid_output", "not shown candidates"),
        ([FakeTurn.final(_selection(GO, GO))], "invalid_output", "selected once"),
        ([FakeTurn.failure("HTTP 500 from the API")], "error", "HTTP 500"),
        (
            [FakeTurn.calls(ToolCall(id=f"c{n}", name="read_brief")) for n in range(3)],
            "max_turns",
            "max_turns",
        ),
        ([FakeTurn.final(_selection(GO))], "budget", "budget"),
    ],
)
def test_failures_fail_the_checkpoint(
    flow: ProjectFlow, tracker: CostTracker, turns: list[FakeTurn], stop_reason: str, reason: str
) -> None:
    model = "fake-1"
    if stop_reason == "budget":
        tracker, model = CostTracker(flow.store, budget_usd=0.001), "gpt-4o"
    outcome = run_snowball(
        flow,
        FakeRuntime(turns, tracker, model=model),
        tracker,
        provider=provider,
        limit=3,
        max_turns=2,
    )
    assert not outcome.ok and outcome.stop_reason == stop_reason
    assert outcome.reason is not None and reason in outcome.reason
    assert flow.machine.status == "failed"
    assert reason in _events(flow, "stage.fail")[-1].data["reason"]
    assert flow.store.read_latest("snowball") is None
    again = CostTracker(flow.store, budget_usd=5.0)
    assert _run(flow, again, FakeTurn.final(_selection(GO)))[0].ok


def test_a_broken_lookup_step_fails_the_checkpoint(
    flow: ProjectFlow, tracker: CostTracker, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full_disk(*args: Any, **kwargs: Any) -> None:
        raise OSError("no space left on device")

    monkeypatch.setattr(flow.store, "create_search_run", full_disk)
    outcome, runtime = _run(flow, tracker, FakeTurn.final(_selection(GO)))
    assert not outcome.ok and "no space left" in (outcome.reason or "")
    assert runtime.tasks == [] and flow.machine.status == "failed"


def test_wrong_checkpoint_or_no_protocol(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "early", "Early", "scoping")
    tracker = CostTracker(flow.store, budget_usd=5.0)
    with pytest.raises(TransitionError, match="not 'gather.snowball'"):
        _run(flow, tracker, FakeTurn.final(_selection()))
    _to_snowball(flow)
    flow.store.update_meta(protocol_version=0)
    with pytest.raises(TransitionError, match="no adopted protocol"):
        _run(flow, tracker, FakeTurn.final(_selection()))
    assert flow.machine.status == "not_started"


# ---- approval merges the selection (H2-6c) -------------------------------------------------------


def _approved_selection(flow: ProjectFlow, tracker: CostTracker, *ids: str) -> set[str]:
    """Run the step selecting ``ids`` and approve it; returns the library before the approval."""
    assert _run(flow, tracker, FakeTurn.final(_selection(*ids)))[0].ok
    before = set(flow.store.list_papers())
    flow.approve("gather.snowball", by=HUMAN)
    return before


def test_approving_adds_only_the_selection(flow: ProjectFlow, tracker: CostTracker) -> None:
    from literate.core.flow import PAPERS_MERGED

    before = _approved_selection(flow, tracker, GO, LLAMA)
    assert set(flow.store.list_papers()) - before == {GO, LLAMA}  # ten candidates left out
    assert flow.store.read_paper(GO).found_via == "snowball"
    assert flow.store.read_paper(LLAMA).found_via == "snowball"
    assert flow.machine.current_checkpoint == "filter"
    (merged,) = _events(flow, PAPERS_MERGED)
    assert merged.by == HUMAN and merged.stage == "gather.snowball"
    assert merged.data["snowball_version"] == 1 and "plan_version" not in merged.data
    assert merged.data["identified"] == 2 and merged.data["added"] == 2
    assert merged.data["duplicates"] == 0
    # a retry finds only duplicates of what the first merge added
    flow._merge_selection(1, HUMAN)
    assert set(flow.store.list_papers()) == before | {GO, LLAMA}
    assert _events(flow, PAPERS_MERGED)[-1].data["added"] == 0


def test_an_empty_selection_adds_nothing(flow: ProjectFlow, tracker: CostTracker) -> None:
    from literate.core.flow import PAPERS_MERGED

    before = _approved_selection(flow, tracker)
    assert set(flow.store.list_papers()) == before
    assert _events(flow, PAPERS_MERGED)[-1].data["added"] == 0


def test_a_selected_paper_added_since_the_draft_is_not_added_twice(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    from literate.core.models import PaperRecord

    assert _run(flow, tracker, FakeTurn.final(_selection(GO, LLAMA)))[0].ok
    go = next(
        r
        for i in _latest(flow).lookups
        for r in flow.store.read_search_run(i).records
        if r.id == GO
    )
    # an upload of the same paper arrived while the selection waited for review
    flow.store.write_paper(PaperRecord(id="p-go", title=go.title, year=go.year, source="upload"))
    before = set(flow.store.list_papers())
    flow.approve("gather.snowball", by=HUMAN)
    assert set(flow.store.list_papers()) - before == {LLAMA}
    merged = _events(flow, "papers.merged")[-1]
    assert merged.data["duplicates"] == 1 and [GO, "p-go"] in merged.data["merges"]


def test_the_latest_selection_is_the_one_merged(flow: ProjectFlow, tracker: CostTracker) -> None:
    assert _run(flow, tracker, FakeTurn.final(_selection(GO)))[0].ok
    flow.send_back("gather.snowball", "Go is off-topic", by=HUMAN)
    before = _approved_selection(flow, tracker, LLAMA)
    assert set(flow.store.list_papers()) - before == {LLAMA}


def test_a_failed_merge_is_recorded_and_the_approval_stands(
    flow: ProjectFlow, tracker: CostTracker, monkeypatch: pytest.MonkeyPatch
) -> None:
    from literate.core.flow import PAPERS_FAILED, PAPERS_MERGED

    assert _run(flow, tracker, FakeTurn.final(_selection(GO)))[0].ok

    def full_disk(record: Any) -> None:
        raise OSError("no space left on device")

    monkeypatch.setattr(flow.store, "write_paper", full_disk)
    flow.approve("gather.snowball", by=HUMAN)
    assert flow.machine.current_checkpoint == "filter"
    (failed,) = _events(flow, PAPERS_FAILED)
    assert failed.stage == "gather.snowball" and failed.data["snowball_version"] == 1
    assert "no space left" in failed.data["error"]
    assert _events(flow, PAPERS_MERGED) == []
    monkeypatch.undo()
    assert flow.pending_merges() == [("snowball_version", 1)]
    assert flow.retry_merges(by=HUMAN) == [("snowball_version", 1, True)]
    (merged,) = _events(flow, PAPERS_MERGED)
    assert merged.data["snowball_version"] == 1 and merged.data["added"] >= 1
    assert flow.pending_merges() == []


def test_approving_refuses_an_unreadable_draft(flow: ProjectFlow, tracker: CostTracker) -> None:
    assert _run(flow, tracker, FakeTurn.final(_selection(GO)))[0].ok
    flow.store.write_version("snowball", "protocol_version: [not, a, number]\n")
    with pytest.raises(TransitionError, match="snowball draft v2 cannot be approved"):
        flow.approve("gather.snowball", by=HUMAN)
    assert flow.machine.current_checkpoint == "gather.snowball"
    assert flow.machine.status == "awaiting_review"
    assert _events(flow, "papers.merged") == []


def test_approving_refuses_without_a_draft(flow: ProjectFlow) -> None:
    flow.start_drafting("gather.snowball", by=AGENT_ID)
    flow.submit("gather.snowball", summary="by hand", by=AGENT_ID)
    with pytest.raises(TransitionError, match="no snowball draft"):
        flow.approve("gather.snowball", by=HUMAN)
    assert flow.machine.status == "awaiting_review"


def test_identification_counts_citation_searching_apart(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    from literate.core.prisma import identification

    assert identification(flow.store).records_from_citation_searching == 0
    _approved_selection(flow, tracker, GO, LLAMA)
    counts = identification(flow.store)
    assert counts.records_from_citation_searching == 2
    # database and upload counts are untouched by snowballing
    assert counts.records_from_databases == 0 and counts.records_from_uploads == 0
    assert counts.duplicates_removed == 0 and counts.records_after_duplicates_removed == 0
    flow._merge_selection(1, HUMAN)  # a retry is not counted again
    assert identification(flow.store) == counts


def test_the_merged_record_enters_the_library(flow: ProjectFlow, tracker: CostTracker) -> None:
    bare = PaperRecord(id="openalex-W1", title="A shared paper on long documents", doi="10.1/x")
    full = bare.model_copy(
        update={"id": "semantic_scholar-S1", "abstract": "Only the second copy has this."}
    )

    def two(name: str) -> Connector:
        return _Echo([bare] if name == "openalex" else [full])  # type: ignore[return-value]

    assert _run(flow, tracker, FakeTurn.final(_selection("openalex-W1")), provider=two)[0].ok
    flow.approve("gather.snowball", by=HUMAN)
    paper = flow.store.read_paper("openalex-W1")
    assert paper.abstract == "Only the second copy has this." and paper.found_via == "snowball"
    assert not flow.store.has_paper("semantic_scholar-S1")


def test_an_empty_library_says_so(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "empty", "Empty", "scoping")
    _to_gather_search(flow, [])
    machine = flow.machine
    machine.start_drafting("gather.search", by=HUMAN)
    machine.submit("gather.search", by=HUMAN)
    machine.approve("gather.search", by=HUMAN)
    tracker = CostTracker(flow.store, budget_usd=5.0)
    outcome, _ = _run(flow, tracker)
    assert outcome.ok and outcome.stop_reason == "no_lookups"
    summary = _events(flow, "stage.submit")[-1].data["summary"]
    assert summary == (
        "snowball v1: the library is empty, so nothing was looked up, 0 new candidates, 0 selected"
    )


# ---- PR #74 round 1 ------------------------------------------------------------------------------


def test_a_selection_merged_away_without_the_library_still_counts(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    # A shares p-doi's DOI under another title; B has A's title and no DOI. With the library, A
    # merges into p-doi and B is a candidate; without it, B merges into A.
    a = PaperRecord(id="openalex-WA", title="Another title for it", doi="10.48550/arxiv.2501.15089")
    b = PaperRecord(id="semantic_scholar-B", title="Another title for it")

    def two(name: str) -> Connector:
        return _Echo([a] if name == "openalex" else [b])  # type: ignore[return-value]

    outcome, _ = _run(flow, tracker, FakeTurn.final(_selection(b.id)), provider=two)
    assert outcome.ok and [c.id for c in _latest(flow).candidates] == [b.id]
    before = set(flow.store.list_papers())
    flow.approve("gather.snowball", by=HUMAN)
    merged = _events(flow, "papers.merged")[-1]
    assert set(flow.store.list_papers()) == before  # B is p-doi: merged, not added or lost
    assert merged.data["identified"] == 1 and merged.data["duplicates"] == 1
    assert merged.data["added"] == 0 and merged.data["merges"] == [["openalex-WA", "p-doi"]]


def test_a_selected_id_in_no_lookup_fails_the_merge_loudly(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    from literate.core.snowball import draft_to_yaml

    assert _run(flow, tracker, FakeTurn.final(_selection(GO)))[0].ok
    draft = _latest(flow)
    flow.store.write_version("snowball", draft_to_yaml(draft.model_copy(update={"lookups": ()})))
    with pytest.raises(TransitionError, match="add up"):  # counts must match the lookups
        flow.approve("gather.snowball", by=HUMAN)
    counts = LookupCounts()
    flow.store.write_version(
        "snowball",
        draft_to_yaml(draft.model_copy(update={"lookups": (), "lookup_counts": counts})),
    )
    flow.approve("gather.snowball", by=HUMAN)
    (failed,) = _events(flow, "papers.failed")
    assert f"found in none of its lookups: {GO}" in failed.data["error"]
    assert flow.machine.current_checkpoint == "filter"


def test_a_merge_event_without_a_version_is_an_error(flow: ProjectFlow) -> None:
    from literate.core.models import Event
    from literate.core.prisma import identification

    flow.store.append("events", Event(kind="papers.merged", stage="x", by=HUMAN, data={}))
    with pytest.raises(ValueError, match="neither a plan nor a snowball version"):
        identification(flow.store)


def test_approving_again_after_going_back_merges_without_new_copies(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    from literate.core.flow import PAPERS_MERGED

    _approved_selection(flow, tracker, GO)
    library = set(flow.store.list_papers())
    flow.go_back("gather.snowball", "check the selection again", by=HUMAN)
    assert (flow.machine.current_checkpoint, flow.machine.status) == (
        "gather.snowball",
        "awaiting_review",
    )
    flow.approve("gather.snowball", by=HUMAN)  # the same draft version is merged a second time
    assert set(flow.store.list_papers()) == library  # its papers are already there: no copies
    first, second = _events(flow, PAPERS_MERGED)
    assert first.data["snowball_version"] == second.data["snowball_version"]
    assert second.data["added"] == 0
    assert flow.retry_merges(by=HUMAN) == []  # nothing failed, so nothing to retry
