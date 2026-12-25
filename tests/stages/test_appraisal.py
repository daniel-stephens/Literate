"""The appraisal stage with the fake runtime (issue #385, H8-5a): a design and one judgement per
item for every included study, quotes checked and repaired, and a person's say before approval."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from literate.core.appraisal import (
    APPRAISAL_AGENT,
    AppraisalError,
    appraisal_gate,
    confirm,
    confirm_study,
    current,
    needs_person,
    override,
    project_tool,
)
from literate.core.decisions import DecisionError
from literate.core.flow import ProjectFlow
from literate.core.machine import TransitionError
from literate.core.models import Decision, PageText, PaperRecord, Study
from literate.core.studies import studies
from literate.export.appraisal import APPRAISAL_COLUMNS, appraisal_csv, appraisal_table
from literate.runtime.base import Message
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate.stages.appraisal import (
    APPRAISAL_FAILED,
    APPRAISAL_REPAIRED,
    run_appraisal,
    tool_text,
)
from literate.stages.base import AGENT_RUN

HUMAN = "dana"
PAGES = {
    "a": [PageText(page=1, text="This is an empirical study of pair programming in industry.")],
    "b": [
        PageText(page=1, text="Our aim is to measure the effect of pair programming on defects.")
    ],
    "c": [PageText(page=1, text="We ran a controlled experiment with forty students.")],
}


def _decide(flow: ProjectFlow, paper: str, stage: str, value: str) -> None:
    flow.store.append(
        "decisions",
        Decision(
            paper_id=paper,
            stage=stage,
            decision=value,  # type: ignore[arg-type]
            criterion="I1",
            reason="because",
            confidence=1.0,
            by=HUMAN,
            protocol_version=0,
        ),
    )


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    return at_appraisal(tmp_path)


def at_appraisal(tmp_path: Path) -> ProjectFlow:
    """A systematic review at ``appraisal``: reports a and b are one study s1, c its own study,
    x excluded at full text."""
    flow = ProjectFlow.create(tmp_path, "sys", "Review", "systematic")
    flow.approve("project", by=HUMAN)
    for paper in ("a", "b", "c", "x"):
        flow.store.write_paper(PaperRecord(id=paper, title=f"Paper {paper}", source="upload"))
        flow.store.write_pages(paper, PAGES.get(paper, PAGES["c"]))
        _decide(flow, paper, "filter", "include")
        _decide(flow, paper, "filter.fulltext", "exclude" if paper == "x" else "include")
    flow.store.append(
        "studies", Study(study_id="s1", report_ids=["a", "b"], primary_report="a", by=HUMAN)
    )
    machine = flow.machine
    while machine.current_checkpoint != "appraisal":
        checkpoint = machine.current_checkpoint
        machine.start_drafting(checkpoint, by=HUMAN)
        machine.submit(checkpoint, by=HUMAN)
        machine.approve(checkpoint, by=HUMAN)
    return flow


def _output(study: str, **changes: Any) -> dict[str, Any]:
    """A valid se-quality-2008 output: s1 quotes from both its reports; 3 is not reported."""
    report, page_text = ("a", PAGES["a"]) if study == "s1" else ("c", PAGES["c"])
    second = "b" if study == "s1" else "c"
    judgements: dict[str, dict[str, Any]] = {
        "1": {
            "answer": "yes",
            "reason": "empirical",
            "quote": page_text[0].text[:40],
            "paper_id": report,
            "page": 1,
        },
        "2": {
            "answer": "yes",
            "reason": "aims stated",
            "quote": PAGES[second][0].text[:30],
            "paper_id": second,
            "page": 1,
        },
        "3": {"answer": "no", "reason": "the context is not reported"},
    }
    for n in range(4, 12):
        judgements[str(n)] = {"answer": "no", "reason": "not reported"}
    judgements.update(changes)
    return {
        "design": "controlled experiment",
        "design_reason": "participants were assigned to treatments",
        "judgements": [{"item_id": k, **v} for k, v in judgements.items()],
    }


Script = Callable[[str, int], dict[str, Any] | None]


def _run(
    flow: ProjectFlow, script: Script | None = None, *, budget: float = 5.0, **kw: Any
) -> tuple[Any, FakeRuntime]:
    """Run the stage; ``script(study, turn)`` gives each run's outputs (default: valid ones)."""
    tracker = CostTracker(flow.store, budget_usd=budget)

    def turn(messages: list[Message]) -> FakeTurn | None:
        text = messages[0].content or ""
        study = "s1" if "Report id: a" in text else "c"
        if text.startswith("Some quotes"):
            study = "repair:" + study
        output = (script or (lambda s, n: _output(s)))(
            study, sum(m.role == "assistant" for m in messages)
        )
        if output is None:
            return FakeTurn.failure("HTTP 500")
        return FakeTurn.final(output)

    runtime = FakeRuntime(turn, tracker, model=kw.pop("model", "fake-1"))
    return run_appraisal(flow, runtime, tracker, **kw), runtime


def test_each_study_gets_a_design_and_one_judgement_per_item(flow: ProjectFlow) -> None:
    outcome, runtime = _run(flow)
    assert outcome.ok and outcome.stop_reason == "completed" and outcome.appraised == 2
    assert len(runtime.tasks) == 2  # linked reports a and b are appraised once, as s1
    assert flow.machine.status == "awaiting_review"
    assert "Report id: a" in runtime.tasks[0].messages[0].content
    assert "Report id: b" in runtime.tasks[0].messages[0].content
    now = current(flow.store, project_tool(flow.store))
    assert sorted(now) == ["c", "s1"]
    for items in now.values():
        assert list(items) == [str(n) for n in range(1, 12)]
        assert all(r.by == APPRAISAL_AGENT and r.tool == "se-quality-2008" for r in items.values())
    s1 = now["s1"]
    assert s1["2"].paper_id == "b" and s1["2"].quote_check == "exact"  # quoted from its 2nd report
    assert s1["3"].quote is None and s1["3"].quote_check is None  # not reported: a draft
    assert studies(flow.store)["s1"].design == "controlled experiment"
    assert studies(flow.store)["s1"].report_ids == ["a", "b"]


def test_a_needed_quote_missing_gets_a_correction_turn(flow: ProjectFlow) -> None:
    def script(study: str, turn: int) -> dict[str, Any]:
        if turn == 0:  # "yes" needs a quote
            return _output(study, **{"4": {"answer": "yes", "reason": "fits"}})
        return _output(study)

    outcome, runtime = _run(flow, script)
    assert outcome.ok and len(runtime.tasks) == 2
    runs = [e for e in flow.store.read("events") if e.kind == AGENT_RUN]
    assert [e.data["turns"] for e in runs] == [2, 2]  # each corrected once, nothing failed
    assert current(flow.store, project_tool(flow.store))["c"]["4"].judgement == "no"


def test_not_reported_is_never_final_without_the_person(flow: ProjectFlow) -> None:
    _run(flow)
    with pytest.raises(TransitionError, match="not confirmed or overridden by a person"):
        flow.approve("appraisal", by=HUMAN)
    with pytest.raises(DecisionError):
        confirm(flow.store, "s1", "3", by=APPRAISAL_AGENT)
    confirmed, skipped = confirm_study(flow.store, "s1", by=HUMAN)
    assert len(confirmed) == 11 and skipped == []
    assert confirmed[0].confirms is not None and confirmed[0].by == HUMAN
    with pytest.raises(AppraisalError, match="needs a reason|already"):
        confirm(flow.store, "s1", "3", by=HUMAN)
    with pytest.raises(AppraisalError, match="needs a quote"):
        override(flow.store, "c", "4", judgement="yes", reason="it fits", by=HUMAN)
    made = override(
        flow.store,
        "c",
        "4",
        judgement="yes",
        reason="the design is justified",
        quote="We ran a controlled experiment",
        paper_id="c",
        page=1,
        by=HUMAN,
    )
    assert made.quote_check == "exact" and made.confirms is None
    assert "1 included" not in (appraisal_gate(flow.store, HUMAN) or "")
    confirm_study(flow.store, "c", by=HUMAN)
    assert appraisal_gate(flow.store, HUMAN) is None
    flow.approve("appraisal", by=HUMAN)
    assert flow.machine.current_checkpoint == "synthesis"


def test_a_failed_quote_is_repaired_or_left_for_the_person(flow: ProjectFlow) -> None:
    bad = {
        "answer": "yes",
        "reason": "fits",
        "quote": "Nothing like this is written",
        "paper_id": "c",
        "page": 1,
    }

    def script(study: str, turn: int) -> dict[str, Any] | None:
        if study == "c":
            return _output("c", **{"4": bad})
        if study == "repair:c":  # the repair fails too: the judgement stays not_found
            return {"judgements": [{"item_id": "4", **bad}]}
        return _output(study)

    outcome, _ = _run(flow, script)
    assert outcome.ok
    now = current(flow.store, project_tool(flow.store))
    assert now["c"]["4"].quote_check == "not_found"
    events = [e for e in flow.store.read("events") if e.kind == APPRAISAL_REPAIRED]
    assert events[0].data["items"][0]["replaced"] is False
    confirmed, skipped = confirm_study(flow.store, "c", by=HUMAN)
    assert skipped == ["4"] and len(confirmed) == 10  # a person opens a not-found quote
    confirm_study(flow.store, "s1", by=HUMAN)
    with pytest.raises(TransitionError, match="c 4"):
        flow.approve("appraisal", by=HUMAN)
    confirm(flow.store, "c", "4", by=HUMAN)  # the person looked at it
    flow.approve("appraisal", by=HUMAN)


def test_a_repair_with_a_quote_found_replaces_the_judgement(flow: ProjectFlow) -> None:
    bad = {
        "answer": "yes",
        "reason": "fits",
        "quote": "Nothing like this is written",
        "paper_id": "c",
        "page": 1,
    }
    good = {**bad, "quote": "We ran a controlled experiment"}

    def script(study: str, turn: int) -> dict[str, Any]:
        if study == "repair:c":
            return {"judgements": [{"item_id": "4", **good}]}
        return _output(study, **({"4": bad} if study == "c" else {}))

    _run(flow, script)
    record = current(flow.store, project_tool(flow.store))["c"]["4"]
    assert record.quote == "We ran a controlled experiment" and record.quote_check == "exact"


def test_sent_back_appraises_every_study_again_with_the_note(flow: ProjectFlow) -> None:
    _run(flow)
    confirm_study(flow.store, "s1", by=HUMAN)
    flow.send_back("appraisal", "Criterion 6: a comparison with a baseline counts", by=HUMAN)
    outcome, runtime = _run(flow)
    assert outcome.ok and outcome.appraised == 2
    assert "a comparison with a baseline counts" in runtime.tasks[0].system
    now = current(flow.store, project_tool(flow.store))
    assert all(r.by == APPRAISAL_AGENT for r in now["s1"].values())  # confirm again


def test_a_tool_error_fails_the_checkpoint_after_one_retry(flow: ProjectFlow) -> None:
    outcome, runtime = _run(flow, lambda s, n: None if s == "c" else _output(s))
    assert not outcome.ok and outcome.stop_reason == "unappraised"
    assert outcome.missing == ("c",) and len(runtime.tasks) == 3  # s1, c, c again
    assert flow.machine.status == "failed"
    failed = [e for e in flow.store.read("events") if e.kind == APPRAISAL_FAILED]
    assert [e.data["study_id"] for e in failed] == ["c", "c"]
    outcome, runtime = _run(flow)  # the next run appraises only the missing study
    assert outcome.ok and len(runtime.tasks) == 1


def test_items_not_judged_are_left_for_a_person(flow: ProjectFlow) -> None:
    def script(study: str, turn: int) -> dict[str, Any]:
        output = _output(study)
        if study == "c":
            output["judgements"] = output["judgements"][:5]  # items 6-11 missing
        return output

    outcome, runtime = _run(flow, script)
    assert outcome.ok and len(runtime.tasks) == 2  # kept, not retried
    tool = project_tool(flow.store)
    assert list(current(flow.store, tool)["c"]) == ["1", "2", "3", "4", "5"]
    left = needs_person(flow.store, tool)["c"]
    assert [g.item_id for g in left] == [str(n) for n in range(6, 12)]
    assert {g.reason for g in left} == {"not judged"}


def test_an_exceeded_budget_stops_the_run(flow: ProjectFlow) -> None:
    outcome, runtime = _run(flow, budget=0.0)
    assert not outcome.ok and outcome.stop_reason == "budget" and runtime.tasks == []
    assert outcome.missing == ("s1", "c") and flow.machine.status == "failed"


def test_the_appraisal_csv_and_table(flow: ProjectFlow) -> None:
    _run(flow)
    confirm_study(flow.store, "c", by=HUMAN)
    lines = appraisal_csv(flow.store).splitlines()
    assert lines[0] == ",".join(APPRAISAL_COLUMNS) and len(lines) == 1 + 2 * 11
    row = next(line for line in lines if line.startswith("s1,") and ",2," in line)
    assert ",yes,aims stated," in row and ",b,1,exact,appraisal-agent,draft" in row
    assert lines[-1].endswith(f",{HUMAN},final")
    table = appraisal_table(flow.store)
    assert table.splitlines()[0].startswith("| Study | Design | 1 | 2 |")
    assert "| s1 | controlled experiment | yes* |" in table


def test_the_tool_text_lists_answers_needing_quotes() -> None:
    from literate.core.appraisal_tools import load_tool

    text = tool_text(load_tool("mmat-2018"))
    assert '"yes" means Yes (requires a quote, its report id and page)' in text
    assert '"cant_tell" means Can\'t tell' in text and "needs a quote" not in text
    assert '- "1.1": ' in text
    assert "Category mixed: Mixed methods (with qualitative and one of rct" in text


# ---- every criterion of the chosen categories is asked for by rule (#395) ------------------------


def test_a_missing_criterion_gets_a_correction_turn(flow: ProjectFlow) -> None:
    """A flat tool: an output without items 6-11 is sent back naming the first one missing, and
    the corrected output leaves nothing for a person."""
    seen: list[str] = []
    tracker = CostTracker(flow.store, budget_usd=5.0)

    def turn(messages: list[Message]) -> FakeTurn:
        study = "s1" if "Report id: a" in (messages[0].content or "") else "c"
        output = _output(study)
        if study == "c" and not any(m.role == "assistant" for m in messages):
            output["judgements"] = output["judgements"][:5]
        elif study == "c":
            seen.append(str(messages[-1].tool_result))
        return FakeTurn.final(output)

    outcome = run_appraisal(flow, FakeRuntime(turn, tracker, model="fake-1"), tracker)
    assert outcome.ok
    assert len(seen) == 1 and "has no judgement for item 6, a criterion of the tool" in seen[0]
    tool = project_tool(flow.store)
    assert len(current(flow.store, tool)["c"]) == 11 and needs_person(flow.store, tool)["c"] == []


def _mmat(categories: list[str], items: dict[str, str]) -> str | None:
    from literate.core.appraisal import output_rules, output_schema
    from literate.core.appraisal_tools import load_tool
    from literate.runtime.base import check_submission

    tool = load_tool("mmat-2018")
    judgements = [
        {"item_id": i, "answer": a, "reason": "r"}
        | ({} if a == "cant_tell" else {"quote": "q", "paper_id": "a", "page": 1})
        for i, a in items.items()
    ]
    output = {
        "design": "d",
        "design_reason": "r",
        "categories": categories,
        "judgements": judgements,
    }
    return check_submission(output, output_schema(tool), output_rules(tool, ["a"]))


def test_the_rules_ask_for_each_chosen_categorys_criteria_unless_screening_stops() -> None:
    passed = {"S1": "yes", "S2": "yes"}
    rct = {f"2.{n}": "yes" for n in range(1, 6)}
    qualitative = {f"1.{n}": "cant_tell" for n in range(1, 6)}
    assert _mmat(["rct"], passed | rct) is None
    # one criterion of the chosen category missing: named
    short = {k: v for k, v in rct.items() if k != "2.4"}
    assert "has no judgement for item 2.4, a criterion of category rct" in (
        _mmat(["rct"], passed | short) or ""
    )
    # two categories chosen: both are asked for; a category not chosen is not
    assert "a criterion of category qualitative" in (
        _mmat(["rct", "qualitative"], passed | rct) or ""
    )
    assert _mmat(["rct", "qualitative"], passed | rct | qualitative) is None
    # screening stops the appraisal: no criterion is asked for
    assert _mmat(["rct"], {"S1": "no", "S2": "yes"}) is None
    assert _mmat(["rct"], {"S1": "cant_tell", "S2": "yes"}) is None
    # a screening item passed is no stop
    assert "a criterion of category rct" in (_mmat(["rct"], passed) or "")


def test_a_stop_group_of_two_items_stops_only_when_both_fail() -> None:
    """The flat tool's group of items 2 and 3: both "no" and nothing more is asked for; one of
    them alone and the criteria are."""
    from literate.core.appraisal import output_rules, output_schema
    from literate.core.appraisal_tools import load_tool
    from literate.runtime.base import check_submission

    tool = load_tool("se-quality-2008")
    assert ("2", "3") in tool.screening.stop_groups  # type: ignore[union-attr]

    def problem(answers: dict[str, str]) -> str | None:
        judgements = [
            {"item_id": i, "answer": a, "reason": "r"}
            | ({"quote": "q", "paper_id": "a", "page": 1} if a == "yes" else {})
            for i, a in answers.items()
        ]
        output = {"design": "d", "design_reason": "r", "judgements": judgements}
        return check_submission(output, output_schema(tool), output_rules(tool, ["a"]))

    assert problem({"1": "yes", "2": "no", "3": "no"}) is None
    one = problem({"1": "yes", "2": "yes", "3": "no"}) or ""
    assert "has no judgement for item 4, a criterion of the tool" in one
    assert "each by its id exactly as written" in one


# ---- MMAT end to end on the fake runtime (#395 R1-2) ---------------------------------------------


def test_mmat_end_to_end_a_mixed_study_and_one_screened_out(
    flow: ProjectFlow, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A project appraised with MMAT 2018: study s1 is mixed methods (with its qualitative and
    randomized parts), so it is judged on the screening items and three categories' criteria;
    study c fails screening item S1, so nothing after the screening is judged or expected."""
    import csv
    import io

    from literate.core import appraisal as core_appraisal
    from literate.core.appraisal_tools import load_tool

    mmat = load_tool("mmat-2018")
    monkeypatch.setattr(core_appraisal, "load_tool", lambda name: mmat)
    assert project_tool(flow.store).id == "mmat-2018"
    chosen = ["mixed", "qualitative", "rct"]
    criteria = [f"{n}.{m}" for n in (1, 2, 5) for m in range(1, 6)]

    def judged(item: str, answer: str, report: str) -> dict[str, Any]:
        quote = PAGES[report][0].text[:30]
        return {
            "item_id": item,
            "answer": answer,
            "reason": f"{item} is {answer}",
            "quote": quote,
            "paper_id": report,
            "page": 1,
        }

    def script(study: str, turn: int) -> dict[str, Any]:
        if study == "s1":
            items = [judged("S1", "yes", "a"), judged("S2", "yes", "b")]
            items += [judged(i, "no" if i == "2.3" else "yes", "a") for i in criteria]
            return {
                "design": "mixed methods with a randomized trial",
                "design_reason": "interviews and a trial are reported",
                "categories": chosen,
                "judgements": items,
            }
        return {
            "design": "opinion paper",
            "design_reason": "no research question is stated",
            "categories": ["descriptive"],
            "judgements": [judged("S1", "no", "c"), judged("S2", "yes", "c")],
        }

    outcome, runtime = _run(flow, script)
    assert outcome.ok and len(runtime.tasks) == 2  # no repair, no retry
    turns = [e.data["turns"] for e in flow.store.read("events") if e.kind == AGENT_RUN]
    assert turns == [1, 1]  # and no correction turn: the rules took both outputs as given
    now = current(flow.store, mmat)
    assert list(now["s1"]) == ["S1", "S2", *criteria]
    assert {i: a.category for i, a in now["s1"].items() if "." in i} == {
        i: {"1": "qualitative", "2": "rct", "5": "mixed"}[i[0]] for i in criteria
    }
    assert now["s1"]["2.3"].judgement == "no" and now["s1"]["S1"].category is None
    assert list(now["c"]) == ["S1", "S2"]  # stopped at screening: the criteria are not gaps
    assert needs_person(flow.store, mmat) == {"s1": [], "c": []}
    rows = list(csv.DictReader(io.StringIO(appraisal_csv(flow.store))))
    assert [r["item_id"] for r in rows if r["study_id"] == "s1"] == ["S1", "S2", *criteria]
    assert [r["item_id"] for r in rows if r["study_id"] == "c"] == ["S1", "S2"]
    assert {r["tool"] for r in rows} == {"mmat-2018 (2018)"}
    s1 = {r["item_id"]: r for r in rows if r["study_id"] == "s1"}
    assert (s1["5.1"]["category"], s1["1.1"]["category"], s1["S1"]["category"]) == (
        "mixed",
        "qualitative",
        "",
    )
    assert s1["2.3"]["judgement"] == "no" and s1["S1"]["reports"] == "a; b"
    assert (s1["S1"]["paper_id"], s1["S2"]["paper_id"]) == ("a", "b")  # a quote from each report
