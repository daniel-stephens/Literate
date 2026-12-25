"""The protocol's versions and what each stage did under each (H13-7a)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from literate.core.amend import amend_protocol
from literate.core.flow import ProjectFlow
from literate.core.models import SearchRun
from literate.core.protocol import Protocol, protocol_to_yaml
from literate.core.protocol_history import VersionHistory, protocol_history
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate.stages.scoping import run_scoping
from tests.stages import test_review
from tests.stages.test_review import PROTOCOL, _to_review
from tests.stages.test_scoping import _output as scoping_output

HUMAN = "dana"


def _text(**changes: Any) -> str:
    return protocol_to_yaml(Protocol.model_validate({**PROTOCOL.model_dump(), **changes}))


def _by_version(flow: ProjectFlow) -> dict[int, VersionHistory]:
    return {v.version: v for v in protocol_history(flow.store)}


def _at_scoping(tmp_path: Path) -> ProjectFlow:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    flow.approve("project", by=HUMAN)
    return flow


def test_a_project_with_no_protocol_has_no_versions(tmp_path: Path) -> None:
    assert protocol_history(_at_scoping(tmp_path).store) == []


def test_a_draft_an_edit_and_the_adoption_show_on_their_versions(tmp_path: Path) -> None:
    flow = _at_scoping(tmp_path)
    tracker = CostTracker(flow.store, budget_usd=5.0)
    assert run_scoping(flow, FakeRuntime([FakeTurn.final(scoping_output())], tracker), tracker).ok
    assert flow.edit_protocol(_text(), by=HUMAN) == 2
    drafted, edited = protocol_history(flow.store)
    # v1: the agent's draft, never adopted; nothing was recorded under it
    assert (drafted.version, drafted.adopted, drafted.in_force) == (1, False, False)
    assert drafted.drafted is not None and drafted.drafted.by == "scoping-agent"
    assert drafted.edited is None and drafted.adopted_by is None and drafted.counts_now is None
    assert drafted.time is not None and drafted.time <= drafted.drafted.time
    # v2: the person's edit of it, not adopted yet
    assert edited.edited is not None and edited.edited.by == HUMAN and not edited.written
    assert edited.drafted is None and not edited.adopted and edited.adopted_by is None
    flow.approve("scoping", by=HUMAN)
    adopted = _by_version(flow)[2]
    assert adopted.adopted and adopted.in_force
    assert adopted.adopted_by is not None and adopted.adopted_by.by == HUMAN
    assert adopted.edited is not None and adopted.adopted_by.time >= adopted.edited.time
    assert adopted.counts_now is not None and adopted.counts_now.screening
    assert not _by_version(flow)[1].adopted


def test_a_protocol_a_person_wrote_from_scratch_says_so(tmp_path: Path) -> None:
    flow = _at_scoping(tmp_path)
    flow.edit_protocol(_text(), by=HUMAN)
    (only,) = protocol_history(flow.store)
    assert only.written and only.edited is not None and only.edited.by == HUMAN
    assert only.drafted is None


def test_records_are_counted_under_the_version_they_were_made_under(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    _to_review(flow)  # v1 adopted; four papers decided by a person at filter; review drafting
    store = flow.store
    tracker = CostTracker(store, budget_usd=5.0)
    outcome, _ = test_review._answer(flow, tracker, FakeTurn.final(test_review._output()))
    assert outcome.ok
    for run_id, kind in (("r-full", "full"), ("r-pilot", "pilot")):
        store.write_search_run(
            SearchRun(run_id=run_id, database="arxiv", query="q", protocol_version=1, kind=kind)  # type: ignore[arg-type]
        )
    decided = len(store.read("decisions"))
    (v1,) = protocol_history(store)
    assert (v1.records.screening.people, v1.records.screening.agent) == (decided, 0)
    assert (v1.records.answers.agent, v1.records.answers.people) == (3, 0)
    assert v1.records.searches == 1  # the pilot count brought no records in
    assert v1.records.fulltext.people == 0 and v1.records.appraisals.agent == 0

    # an amendment of a question: v2 is in force; v1's screening stands, its answers do not
    questions = [q.model_dump() for q in PROTOCOL.questions]
    questions[1] = {**questions[1], "text": "Is the code or the data released?"}
    amendment = amend_protocol(flow, _text(questions=questions), "Data counts too.", by=HUMAN)
    history = _by_version(flow)
    v1, v2 = history[1], history[2]
    assert (v1.adopted, v1.in_force, v2.adopted, v2.in_force) == (True, False, True, True)
    assert v2.amendment == amendment and v2.amendment.reason == "Data counts too."
    assert (v2.amendment.from_version, v2.amendment.went_back_to) == (1, amendment.went_back_to)
    assert [c.id for c in v2.amendment.changes.questions] == ["Q2"]
    assert v2.amended is not None and v2.amended.by == HUMAN
    assert v1.counts_now is not None and v1.counts_now.screening and not v1.counts_now.answers
    assert v2.counts_now is not None and v2.counts_now.screening and v2.counts_now.answers
    # nothing was recorded under v2 yet, and v1's records did not move
    assert v2.records.screening.people == 0 and v2.records.answers.agent == 0
    assert v1.records.screening.people == decided and v1.records.answers.agent == 3

    # a criterion changes: v3 in force, and neither earlier version's screening stands
    inclusion = [{"id": "I1", "text": "Evaluates a language model on long inputs"}]
    amend_protocol(
        flow, _text(questions=questions, inclusion=inclusion), "Long inputs only.", by=HUMAN
    )
    history = _by_version(flow)
    assert history[3].in_force and not history[2].in_force
    for earlier in (history[1], history[2]):
        assert earlier.counts_now is not None and not earlier.counts_now.screening
    assert history[2].counts_now is not None and history[2].counts_now.answers
    # a decision made now is v3's
    paper = store.list_papers()[0]
    flow.decide([(paper, "include", "manual", "fits the new criterion")], by=HUMAN)
    history = _by_version(flow)
    assert history[3].records.screening.people == 1
    assert history[1].records.screening.people == decided


def test_the_history_gives_counts_not_verdicts(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    _to_review(flow)
    (v1,) = protocol_history(flow.store)
    dumped = v1.model_dump(mode="json")
    assert set(dumped["records"]) == {"searches", "screening", "fulltext", "answers", "appraisals"}
    assert set(dumped["records"]["screening"]) == {"agent", "people"}
    assert "include" not in str(dumped["records"]) and "exclude" not in str(dumped["records"])
