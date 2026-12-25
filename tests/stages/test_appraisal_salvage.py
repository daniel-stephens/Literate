"""Appraisal keeps what it can (issue #427, H8-10): valid items are kept when others fail, a
person judges the items the agent could not, the failure names the real error, and a person can
correct a study's design."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from literate.core.appraisal import (
    APPRAISAL_NEEDS_PERSON,
    AppraisalError,
    appraisal_gate,
    confirm,
    confirm_study,
    correct_design,
    current,
    item_id_of,
    needs_person,
    override,
    project_tool,
)
from literate.core.decisions import DecisionError
from literate.core.flow import ProjectFlow
from literate.core.studies import studies
from literate.export.appraisal import appraisal_csv, appraisal_table
from literate.export.methods import methods
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate.stages.appraisal import APPRAISAL_FAILED, appraise_study
from tests.stages.test_appraisal import HUMAN, _output, _run, at_appraisal

NO_QUOTE = {"answer": "yes", "reason": "it is of value"}


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    return at_appraisal(tmp_path)


def _salvaged(study: str, turn: int) -> dict[str, Any]:
    """c: item 11 a "yes" without its quote, item 10 a literal label, ids written as Q<n>."""
    output = _output(study)
    if study == "c":
        output = _output(
            study, **{"11": NO_QUOTE, "10": {"answer": "needs a quote", "reason": "r"}}
        )
        for j in output["judgements"]:
            j["item_id"] = "Q" + j["item_id"]
    return output


def test_one_item_without_its_quote_keeps_the_others(flow: ProjectFlow) -> None:
    outcome, runtime = _run(flow, _salvaged)
    assert (
        outcome.ok
        and outcome.stop_reason == "completed"
        and flow.machine.status == ("awaiting_review")
    )
    assert len(runtime.tasks) == 2  # every turn was refused, yet c is not retried
    tool = project_tool(flow.store)
    kept = current(flow.store, tool)["c"]
    assert sorted(kept, key=int) == [str(n) for n in range(1, 10)]  # Q1 read as 1
    left = {g.item_id: g.reason for g in needs_person(flow.store, tool)["c"]}
    assert set(left) == {"10", "11"}
    assert "needs a quote" in left["11"] and "is not one of" in left["10"]
    event = next(e for e in flow.store.read("events") if e.kind == APPRAISAL_NEEDS_PERSON)
    assert event.data["study_id"] == "c" and len(event.data["items"]) == 2
    assert studies(flow.store)["c"].design == "controlled experiment"
    assert not [e for e in flow.store.read("events") if e.kind == APPRAISAL_FAILED]


def test_a_salvaged_study_reports_completed_with_the_runtimes_refusal(flow: ProjectFlow) -> None:
    tracker = CostTracker(flow.store, budget_usd=5.0)
    runtime = FakeRuntime(lambda messages: FakeTurn.final(_salvaged("c", 0)), tracker)
    flow.start_drafting("appraisal", by=HUMAN)
    outcome = appraise_study(flow, runtime, tracker, studies(flow.store)["c"])
    assert outcome.ok and outcome.stop_reason == "completed" and outcome.needs_person == 2
    assert outcome.reason is not None and "the runtime refused the output" in outcome.reason


def test_a_person_judges_an_item_the_agent_left_and_the_gate_counts_it(
    flow: ProjectFlow,
) -> None:
    _run(flow, _salvaged)
    for study in ("s1", "c"):
        confirm_study(flow.store, study, by=HUMAN)
    refusal = appraisal_gate(flow.store, HUMAN) or ""
    assert "2 judgements" in refusal and "c 10 (not judged by the agent)" in refusal
    with pytest.raises(AppraisalError, match="give your own judgement"):
        confirm(flow.store, "c", "11", by=HUMAN)
    with pytest.raises(AppraisalError, match="needs a quote"):
        override(flow.store, "c", "11", judgement="yes", reason="valuable", by=HUMAN)
    with pytest.raises(DecisionError):
        override(flow.store, "c", "11", judgement="no", reason="r", by="appraisal-agent")
    with pytest.raises(AppraisalError, match="no current appraisal of 1.1"):
        override(flow.store, "c", "1.1", judgement="no", reason="r", by=HUMAN)
    made = override(
        flow.store,
        "c",
        "11",
        judgement="yes",
        reason="the authors discuss practical value",
        quote="We ran a controlled experiment",
        paper_id="c",
        page=1,
        by=HUMAN,
    )
    assert made.quote_check == "exact" and made.category is None
    no = override(flow.store, "c", "10", judgement="no", reason="not discussed", by=HUMAN)
    assert no.paper_id == "c" and no.quote is None
    tool = project_tool(flow.store)
    assert needs_person(flow.store, tool)["c"] == []
    assert current(flow.store, tool)["c"]["11"].by == HUMAN
    assert appraisal_gate(flow.store, HUMAN) is None
    flow.approve("appraisal", by=HUMAN)


def test_the_exports_show_an_item_left_for_a_person(flow: ProjectFlow) -> None:
    _run(flow, _salvaged)
    rows = [
        line for line in appraisal_csv(flow.store).splitlines() if line.endswith("needs_person")
    ]
    assert len(rows) == 2 and rows[0].startswith("c,c,controlled experiment,")
    assert "| c | controlled experiment |" in appraisal_table(flow.store)


def test_an_output_with_no_valid_item_is_retried_with_the_real_error(flow: ProjectFlow) -> None:
    runs = {"c": 0}

    def script(study: str, turn: int) -> dict[str, Any]:
        output = _output(study)
        runs["c"] += study == "c" and turn == 0
        if study == "c" and runs["c"] == 1:  # the first run's turns: every id unknown
            for j in output["judgements"]:
                j["item_id"] = "criterion-x" + j["item_id"]
        return output

    outcome, runtime = _run(flow, script)
    assert outcome.ok and len(runtime.tasks) == 3
    failed = next(e for e in flow.store.read("events") if e.kind == APPRAISAL_FAILED)
    assert "no item kept: 1: not judged" in failed.data["reason"]
    assert "not items of this study" in failed.data["reason"]
    retry = runtime.tasks[-1].messages[0].content or ""
    assert "Your last submission was refused: invalid_output: no item kept" in retry
    assert needs_person(flow.store, project_tool(flow.store))["c"] == []


def test_a_retry_with_a_design_but_no_valid_item_leaves_every_item_to_a_person(
    flow: ProjectFlow,
) -> None:
    def script(study: str, turn: int) -> dict[str, Any]:
        output = _output(study)
        if study == "c":
            output["judgements"] = [{"item_id": "Q99", "answer": "no", "reason": "r"}]
        return output

    outcome, runtime = _run(flow, script)
    assert outcome.ok and len(runtime.tasks) == 3  # s1, c, c kept on the retry
    assert studies(flow.store)["c"].design == "controlled experiment"
    tool = project_tool(flow.store)
    left = needs_person(flow.store, tool)["c"]
    assert [g.item_id for g in left] == [str(n) for n in range(1, 12)]
    assert current(flow.store, tool)["c"] == {}
    confirm_study(flow.store, "s1", by=HUMAN)
    assert "11 judgements" in (appraisal_gate(flow.store, HUMAN) or "")
    for n in range(1, 12):
        override(flow.store, "c", str(n), judgement="no", reason="not reported", by=HUMAN)
    assert appraisal_gate(flow.store, HUMAN) is None


def test_an_unreadable_study_is_left_whole_to_a_person(flow: ProjectFlow) -> None:
    def script(study: str, turn: int) -> dict[str, Any]:
        output = _output(study)
        if study == "c":
            del output["design"]
        return output

    outcome, runtime = _run(flow, script)
    assert outcome.ok and len(runtime.tasks) == 3
    reasons = [e.data["reason"] for e in flow.store.read("events") if e.kind == APPRAISAL_FAILED]
    assert reasons and "'design' is a required property" in reasons[0]
    tool = project_tool(flow.store)
    left = needs_person(flow.store, tool)["c"]
    assert [g.item_id for g in left] == [str(n) for n in range(1, 12)]
    assert "'design' is a required property" in left[0].reason
    assert current(flow.store, tool)["c"] == {}
    for n in range(1, 12):
        override(flow.store, "c", str(n), judgement="no", reason="not reported", by=HUMAN)
    confirm_study(flow.store, "s1", by=HUMAN)
    assert appraisal_gate(flow.store, HUMAN) is None


def test_the_failure_names_each_studys_real_reason(flow: ProjectFlow) -> None:
    outcome, _ = _run(flow, lambda s, n: None if s == "c" else _output(s))
    assert not outcome.ok and outcome.reason is not None
    assert "(c: error: HTTP 500)" in outcome.reason
    assert "page text" not in outcome.reason
    flow.store.write_pages("c", [])
    outcome, _ = _run(flow)
    assert outcome.reason is not None and "No page text for c: " in outcome.reason


def test_a_person_corrects_a_studys_design(flow: ProjectFlow) -> None:
    _run(flow)
    with pytest.raises(AppraisalError, match="needs a reason"):
        correct_design(flow.store, "c", design="case study", reason=" ", by=HUMAN)
    with pytest.raises(AppraisalError, match="not an included study"):
        correct_design(flow.store, "x", design="case study", reason="r", by=HUMAN)
    with pytest.raises(DecisionError):
        correct_design(flow.store, "c", design="case study", reason="r", by="appraisal-agent")
    study = correct_design(
        flow.store, "c", design="  case   study ", reason="one team, no control group", by=HUMAN
    )
    assert study.design == "case study" and study.by == HUMAN
    assert studies(flow.store)["c"].design_reason == "one team, no control group"
    assert ',case study,"one team, no control group",' in appraisal_csv(flow.store)
    assert "| c | case study |" in appraisal_table(flow.store)
    text, _ = methods(flow.store)
    assert "Study designs corrected by a person" in text and "c: case study" in text
    line = next(x for x in text.splitlines() if x.startswith("Study designs corrected by a person"))
    assert "(`c: case study`)" in line  # only c: s1's link record is not a correction
    flow.send_back("appraisal", "appraise again", by=HUMAN)
    _run(flow)  # the agent's new design replaces the correction
    assert "Study designs corrected by a person" not in methods(flow.store)[0]


@pytest.mark.parametrize(
    ("given", "expected"),
    [("1", "1"), ("Q1", "1"), ("q 11", "11"), ("Item 3", "3"), ("Q1.1", "1.1"), ("Q99", None)],
)
def test_item_ids_with_a_prefix_are_read(given: str, expected: str | None) -> None:
    assert item_id_of(given, {"1", "3", "11", "1.1"}) == expected


def test_a_study_with_no_page_text_is_named_with_what_to_do(flow: ProjectFlow) -> None:
    """#395 R1-3: such a study cannot be appraised by any run, so the run and the approval
    refusal both name it and say how a person gets past it."""
    from literate.core.appraisal import NO_TEXT_REMEDY
    from literate.core.models import PageText

    assert "Upload a report's full text" in NO_TEXT_REMEDY
    assert "mark its reports not retrieved" in NO_TEXT_REMEDY
    # nothing run yet: the plain refusal, with no remedy that does not apply
    waiting = appraisal_gate(flow.store, HUMAN) or ""
    assert waiting == "2 included studies are not appraised (s1, c)"
    flow.store.write_pages("c", [PageText(page=1, text="   ")])  # only white space: no text
    # some cannot be appraised and others are only waiting: both are said
    mixed = appraisal_gate(flow.store, HUMAN) or ""
    assert mixed == (
        "1 included studies cannot be appraised: no report of theirs has page text (c). "
        + NO_TEXT_REMEDY
        + " 1 more are not appraised yet (s1)."
    )
    outcome, _ = _run(flow)
    assert not outcome.ok and outcome.reason == (
        "unappraised: 1 of 2 included studies have no appraisal. No page text for c: "
        + NO_TEXT_REMEDY
    )
    refusal = appraisal_gate(flow.store, HUMAN) or ""
    assert refusal == (
        "1 included studies cannot be appraised: no report of theirs has page text (c). "
        + NO_TEXT_REMEDY
    )
    # the first remedy: the text arrives, the run appraises it, and the gate moves on to the
    # judgements a person has yet to confirm
    flow.store.write_pages("c", [PageText(page=1, text="We ran a controlled experiment.")])
    flow.machine.start_drafting("appraisal", by=HUMAN)
    assert _run(flow)[0].ok
    assert "not confirmed or overridden" in (appraisal_gate(flow.store, HUMAN) or "")


def test_marking_the_report_not_retrieved_takes_the_study_out(flow: ProjectFlow) -> None:
    """#395 R1-3, the second remedy, taken from ``appraisal``: back to full-text screening, the
    report marked not retrieved, forward again; the study no longer blocks the appraisal."""
    from literate.core.appraisal import included_studies
    from literate.core.fulltext import decide_fulltext, record_retrieval
    from literate.core.models import PageText

    flow.store.write_pages("c", [PageText(page=1, text="")])
    assert "(c)" in (appraisal_gate(flow.store, HUMAN) or "")
    flow.go_back("filter.fulltext", "study c has no text to appraise", by=HUMAN)
    # excluding it there is refused while it waits for its PDF: why the remedy does not say so
    with pytest.raises(Exception, match="waiting for its full text"):
        decide_fulltext(flow.store, "c", "exclude", "other", "no text", HUMAN)
    record_retrieval(flow.store, "c", "not_retrieved", "no copy could be had", HUMAN)
    machine = flow.machine
    while machine.current_checkpoint != "appraisal":
        checkpoint = machine.current_checkpoint
        if machine.status != "awaiting_review":  # going back left full text awaiting review
            if machine.status != "drafting":
                machine.start_drafting(checkpoint, by=HUMAN)
            machine.submit(checkpoint, by=HUMAN)
        machine.approve(checkpoint, by=HUMAN)
    assert [s.study_id for s in included_studies(flow.store)] == ["s1"]
    assert appraisal_gate(flow.store, HUMAN) == "1 included studies are not appraised (s1)"
    assert _run(flow)[0].ok


def test_the_runs_failure_keeps_the_remedy_and_the_other_reasons_within_the_limit(
    flow: ProjectFlow,
) -> None:
    """The stored failure is cut to the tools' error length: the remedy is said once and
    survives the cut, at most three textless studies are named, and another study's real
    reason is still there."""
    from literate.core.appraisal import NO_TEXT_REMEDY
    from literate.core.models import PageText
    from literate.stages.appraisal import unappraised_reason
    from literate.tools.registry import MAX_ERROR_CHARS, shorten

    textless = [f"p-{n:012x}" for n in (0xA1B2C3, 0xD4E5F6, 0x0718293A, 0x4B5C6D7E)]  # 14 chars
    broken = "p-9f8e7d6c5b4a"
    text = unappraised_reason(
        9, [textless[0], broken, *textless[1:]], textless, {broken: "error: HTTP 500"}
    )
    assert len(text) <= MAX_ERROR_CHARS and shorten(text) == text  # nothing is cut
    assert text.count(NO_TEXT_REMEDY) == 1
    assert f"No page text for {', '.join(textless[:3])} and 1 more: " in text
    assert text.endswith(f"Others ({broken}: error: HTTP 500)")
    # with no textless study the message is as it was
    assert unappraised_reason(2, ["c"], [], {"c": "error: HTTP 500"}) == (
        "unappraised: 1 of 2 included studies have no appraisal (c: error: HTTP 500)"
    )
    # through the stage: c has no text and s1 fails for its own reason
    flow.store.write_pages("c", [PageText(page=1, text="")])
    outcome, _ = _run(flow, lambda s, n: None)
    assert outcome.reason == (
        "unappraised: 2 of 2 included studies have no appraisal. No page text for c: "
        + NO_TEXT_REMEDY
        + " Others (s1: error: HTTP 500)"
    )


def test_a_capped_run_still_names_a_textless_study_it_did_not_reach(flow: ProjectFlow) -> None:
    """#817: with ``max_studies`` the run stops at the cap; a study with no page text further
    down the list is named with the remedy all the same, not as "not tried in this run"."""
    from literate.core.appraisal import NO_TEXT_REMEDY, included_studies
    from literate.core.models import PageText, PaperRecord
    from tests.stages.test_appraisal import _decide

    flow.store.write_paper(PaperRecord(id="d", title="Paper d", source="upload"))
    flow.store.write_pages("d", [PageText(page=1, text="")])
    for stage in ("filter", "filter.fulltext"):
        _decide(flow, "d", stage, "include")
    assert [s.study_id for s in included_studies(flow.store)] == ["s1", "c", "d"]
    outcome, runtime = _run(flow, max_studies=1)  # s1 is appraised; the cap stops before c
    assert len(runtime.tasks) == 1 and outcome.reason == (
        "unappraised: 2 of 3 included studies have no appraisal. No page text for d: "
        + NO_TEXT_REMEDY
        + " Others (c: not tried in this run)"
    )
