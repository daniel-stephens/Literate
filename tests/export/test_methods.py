"""The methods section generated from the log, and the data bundle (issue H8-8)."""

from __future__ import annotations

import hashlib
import io
import itertools
import json
import re
import zipfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from literate import __version__
from literate.core.amend import Amendment, ProtocolChanges
from literate.core.calibration import calibration_report
from literate.core.decisions import FILTER_AGENT, FULLTEXT_AGENT
from literate.core.flow import ProjectFlow
from literate.core.guide import Guide, GuideRule, guide_to_yaml
from literate.core.model_check import MODEL_CHECK_AGENT
from literate.core.models import (
    Answer,
    Appraisal,
    CostRecord,
    Decision,
    Event,
    PaperRecord,
    Registration,
    Retrieval,
    SearchRun,
    Study,
    utcnow,
)
from literate.core.protocol import protocol_to_yaml
from literate.core.store import ProjectStore
from literate.export.methods import (
    AGENT_ROLES,
    AGENT_RUN_EVENT,
    AVAILABILITY_ZIP,
    MANIFEST,
    METHODS_MD,
    agent_roles,
    export_methods,
    methods,
)
from literate.export.report import EXPORT_FILES, export_all
from literate.stages import (
    appraisal,
    chat,
    criteria_trial,
    guide_agent,
    review,
    scoping,
    synthesis,
    synthesis_plan,
)
from literate.stages.base import AGENT_RUN
from tests.stages.test_filter import HUMAN, PROTOCOL, _to_filter

PAPERS = tuple(PaperRecord(id=f"p-{n}", title=f"Paper {n}") for n in range(7))
LINK = re.compile(r'\[([^\]]+)\]\(([^ )]+) "([^"]+)"\)')
_clock = itertools.count(1)
T0 = utcnow()


def _t() -> datetime:
    return T0 + timedelta(seconds=next(_clock))


def _d(paper: str, value: str, by: str, stage: str = "filter", **kw: object) -> Decision:
    return Decision(
        paper_id=paper,
        stage=stage,
        decision=value,  # type: ignore[arg-type]
        criterion="E1" if value == "exclude" else "I1",
        reason="why",
        confidence=0.8 if by.endswith("-agent") else 1.0,
        by=by,
        protocol_version=1,
        time=_t(),
        **kw,  # type: ignore[arg-type]
    )


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    """A systematic review run through both screening phases, extraction and appraisal."""
    flow = ProjectFlow.create(tmp_path, "sr", "SR demo", "systematic")
    _to_filter(flow, start=False, papers=PAPERS)
    s = flow.store
    s.update_meta(
        registration=Registration(
            registry="OSF Registries", id="osf.io/abcde", registered_on=date(2026, 9, 1)
        )
    )
    # an amendment that kept the criteria: version 2
    s.write_version("protocol", protocol_to_yaml(PROTOCOL))
    amendment = Amendment(
        from_version=1,
        version=2,
        by=HUMAN,
        reason="Clarified the question",
        changes=ProtocolChanges(review_question=True),
    )
    s.append(
        "events",
        Event(
            kind="protocol.amended",
            by=HUMAN,
            data=amendment.model_dump(mode="json", exclude={"by"}),
        ),
    )
    s.update_meta(protocol_version=2)
    # one import and one upload
    s.add_file("scopus.ris", b"TY  - JOUR\nER  -\n")
    s.add_file("p-5.pdf", b"%PDF-1.4 copyrighted")
    s.create_search_run(
        SearchRun(
            run_id="imp-1",
            database="Scopus",
            query="llm AND review",
            kind="import",
            platform="Scopus web",
            limits="years 2020-2026",
            searched_on=date(2026, 10, 1),
            records_in_file=8,
            file="scopus.ris",
            file_sha256=hashlib.sha256(b"x").hexdigest(),
            source_type="database",
        )
    )
    s.append(
        "events", Event(kind="papers.merged", data={"import_run_id": "imp-1", "duplicates": 2})
    )
    s.append(
        "events", Event(kind="papers.merged", data={"import_run_id": "imp-1", "duplicates": 5})
    )  # retry
    s.create_search_run(
        SearchRun(
            run_id="run-1",
            database="openalex",
            query="llm",
            kind="full",
            limit=50,
            time=datetime(2026, 10, 2, 12, tzinfo=UTC),
        )
    )
    s.append("events", Event(kind="ingest.done", data={"paper_id": "p-5"}))
    # title and abstract
    for paper, value in (
        ("p-0", "include"),
        ("p-1", "include"),
        ("p-2", "exclude"),
        ("p-3", "unsure"),
        ("p-4", "include"),
        ("p-6", "exclude"),
    ):
        s.append("decisions", _d(paper, value, FILTER_AGENT))
    for paper, value in (
        ("p-0", "include"),
        ("p-1", "exclude"),
        ("p-2", "exclude"),
        ("p-3", "include"),
        ("p-5", "include"),
    ):
        s.append("decisions", _d(paper, value, HUMAN, blind=True))
    s.append("decisions", _d("p-2", "exclude", "lee", blind=True))  # a second person on p-2
    s.append(
        "events",
        Event(kind="screening.revealed", stage="filter", data={"paper_id": "p-3"}, time=_t()),
    )
    s.append("decisions", _d("p-3", "include", FILTER_AGENT))  # after the reveal: not compared
    s.append("decisions", _d("p-1", "include", "lee", role="adjudicate"))
    s.append("decisions", _d("p-6", "include", HUMAN))  # an overturn of a seen verdict
    s.write_version(
        "guide",
        guide_to_yaml(
            Guide(
                protocol_version=1,
                by="guide-agent",
                rules=(
                    GuideRule(
                        id="G1", criterion="I1", text="Benchmarks count", from_papers=("p-0",)
                    ),
                ),
            )
        ),
    )
    s.append("events", Event(kind="guide.adopted", by=HUMAN, data={"version": 1}))
    s.append(
        "events",
        Event(
            kind="holdout.done",
            stage="filter",
            data={
                "papers": ["p-4"],
                "n": 3,
                "agreement": 0.67,
                "kappa": 0.5,
                "passed": False,
                "sample_size": 5,
                "protocol_version": 1,
            },
        ),
    )
    s.append(
        "events",
        Event(
            kind="holdout.accepted", by=HUMAN, data={"reason": "Close enough", "papers": ["p-4"]}
        ),
    )
    # full text: p-2 was excluded at filter, so its full-text decision is ignored
    s.append(
        "retrievals",
        Retrieval(paper_id="p-5", status="not_retrieved", reason="paywalled", by=HUMAN),
    )
    for paper, value in (
        ("p-0", "include"),
        ("p-1", "exclude"),
        ("p-3", "include"),
        ("p-2", "include"),
    ):
        s.append("decisions", _d(paper, value, FULLTEXT_AGENT, stage="filter.fulltext"))
    for paper, value in (("p-0", "include"), ("p-1", "exclude")):
        s.append("decisions", _d(paper, value, HUMAN, stage="filter.fulltext", blind=True))
    s.append(
        "studies", Study(study_id="s-1", report_ids=["p-0", "p-3"], primary_report="p-0", by=HUMAN)
    )
    # extraction: p-0 by the agent (one verified), p-3 by a person; p-3 is another report of
    # p-0's study, so review reads that study once, through p-0, and p-3's answer is not counted
    # (H8-3: one report per included study)
    s.append(
        "answers",
        Answer(
            paper_id="p-0",
            question_id="Q1",
            answer="LongBench",
            quote="LongBench",
            page=1,
            quote_check="exact",
            by="review-agent",
            verified_by=HUMAN,
            protocol_version=1,
        ),
    )
    s.append(
        "answers",
        Answer(
            paper_id="p-3",
            question_id="Q1",
            answer="not reported",
            found=False,
            by=HUMAN,
            protocol_version=1,
        ),
    )
    for n, judgement, person in (("a1", "yes", "yes"), ("a2", "yes", "no")):
        common = {
            "study_id": "s-1",
            "paper_id": "p-0",
            "tool": "se-checklist",
            "tool_version": "1.0",
            "item_id": n,
            "reason": "seen",
        }
        s.append("appraisals", Appraisal(id=n, judgement=judgement, by="appraisal-agent", **common))
        s.append(
            "appraisals", Appraisal(id=n + "p", judgement=person, by=HUMAN, confirms=n, **common)
        )
    for stage, usd, h in (
        ("filter", 0.0125, "h1"),
        ("filter", 0.0125, "h1"),
        ("review", 0.25, "h2"),
    ):
        s.append(
            "costs",
            CostRecord(
                runtime="openai",
                model="gpt-x",
                tokens_in=100,
                tokens_out=10,
                usd=usd,
                stage=stage,
                prompt_hash=h,
            ),
        )
    s.write_version("synthesis_plan", "method: narrative\n")
    (s.path / ".env").write_text("OPENAI_API_KEY=secret\n")
    return s


def _parsed(text: str) -> dict[str, str]:
    return {key: value for value, _, key in LINK.findall(text)}


def test_every_number_equals_the_value_computed_from_the_log(store: ProjectStore) -> None:
    text, numbers = methods(store)
    parsed = _parsed(text)
    assert parsed == numbers
    cal = calibration_report(store)
    costs = store.read("costs")
    expected = {
        "protocol.version": "2",
        "registration.date": "2026-09-01",
        "amendments": "1",
        "amendment.1.from": "1",
        "amendment.1.to": "2",
        "search.imp-1.date": "2026-10-01",
        "search.imp-1.records": "8",
        "search.run-1.date": "2026-10-02",
        "search.run-1.records": "0",
        "search.run-1.limit": "50",
        "duplicates": "2",  # a retried merge of one import counts once
        # as prisma.json counts uploads in a PRISMA 2020 review (H9-2): library papers found by
        # upload that no import matched; the fixture writes its seven papers so, one with an event
        "uploads": "7",
        # filter: 7 screened; agent on 6; latest person screens on p-0,1,2,3,5,6 (p-6 not blind)
        "filter.screened": "7",
        "filter.agent": "6",
        "filter.person": "6",
        "filter.blind": "5",
        "filter.two_people": "1",
        "filter.unchecked": "1",
        # pairs (agent before reveal, the person's blind decision): p-0 i/i, p-1 i/e, p-2 e/e,
        # p-3 u/i. p-6 (e/i) was decided after seeing the verdict, so it is no pair (#415: a
        # two-reviewer review compares blind decisions only, as the Disagreements panel does)
        "filter.pairs": "4",
        "filter.agreement": "50.0%",
        # agent i2 e1 u1, person i2 e2: pe = (2*2 + 1*2 + 1*0) / 16 = 6/16; (8/16 - 6/16) / (10/16)
        "filter.kappa": "0.20",
        "filter.prevalence": "50.0%",
        # final includes a person made, with an agent decision: p-0, p-1 (adjudicated), p-3, p-6;
        # p-4, the agent's unchecked include, would count itself and make it 80.0% of 5
        "filter.recall": "75.0%",
        "filter.final_includes": "4",
        "filter.overturns": "1",
        "filter.adjudications": "1",
        "calibration.labelled": str(len(cal.labelled)),
        "calibration.n": str(cal.n),
        "calibration.agreement": f"{100 * (cal.agreement or 0):.1f}%",
        "calibration.kappa": "undefined" if cal.kappa is None else f"{cal.kappa:.2f}",
        "learning.rounds": "0",
        "check.1.n": "3",
        "check.1.kappa": "0.50",
        "check.1.threshold": "0.70",
        "guide.version": "1",
        "guide.rules": "1",
        "filter.fulltext.screened": "3",
        "filter.fulltext.agent": "3",
        "filter.fulltext.person": "2",
        "filter.fulltext.blind": "2",
        "filter.fulltext.two_people": "0",
        "filter.fulltext.unchecked": "1",
        "filter.fulltext.pairs": "2",
        "filter.fulltext.agreement": "100.0%",
        "filter.fulltext.kappa": "1.00",
        "filter.fulltext.prevalence": "50.0%",
        "filter.fulltext.recall": "100.0%",
        "filter.fulltext.final_includes": "1",
        "filter.fulltext.overturns": "0",
        "filter.fulltext.adjudications": "0",
        "filter.fulltext.excluded.E1": "1",
        "not_retrieved": "1",
        "not_retrieved.1": "1",
        "studies.linked": "1",
        "answers": "1",  # p-0 only: p-3 reports the same study
        "answers.found": "1",
        "quotes.exact": "1",
        "quotes.fuzzy": "0",
        "quotes.wrong_page": "0",
        "quotes.not_found": "0",
        "quotes.unchecked": "0",
        "answers.person": "0",
        "answers.unverified": "0",
        "appraisal.studies": "1",
        "appraisal.agent": "2",
        "appraisal.person": "2",
        "appraisal.both": "2",
        "appraisal.agreement": "50.0%",
        "appraisal.overrides": "1",
        "synthesis_plan.version": "1",
        "model.openai.gpt-x.calls": "3",
        "model.openai.gpt-x.in": "300",
        "model.openai.gpt-x.out": "30",
        "model.openai.gpt-x.usd": f"{sum(c.usd for c in costs):.4f}",
        "stage.filter": "0.0250",
        "stage.review": "0.2500",
        "calls": str(len(costs)),
        "usd": f"{sum(c.usd for c in costs):.4f}",
        "prompt_hashes": "2",
        "ai.filter.agent": "6",
        "ai.filter.fulltext.agent": "3",
        "ai.answers": "1",
        "ai.unchecked": "2",
    }
    assert parsed == expected


def test_every_number_is_a_link_to_a_file_that_exists(store: ProjectStore) -> None:
    text, _ = methods(store)
    for _, target, _ in LINK.findall(text):
        assert (store.path / "reports" / target).resolve().is_file(), target
    body = LINK.sub("", text.split("## References")[0])
    for fixed in (
        "PRISMA 2020 items 8, 9 and 23c",
        "PRISMA 2020 item 27",
        "[1]",
        "[2]",
        "H3-4, H3-5",
    ):
        body = body.replace(fixed, "")
    bare = re.sub(r"`[^`]*`|“[^”]*”", "", body)
    assert not re.findall(r".{0,30}\d.{0,10}", bare)


def test_the_ai_statement_is_plain_and_cites_its_sources(store: ProjectStore) -> None:
    text, _ = methods(store)
    ai = text.split("## Use of AI and its limits")[1]
    assert "not a second human reviewer" in ai and "taught by the reviewer" in ai
    assert "drafted by the guide agent from the reviewer's labels" in text
    assert "a person chose to go ahead: “Close enough”" in text
    assert "by dana, lee" in text and ", by lee." in text  # who screened, who adjudicated
    assert "PMC12594113" in text and "BMJ. 2021;372:n71" in text
    assert "Certainty assessment: not run." in text


def test_the_registration_sentence_tells_unsaid_from_not_registered(store: ProjectStore) -> None:
    """#747: with no registration, methods.md says "not registered" only when a person said so."""
    store.update_meta(registration=None)
    text, _ = methods(store)
    assert "No registration of the protocol is recorded." in text
    assert "The protocol was not registered." not in text
    store.update_meta(not_registered=True)
    text, _ = methods(store)
    assert "The protocol was not registered." in text
    assert "No registration of the protocol is recorded." not in text


def test_a_guide_adopted_before_a_criteria_amendment_is_not_called_never_adopted(
    store: ProjectStore,
) -> None:
    """#761: with the criteria amended after the adoption, no guide is in force, but one was
    adopted: methods.md must not say none was, as the checklist's item 8 says one was."""
    from literate.core.protocol import Criterion

    text, _ = methods(store)
    assert "No screening guide was adopted" not in text  # the fixture's guide is in force
    amended = PROTOCOL.model_copy(
        update={"exclusion": (Criterion(id="E9", text="Not peer reviewed"),)}
    )
    store.write_version("protocol", protocol_to_yaml(amended))
    store.update_meta(protocol_version=3)
    # screened again under the new criteria, or the section says only that nothing was screened
    again = _d("p-1", "include", HUMAN).model_copy(update={"protocol_version": 3})
    store.append("decisions", again)
    text, _ = methods(store)
    assert "A screening guide was adopted earlier, but none is in force" in text
    assert "No screening guide was adopted" not in text


def test_a_review_that_never_adopted_a_guide_says_so(tmp_path: Path) -> None:
    """#761: the other branch, reached only once something was screened: no guide.adopted event
    at all, and methods.md says the agent screened from the protocol alone."""
    never = ProjectStore.create(tmp_path / "other", "none", "None", "scoping")
    never.write_paper(PaperRecord(id="p-1", title="One", year=2024))
    never.append(
        "decisions", _d("p-1", "include", HUMAN).model_copy(update={"protocol_version": 0})
    )
    text, _ = methods(never)
    assert "No paper was screened in this phase" not in text.split("## Full-text")[0]
    assert "No screening guide was adopted: the agent screened from the protocol alone." in text
    assert "A screening guide was adopted earlier" not in text


def test_a_stage_not_run_is_stated_as_not_run(tmp_path: Path) -> None:
    store = ProjectStore.create(tmp_path, "empty", "Empty", "scoping")
    store.create_search_run(SearchRun(run_id="imp", database="ACM DL", query="q", kind="import"))
    text, numbers = methods(store)
    assert "searched on an unrecorded date: an unrecorded number of records." in text
    for line in (
        "No protocol was adopted: not run.",
        "## Title and abstract screening\n\nNo paper was screened in this phase: not run.",
        "## Full-text screening\n\nNot part of a scoping review's method: not run.",
        "No answers were extracted: not run.",
        "## Quality appraisal\n\nNot part of a scoping review's method: not run.",
        "Synthesis plan: not run.",
        "No language model was called.",
        "made no decision that stands in this review",
    ):
        assert line in text, line
    assert _parsed(text) == numbers


def _bundle(store: ProjectStore) -> tuple[bytes, set[str], dict[str, Any]]:
    data = store.report_artifact_path(AVAILABILITY_ZIP).read_bytes()  # type: ignore[union-attr]
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = set(archive.namelist())
        manifest = json.loads(archive.read(MANIFEST))
        for entry in manifest["files"]:
            assert hashlib.sha256(archive.read(entry["path"])).hexdigest() == entry["sha256"]
            assert (store.path / entry["path"]).read_bytes() == archive.read(entry["path"])
    assert {e["path"] for e in manifest["files"]} == names - {MANIFEST}
    return data, names, manifest


def test_the_bundle_holds_every_record_with_its_hash(store: ProjectStore) -> None:
    # export_methods, not export_all: on the contract branch identification() does not yet read
    # an import's merge event (C8, H8-2); test_the_export_run_bundles_every_report covers the rest
    assert export_methods(store) == [METHODS_MD, AVAILABILITY_ZIP]
    data, names, manifest = _bundle(store)
    for wanted in (
        "project.yaml",
        "decisions.jsonl",
        "retrievals.jsonl",
        "studies.jsonl",
        "answers.jsonl",
        "appraisals.jsonl",
        "events.jsonl",
        "costs.jsonl",
        "protocol/questions.v001.yaml",
        "protocol/questions.v002.yaml",
        "protocol/screening-guide.v001.yaml",
        "searches/imp-1.json",
        "reports/methods.md",
        "reports/synthesis-plan.v001.yaml",
    ):
        assert wanted in names, wanted
    assert not any(n.startswith("files/") or ".env" in n or n.endswith(".zip") for n in names)
    assert "chat.jsonl" not in names
    withheld = {e["path"]: e["sha256"] for e in manifest["withheld"]}
    assert withheld["files/p-5.pdf"] == hashlib.sha256(b"%PDF-1.4 copyrighted").hexdigest()
    assert "files/scopus.ris" in withheld
    assert manifest["literate_version"] == __version__ and manifest["git_commit"]
    export_methods(store)  # the same records give the same bundle
    assert store.report_artifact_path(AVAILABILITY_ZIP).read_bytes() == data  # type: ignore[union-attr]


def test_the_export_run_bundles_every_report(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "sc", "Scoping demo", "scoping")
    _to_filter(flow, start=False, papers=PAPERS)
    files, _ = export_all(flow.store)
    assert files[-2:] == [METHODS_MD, AVAILABILITY_ZIP]
    _, names, _ = _bundle(flow.store)
    assert {f"reports/{f}" for f in EXPORT_FILES if f != AVAILABILITY_ZIP} <= names


def _run(store: ProjectStore, by: str, stage: str, stop: str = "completed") -> None:
    store.append("events", Event(kind=AGENT_RUN, stage=stage, by=by, data={"stop_reason": stop}))


def test_the_ai_statement_names_every_agent_role_in_the_log(tmp_path: Path) -> None:
    """#430 (B7): every role the log holds, not only screening."""
    store = ProjectStore.create(tmp_path, "sr", "SR", "systematic")
    for by, stage in (
        (scoping.AGENT_ID, "scoping"),
        (criteria_trial.AGENT_ID, criteria_trial.CHECKPOINT),
        (FILTER_AGENT, "filter"),
        (FILTER_AGENT, "filter"),
        (FULLTEXT_AGENT, "filter.fulltext"),
        (review.AGENT_ID, "review"),
        (appraisal.AGENT_ID, "appraisal"),
        (synthesis_plan.PLAN_AGENT, "synthesis"),
        (synthesis_plan.CERTAINTY_AGENT, "synthesis"),
        (synthesis.AGENT_ID, "synthesis"),
        ("new-agent", "synthesis"),
    ):
        _run(store, by, stage)
    _run(store, guide_agent.AGENT_ID, "filter", stop="error")  # produced nothing: not a use
    assert agent_roles(store) == {
        "scoping-agent": 1,
        "criteria-trial": 1,
        FILTER_AGENT: 2,
        FULLTEXT_AGENT: 1,
        "review-agent": 1,
        "appraisal-agent": 1,
        "synthesis-plan-agent": 1,
        "certainty-agent": 1,
        "synthesis-agent": 1,
        "new-agent": 1,
    }
    text, numbers = methods(store)
    ai = text.split("## Use of AI and its limits")[1]
    for role in (
        "drafting the protocol",
        "trying the draft criteria on uploaded papers",
        "screening titles and abstracts",
        "screening full texts",
        "drafting extraction answers",
        "drafting appraisal judgements",
        "drafting the synthesis plan",
        "drafting certainty ratings",
        "drafting the report",
        "`new-agent`",
    ):
        assert role in ai, role
    assert "drafting the screening guide" not in ai
    assert numbers[f"ai.role.{FILTER_AGENT}"] == "2" and _parsed(text) == numbers


def test_the_role_table_uses_the_agents_own_ids() -> None:
    assert AGENT_RUN_EVENT == AGENT_RUN
    assert criteria_trial.AGENT_ID == FILTER_AGENT and criteria_trial.CHECKPOINT == "scoping"
    ids = {
        scoping.AGENT_ID,
        "query-agent",
        "snowball-agent",
        FILTER_AGENT,
        guide_agent.AGENT_ID,
        FULLTEXT_AGENT,
        review.AGENT_ID,
        appraisal.AGENT_ID,
        synthesis_plan.PLAN_AGENT,
        synthesis_plan.CERTAINTY_AGENT,
        synthesis.AGENT_ID,
        chat.AGENT_ID,
        MODEL_CHECK_AGENT,
    }  # fmt: skip  (the query and snowball agents' ids, taken out in #973, name old projects' runs)
    assert {role for role, _ in AGENT_ROLES} == ids | {"criteria-trial"}


def test_a_model_name_that_moved_is_said_in_models_and_cost(tmp_path: Path) -> None:
    # H13-12: a paper's methods must say when the model behind a name was not one model
    store = ProjectStore.create(tmp_path, "moved", "Moved", "scoping")

    def call(model: str) -> CostRecord:
        return CostRecord(
            runtime="openai",
            model=model,
            requested_model="gpt-4o-mini",
            tokens_in=10,
            tokens_out=5,
            usd=0.001,
            stage="filter",
            prompt_hash="h",
            time=_t(),
        )

    store.append("costs", call("gpt-4o-mini-2024-07-18"))
    text, numbers = methods(store)
    assert "The provider moved a model name" not in text  # one model: nothing to say
    store.append("costs", call("gpt-4o-mini-2026-01-01"))
    text, numbers = methods(store)
    assert "The provider moved a model name to another model during the review" in text
    day = _t().date().isoformat()
    assert (
        "- `gpt-4o-mini` (`openai`): from `gpt-4o-mini-2024-07-18` to `gpt-4o-mini-2026-01-01` on "
        f'[{day}](../costs.jsonl "model_change.1.date"), during `filter`, after '
        '[1](../costs.jsonl "model_change.1.calls") call answered by the earlier model.' in text
    )
    assert "Work done before and after a change comes from different models." in text
    # the date and the count are numbers like any other: linked, and equal to the log's
    parsed = _parsed(text)
    assert parsed == numbers
    assert (parsed["model_change.1.date"], parsed["model_change.1.calls"]) == (day, "1")
    for _ in range(2):  # a second move, after two more calls on the new model
        store.append("costs", call("gpt-4o-mini-2026-01-01"))
    store.append("costs", call("gpt-4o-mini-2024-07-18"))
    parsed = _parsed(methods(store)[0])
    assert parsed["model_change.2.calls"] == "3" and parsed["model_change.1.calls"] == "1"


def test_a_two_reviewer_reviews_figures_are_the_disagreement_panels(tmp_path: Path) -> None:
    """#415: in a two-reviewer review methods.md reports phase_report's agreement, kappa,
    prevalence and recall, and a re-screen after the reveal changes none of them."""
    from literate.core.decisions import FILTER
    from literate.core.dual import phase_report
    from tests.core.test_dual import agent_screens, person_screens, screened

    flow = screened(tmp_path)
    report = phase_report(flow.store, FILTER)

    def figures() -> dict[str, str]:
        text, _ = methods(flow.store)
        keys = ("pairs", "agreement", "kappa", "prevalence", "recall", "final_includes")
        found = {}
        for key in keys:
            mark = f'](../decisions.jsonl "filter.{key}")'
            assert text.count(mark) == 1, key
            found[key] = text[: text.index(mark)].rsplit("[", 1)[1]
        assert "and the person's blind decision on" in text
        return found

    def agent_figures() -> tuple[str, str]:
        """What the agent decided and how often it was overturned: its decisions before the
        reveal too, so neither moves with a send-back or a re-screen."""
        _, numbers = methods(flow.store)
        return numbers["filter.agent"], numbers["filter.overturns"]

    first, agent_first = figures(), agent_figures()
    assert agent_first == ("6", "0")
    assert first == {
        "pairs": str(report.pairs),
        "agreement": "50.0%",
        "kappa": "0.14",
        "prevalence": "50.0%",
        "recall": "66.7%",
        "final_includes": str(report.final_includes),
    }
    assert (report.agreement, report.prevalence) == (0.5, 0.5)
    assert report.kappa == pytest.approx(1 / 7) and report.recall == pytest.approx(2 / 3)
    # the agent screens again after the reveal, agreeing with the person everywhere: nothing moves
    agent_screens(flow, {"p2": "exclude", "p4": "include", "p5": "include"}, tag=" again")
    assert phase_report(flow.store, FILTER) == report
    assert figures() == first and agent_figures() == agent_first
    # the person, having seen the verdict, changes a decision (not blind): the comparison stands,
    # and the recall follows the final includes exactly as the panel's does (4 now, 3 kept)
    person_screens(flow, {"p2": "include"})
    after, panel = figures(), phase_report(flow.store, FILTER)
    same = ("pairs", "agreement", "kappa", "prevalence")
    assert {k: after[k] for k in same} == {k: first[k] for k in same}
    assert (after["final_includes"], after["recall"]) == ("4", "75.0%")
    assert (panel.final_includes, panel.recall) == (4, 0.75)


def test_both_phases_figures_equal_the_phase_reports(store: ProjectStore) -> None:
    """#415: at title and abstract and at full text (whose candidates leave out the reports
    marked not retrieved), every compared figure is ``phase_report``'s."""
    from literate.core.dual import is_dual, phase_report

    assert is_dual(store)
    _, numbers = methods(store)

    def share(value: float | None) -> str | None:
        return None if value is None else f"{100 * value:.1f}%"

    for stage in ("filter", "filter.fulltext"):
        report = phase_report(store, stage)
        assert report.pairs > 0, stage
        shown = {
            key: numbers[f"{stage}.{key}"]
            for key in ("pairs", "agreement", "kappa", "prevalence", "recall", "final_includes")
        }
        assert shown == {
            "pairs": str(report.pairs),
            "agreement": share(report.agreement),
            "kappa": "undefined" if report.kappa is None else f"{report.kappa:.2f}",
            "prevalence": share(report.prevalence),
            "recall": share(report.recall),
            "final_includes": str(report.final_includes),
        }, stage


def test_a_send_back_leaves_the_agents_own_figures_as_they_were(tmp_path: Path) -> None:
    """#415: a send-back voids the agent's current verdicts, and its re-run writes new ones; in a
    two-reviewer review "the agent decided" and the overturns still count what the person first
    met, before the re-run and after it."""
    from tests.core.test_dual import _send_back, agent_screens, screened

    flow = screened(tmp_path)

    def agent_figures() -> tuple[str, str, str]:
        _, numbers = methods(flow.store)
        return numbers["filter.agent"], numbers["filter.overturns"], numbers["filter.pairs"]

    first = agent_figures()
    assert first == ("6", "0", "6")
    _send_back(flow)
    assert agent_figures() == first  # not "0 decided" beside six compared pairs
    agent_screens(flow, {"p2": "exclude", "p4": "include", "p5": "include"}, tag=" again")
    assert agent_figures() == first


def test_screening_csv_carries_the_full_text_phases_blind_record(store: ProjectStore) -> None:
    """#415: in a two-reviewer review screening.csv gives, for the full-text phase too, the final
    decision, whether the person decided blind, the agent's decision before the reveal (only once
    the person decided blind), and the adjudication."""
    import csv

    from literate.core.decisions import FULLTEXT
    from literate.core.dual import (
        adjudications,
        agent_before_reveal,
        blind_decisions,
        is_dual,
        shown_final_decisions,
    )
    from literate.export.tables import DUAL_COLUMNS, FULLTEXT_DUAL_COLUMNS, screening_csv

    assert is_dual(store)
    text = screening_csv(store)
    rows = {r["id"]: r for r in csv.DictReader(io.StringIO(text))}
    header = text.splitlines()[0].split(",")
    assert tuple(header[-len(FULLTEXT_DUAL_COLUMNS) :]) == FULLTEXT_DUAL_COLUMNS
    assert tuple(header[-9:-5]) == DUAL_COLUMNS  # the filter phase's columns stay before them
    final = shown_final_decisions(store, FULLTEXT)
    blind = blind_decisions(store, FULLTEXT)
    agent = agent_before_reveal(store, FULLTEXT)
    settled = adjudications(store, FULLTEXT)
    assert blind and final and set(blind) <= set(final)
    for paper, row in rows.items():
        got = tuple(row[c] for c in FULLTEXT_DUAL_COLUMNS)
        if paper not in final:
            assert got == ("", "", "", "", ""), paper  # not screened at full text
            continue
        assert got == (
            final[paper].decision.decision,
            "yes" if paper in blind else "no",
            agent[paper].decision if paper in blind and paper in agent else "",
            settled[paper].decision if paper in settled else "",
            settled[paper].by if paper in settled else "",
        ), paper
    assert any(r["fulltext_blind"] == "yes" for r in rows.values())
    assert any(r["fulltext_decision"] == "" for r in rows.values())


def test_a_one_reviewer_screening_csv_has_no_dual_columns(tmp_path: Path) -> None:
    from literate.export.tables import SCREENING_COLUMNS, screening_csv

    flow = ProjectFlow.create(tmp_path, "solo", "Solo", "scoping")
    assert tuple(screening_csv(flow.store).splitlines()[0].split(",")) == SCREENING_COLUMNS
