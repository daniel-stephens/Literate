"""Appraisals of a study whose links changed (#772, #801): a relink after a send-back from
appraisal leaves the study's old judgements behind, the study is appraised again, and a person's
own judgement comes back as the earlier one beside the new draft."""

from __future__ import annotations

from pathlib import Path

from literate.core.appraisal import (
    appraisal_gate,
    current,
    earlier,
    included_studies,
    override,
    project_tool,
)
from literate.core.fulltext import unlink_reports
from literate.export.appraisal import appraisal_csv
from tests.stages.test_appraisal import HUMAN, _run, at_appraisal


def _forward_to_appraisal(flow) -> None:  # type: ignore[no-untyped-def]
    machine = flow.machine
    while machine.current_checkpoint != "appraisal":
        checkpoint = machine.current_checkpoint
        if machine.status != "awaiting_review":
            if machine.status != "drafting":
                machine.start_drafting(checkpoint, by=HUMAN)
            machine.submit(checkpoint, by=HUMAN)
        machine.approve(checkpoint, by=HUMAN)


def test_a_relinked_studys_appraisals_are_left_behind_and_it_is_appraised_again(
    tmp_path: Path,
) -> None:
    flow = at_appraisal(tmp_path)  # study s1: reports a and b; c on its own
    store = flow.store
    tool = project_tool(store)
    assert _run(flow)[0].ok
    override(store, "s1", "4", judgement="no", reason="my own reading", by=HUMAN)
    before_c = current(store, tool)["c"]
    # sent back to full text, the person takes b out of s1: s1 is now report a alone
    flow.go_back("filter.fulltext", "b is a different study", by=HUMAN)
    unlink_reports(store, ["b"], by=HUMAN)
    _forward_to_appraisal(flow)
    # no judgement is shown or exported under a study it was not made for
    now = current(store, tool)
    assert "s1" not in now and now["c"] == before_c  # c's links did not change: it stands
    assert sorted(s.study_id for s in included_studies(store)) == ["b", "c", "s1"]
    assert "not appraised (s1, b)" in (appraisal_gate(store, HUMAN) or "")
    rows = appraisal_csv(store).splitlines()[1:]
    assert not any(row.startswith("s1,") for row in rows)
    # nor counted by the exports or the cost estimate (R1-3, R1-5)
    from literate.core.cost_estimate import _appraised
    from literate.export.methods import methods
    from literate.export.prisma2020 import _facts

    assert methods(store)[1]["appraisal.studies"] == "1"  # c alone
    assert _facts(store).appraised == ("c",)
    assert _appraised(store) == 1
    # the next run appraises s1 and b again, and leaves c
    outcome, runtime = _run(flow)
    assert outcome.ok and len(runtime.tasks) == 2
    after = current(store, tool)
    assert after["c"] == before_c and set(after) == {"s1", "b", "c"}
    assert all(r.reports == ["a"] for r in after["s1"].values())
    # the person's own judgement on the old s1 comes back as the earlier one, the agent's do not
    old = earlier(store, tool)["s1"]
    assert set(old) == {"4"} and old["4"].reason == "my own reading" and old["4"].by == HUMAN


def test_a_record_from_before_772_counts_while_its_report_is_the_studys() -> None:
    """Older records have no ``reports``: one counts while the report it was read from is still
    one of the study's."""
    from datetime import UTC, datetime

    from literate.core.appraisal import made_for
    from literate.core.models import Appraisal

    def record(**changes: object) -> Appraisal:
        base = {"id": "r1:1", "study_id": "s1", "paper_id": "a", "tool": "t", "tool_version": "1"}
        fields = {**base, "item_id": "1", "judgement": "no", "reason": "r", "by": "dana"}
        return Appraisal(**{**fields, **changes}, time=datetime(2026, 1, 1, tzinfo=UTC))  # type: ignore[arg-type]

    now = {"s1": frozenset({"a", "b"}), "c": frozenset({"c"})}
    assert made_for(record(), now)  # old record, its report still in the study
    assert not made_for(record(paper_id="z"), now)  # its report left the study
    assert made_for(record(reports=["b", "a"]), now)  # same reports, any order
    assert not made_for(record(reports=["a"]), now)  # b was linked since
    assert not made_for(record(study_id="gone"), now)  # no such study now


def _forward(flow) -> None:  # type: ignore[no-untyped-def]
    _forward_to_appraisal(flow)


def test_a_study_left_whole_to_a_person_is_appraised_again_after_a_relink(tmp_path: Path) -> None:
    """R1-1: the agent's output for s1 is refused twice, so s1 is left whole to a person: a run
    with a gaps event and no agent records. That event notes the study's reports, so after a relink
    the run is stale, s1 is appraised again, and the person's judgement comes back as earlier."""
    from typing import Any

    from tests.stages.test_appraisal import _output

    flow = at_appraisal(tmp_path)
    store = flow.store
    tool = project_tool(store)

    def broken(study: str, turn: int) -> dict[str, Any]:
        output = _output(study)
        if study == "s1":
            del output["design"]
        return output

    assert _run(flow, broken)[0].ok
    assert current(store, tool)["s1"] == {}  # every item is the person's to judge
    override(store, "s1", "4", judgement="no", reason="my own reading", by=HUMAN)
    flow.go_back("filter.fulltext", "b is a different study", by=HUMAN)
    unlink_reports(store, ["b"], by=HUMAN)
    _forward(flow)
    assert "s1" not in current(store, tool)
    assert "not appraised (s1, b)" in (appraisal_gate(store, HUMAN) or "")
    assert _run(flow)[0].ok
    old = earlier(store, tool)["s1"]
    assert old["4"].reason == "my own reading" and old["4"].by == HUMAN


def test_an_older_run_with_one_stale_record_is_stale_as_a_whole(tmp_path: Path) -> None:
    """R1-2: records from before #772 have no reports; one read from b makes the run stale when b
    leaves the study, though the record read from a would still count on its own."""
    from literate.core.appraisal import runs
    from literate.core.models import Appraisal

    flow = at_appraisal(tmp_path)
    store = flow.store
    tool = project_tool(store)
    for item, paper in (("1", "a"), ("2", "b")):
        store.append(
            "appraisals",
            Appraisal(
                id=f"old:{item}",
                study_id="s1",
                paper_id=paper,
                tool=tool.id,
                tool_version=tool.version,
                item_id=item,
                judgement="no",
                reason="from before #772",
                by="appraisal-agent",
            ),
        )
    assert "s1" in runs(store, tool)
    flow.go_back("filter.fulltext", "b is a different study", by=HUMAN)
    unlink_reports(store, ["b"], by=HUMAN)
    assert "s1" not in runs(store, tool)  # not half a run: none of it stands


def test_where_two_judgements_meet_the_studys_own_wins(tmp_path: Path) -> None:
    """R1-4: a judgement made under the study's own id wins over one a relink brought to it."""
    from literate.core.fulltext import link_reports

    flow = at_appraisal(tmp_path)  # s1: a and b; c on its own
    store = flow.store
    tool = project_tool(store)
    assert _run(flow)[0].ok
    override(store, "c", "4", judgement="no", reason="c's own", by=HUMAN)
    override(store, "s1", "4", judgement="no", reason="s1's", by=HUMAN)  # the newer one
    flow.go_back("filter.fulltext", "c is part of s1's study", by=HUMAN)
    link_reports(store, ["c", "a", "b"], primary="c", by=HUMAN)  # c's study takes in s1's reports
    _forward(flow)
    assert _run(flow)[0].ok
    old = earlier(store, tool)
    assert old["c"]["4"].reason == "c's own"
