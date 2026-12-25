"""The protocol's versions and what each stage did under each (H13-7a)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from literate.core.amend import amend_protocol
from literate.core.flow import ProjectFlow
from literate.core.models import Answer, Appraisal, SearchRun
from literate.core.protocol import Protocol, protocol_to_yaml
from literate.core.protocol_history import VersionHistory, protocol_history
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate.stages.scoping import run_scoping
from tests.core.test_h8_contract import _decision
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
    for run_id, kind, status in (
        ("r-full", "full", "ok"),
        ("r-pilot", "pilot", "ok"),
        ("r-skipped", "full", "skipped"),  # no API key: it did not run
        ("r-failed", "full", "failed"),
    ):
        store.write_search_run(
            SearchRun(
                run_id=run_id,
                database="arxiv",
                query="q",
                protocol_version=1,
                kind=kind,  # type: ignore[arg-type]
                status=status,  # type: ignore[arg-type]
            )
        )
    decided = len(store.read("decisions"))
    (v1,) = protocol_history(store)
    assert (v1.records.screening.people, v1.records.screening.agent) == (decided, 0)
    assert (v1.records.answers.agent, v1.records.answers.people) == (3, 0)
    assert v1.records.searches == 1  # not the pilot count, nor a run skipped or failed
    assert v1.records.fulltext.people == 0 and v1.records.appraisals.agent == 0

    # an amendment of Q2: v2 is in force; v1's screening stands, and of its answers only Q2's
    # no longer count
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
    # answers carry over question by question: only Q2 changed, so Q1's and Q3's still count
    assert v1.counts_now is not None and v1.counts_now.screening
    assert (v1.counts_now.answers, v1.counts_now.questions) == ("some", ("Q1", "Q3"))
    assert v2.counts_now is not None and v2.counts_now.screening
    assert (v2.counts_now.answers, v2.counts_now.questions) == ("all", ("Q1", "Q2", "Q3"))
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
    assert history[2].counts_now is not None and history[2].counts_now.answers == "all"
    assert history[1].counts_now is not None and history[1].counts_now.answers == "some"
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


def test_answers_carry_over_question_by_question(tmp_path: Path) -> None:
    # review of #702, R1-1: the rule is per question, not all or nothing
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    _to_review(flow)
    questions = [q.model_dump() for q in PROTOCOL.questions]
    # a question is added: every answer under v1 still counts
    added = [*questions, {"id": "Q4", "text": "Which model sizes?", "answer_type": "text"}]
    amend_protocol(flow, _text(questions=added), "Sizes too.", by=HUMAN)
    v1 = _by_version(flow)[1]
    assert v1.counts_now is not None
    assert (v1.counts_now.answers, v1.counts_now.questions) == ("all", ("Q1", "Q2", "Q3"))
    # every question is reworded: none does
    reworded = [{**q, "text": q["text"] + " (as reported)"} for q in added]
    amend_protocol(flow, _text(questions=reworded), "As reported.", by=HUMAN)
    history = _by_version(flow)
    for earlier in (history[1], history[2]):
        assert earlier.counts_now is not None
        assert (earlier.counts_now.answers, earlier.counts_now.questions) == ("none", ())
    assert history[3].counts_now is not None and history[3].counts_now.answers == "all"
    assert history[3].counts_now.questions == ("Q1", "Q2", "Q3", "Q4")


def test_each_stages_records_are_split_by_version_and_by_who_made_them(tmp_path: Path) -> None:
    # review of #702, R1-2: non-zero counts for every stage, the agent's and people's apart
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    _to_review(flow)
    store = flow.store
    before = protocol_history(store)[0].records
    added = [q.model_dump() for q in PROTOCOL.questions]
    added.append({"id": "Q4", "text": "Which model sizes?", "answer_type": "text"})
    amend_protocol(flow, _text(questions=added), "Sizes too.", by=HUMAN)  # a real second version
    made = {  # version -> stage -> (by the agent, by people)
        1: {"screening": (2, 0), "fulltext": (1, 2), "answers": (0, 3), "appraisals": (2, 1)},
        2: {"screening": (1, 1), "fulltext": (3, 0), "answers": (2, 1), "appraisals": (0, 2)},
    }
    agents = {
        "screening": "filter-agent",
        "fulltext": "fulltext-agent",
        "answers": "review-agent",
        "appraisals": "appraisal-agent",
    }
    for version, stages in made.items():
        for stage, (by_agent, by_people) in stages.items():
            for by in [agents[stage]] * by_agent + [HUMAN] * by_people:
                if stage in ("screening", "fulltext"):
                    where = "filter" if stage == "screening" else "filter.fulltext"
                    record = _decision("p-long", where, "include", by)
                    store.append(
                        "decisions", record.model_copy(update={"protocol_version": version})
                    )
                elif stage == "answers":
                    store.append(
                        "answers",
                        Answer(
                            paper_id="p-long",
                            question_id="Q1",
                            answer="LongBench",
                            found=False,
                            by=by,
                            protocol_version=version,
                        ),
                    )
                else:
                    store.append(
                        "appraisals",
                        Appraisal(
                            id=f"ap-{version}-{by}-{len(store.read('appraisals'))}",
                            study_id="p-long",
                            paper_id="p-long",
                            tool="se-quality-2008",
                            tool_version="1",
                            item_id="1",
                            judgement="no",
                            reason="not reported",
                            by=by,
                            protocol_version=version,
                        ),
                    )
    v1 = protocol_history(store)[0].records
    assert (v1.screening.agent, v1.screening.people) == (2, before.screening.people)
    assert (v1.fulltext.agent, v1.fulltext.people) == (1, 2)
    assert (v1.answers.agent, v1.answers.people) == (0, 3)
    assert (v1.appraisals.agent, v1.appraisals.people) == (2, 1)
    # the records made under v2 are counted under it alone
    v2 = protocol_history(store)[1].records
    assert (v2.screening.agent, v2.screening.people) == (1, 1)
    assert (v2.fulltext.agent, v2.fulltext.people) == (3, 0)
    assert (v2.answers.agent, v2.answers.people) == (2, 1)
    assert (v2.appraisals.agent, v2.appraisals.people) == (0, 2)
