"""The query-agent and gap-analysis evals on the fake runtime (issue H13-13b, #645). No network,
no LLM."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from literate.core.gaps import Gap
from literate.core.machine import AUTO_APPROVE_ENV
from literate.core.queryplan import Concept
from literate.eval_search import (
    LIVE_SEARCH,
    SearchEvalResult,
    about,
    concepts_match,
    drop_categories,
    false_gaps,
    offline_recall,
    run_search_evals,
    same_gap,
    term_in,
)
from literate.evaluation import EvalError, load_protocol
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from tests.ingest.pdfgen import make_pdf

ROOT = Path(__file__).resolve().parent.parent
PROTOCOL = ROOT / "eval" / "protocol.yaml"
SENTENCES = {
    "alpha.pdf": "Alpha evaluates GPT-4 on long detective stories.",
    "beta.pdf": "Beta measures multi-step reasoning over long wiki pages.",
    "delta.pdf": "Delta tests LLM agents on email investigations.",
    "epsilon.pdf": "Epsilon benchmarks LLM question answering on novels.",
    "gamma.pdf": "Gamma studies weather forecasting with radar images.",
}
CONCEPTS = [
    {"name": "models", "terms": ["LLM", "GPT-4"]},
    {"name": "reasoning", "terms": ["multi-step reasoning", "detective", "novel*"]},
]
HUMAN = {
    "kind": "method",
    "missing": "Human evaluation of reasoning chains",
    "why": "w",
    "evidence": "e",
}
EMAIL = {
    "kind": "topic",
    "missing": "Benchmarks over email collections",
    "why": "w",
    "evidence": "e",
}
FALSE = {
    "kind": "population",
    "missing": "Multilingual narrative corpora",
    "why": "w",
    "evidence": "e",
}
EMAILS = {"kind": "field", "name": "Enterprise email forensics", "why": "Investigations."}
OTHER = {"kind": "synonyms", "name": "Story understanding", "why": "Other words."}


@pytest.fixture(autouse=True)
def _auto(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(AUTO_APPROVE_ENV, "1")


@pytest.fixture
def pdfs(tmp_path: Path) -> list[Path]:
    folder = tmp_path / "papers"
    folder.mkdir()
    for name, sentence in SENTENCES.items():
        (folder / name).write_bytes(make_pdf([[name.split(".")[0].title() + " paper", sentence]]))
    return sorted(folder.glob("*.pdf"))


@pytest.fixture
def labels(tmp_path: Path) -> Path:
    path = tmp_path / "filter.yaml"
    rows = [
        {"file": n, "decision": "exclude" if n == "gamma.pdf" else "include", "reason": "hand"}
        for n in SENTENCES
    ]
    path.write_text(yaml.safe_dump({"provisional": True, "labels": rows}))
    return path


@pytest.fixture
def topic(tmp_path: Path) -> Path:
    path = tmp_path / "search.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "name": "emails",
                "files": ["delta.pdf"],
                "match": ["email", "enterprise"],
                "drop_categories": {"Q2": ["emails or messages"]},
                "seed_query": "LLM AND reasoning",
            }
        )
    )
    return path


def _agents(perspectives: list[dict[str, Any]], seen: list[str] | None = None) -> Any:
    """The gap agent raises the email gap only when no paper is about email; the query agent
    submits :data:`CONCEPTS` and ``perspectives``. ``seen`` collects each first message."""

    def script(messages: list[Any]) -> FakeTurn:
        first = messages[0].content
        if seen is not None:
            seen.append(first)
        if first.startswith("Say what this library lacks"):
            gaps = [HUMAN] if "email investigations" in first else [HUMAN, EMAIL, FALSE]
            return FakeTurn.final({"gaps": gaps})
        query = {"database": "arxiv", "query": "all:LLM", "rationale": "r"}
        output = {"concepts": CONCEPTS, "queries": [query], "perspectives": perspectives}
        return FakeTurn.final(output)

    return lambda tracker: FakeRuntime(script, tracker)


def _run(tmp_path: Path, pdfs: list[Path], labels: Path, topic: Path, **kw: Any) -> Any:
    runtime = kw.pop("runtime", _agents([EMAILS, OTHER]))
    root = tmp_path / "projects"
    return run_search_evals(root, pdfs, labels, PROTOCOL, topic, runtime, model="fake-1", **kw)


# ---- end to end -------------------------------------------------------------------------------


def test_the_query_section_reports_the_named_perspective_and_a_hand_computed_recall(
    tmp_path: Path, pdfs: list[Path], labels: Path, topic: Path
) -> None:
    """Of the four included papers the concepts (LLM or GPT-4, AND reasoning terms) match Alpha
    (GPT-4, detective) and Epsilon (LLM, novels); Beta has no model term, Delta (the left-out
    paper) no reasoning term: recall 2/4, left-out recall 0/1."""
    seen: list[str] = []
    result = _run(tmp_path, pdfs, labels, topic, runtime=_agents([EMAILS, OTHER], seen))
    assert result.stopped is None
    query = result.query
    assert query.perspective_named and query.named == ("Enterprise email forensics",)
    assert query.perspectives == (
        "field: Enterprise email forensics",
        "synonyms: Story understanding",
    )
    assert query.recall == 0.5 and query.left_out_recall == 0.0
    assert set(query.missed) == {SENTENCES["beta.pdf"], SENTENCES["delta.pdf"]}
    assert query.live_search == LIVE_SEARCH and query.queries == ("arxiv: all:LLM",)
    # the query agent read the dropped protocol, the seed query and no left-out paper
    (draft,) = [m for m in seen if m.startswith("Draft the database searches")]
    assert "emails or messages" not in draft and "LLM AND reasoning" in draft
    assert "Delta tests" not in draft and "Alpha evaluates" in draft
    assert [e.run for e in result.cost_estimate] == ["gather.search"]
    assert result.cost_estimate[0].inside  # fake-1 is free: estimated 0, spent 0


def test_the_query_section_reports_a_missed_perspective(
    tmp_path: Path, pdfs: list[Path], labels: Path, topic: Path
) -> None:
    result = _run(tmp_path, pdfs, labels, topic, runtime=_agents([OTHER]))
    assert result.query.named == () and result.query.perspective_named is False


def test_the_gap_section_finds_the_planted_gap_and_counts_false_gaps_against_the_full_set(
    tmp_path: Path, pdfs: list[Path], labels: Path, topic: Path
) -> None:
    """The full library raises G1 (human evaluation) only; without Delta the gap agent raises
    G1 again, G2 (email, the planted gap) and G3 (multilingual): one false gap."""
    gaps = _run(tmp_path, pdfs, labels, topic).gaps
    assert gaps.full == ("G1 (method): Human evaluation of reasoning chains",)
    assert len(gaps.planted) == 3
    assert gaps.found == ("G2",) and gaps.gap_found and not gaps.in_full
    assert gaps.false_gaps == ("G3",)


def test_a_missed_planted_gap_is_reported_as_missed(
    tmp_path: Path, pdfs: list[Path], labels: Path, topic: Path
) -> None:
    def script(messages: list[Any]) -> FakeTurn:
        if messages[0].content.startswith("Say what this library lacks"):
            return FakeTurn.final({"gaps": [HUMAN]})
        query = {"database": "arxiv", "query": "all:LLM", "rationale": "r"}
        return FakeTurn.final({"concepts": CONCEPTS, "queries": [query]})

    result = _run(tmp_path, pdfs, labels, topic, runtime=lambda t: FakeRuntime(script, t))
    assert result.gaps.found == () and result.gaps.gap_found is False
    assert result.gaps.false_gaps == ()


def test_a_failed_agent_stops_the_run_with_the_sections_that_finished(
    tmp_path: Path, pdfs: list[Path], labels: Path, topic: Path
) -> None:
    def script(messages: list[Any]) -> FakeTurn:
        if messages[0].content.startswith("Say what this library lacks"):
            return FakeTurn.final({"gaps": [HUMAN]})
        return FakeTurn.failure("the API is down")

    result = _run(tmp_path, pdfs, labels, topic, runtime=lambda t: FakeRuntime(script, t))
    assert result.gaps is not None and result.query is None
    assert result.stopped and "query agent failed" in result.stopped


def test_a_failed_gap_analysis_keeps_the_query_section_and_counts_its_spend(
    tmp_path: Path, pdfs: list[Path], labels: Path, topic: Path
) -> None:
    """The two sections are independent (#648 R1-1, R1-2): a gap analysis that fails is
    recorded as the reason, the query section still stands, and the spend still counts."""
    query = _agents([EMAILS])

    def runtime(tracker: CostTracker) -> FakeRuntime:
        good = query(tracker)

        def script(messages: list[Any]) -> FakeTurn:
            if messages[0].content.startswith("Say what this library lacks"):
                return FakeTurn.failure("the API is down")
            return good._script(messages)  # type: ignore[attr-defined]

        return FakeRuntime(script, tracker)

    result = _run(tmp_path, pdfs, labels, topic, runtime=runtime)
    assert result.gaps is None and result.query is not None
    assert result.stopped and "gap analysis failed" in result.stopped
    assert result.total_cost_usd >= result.query.cost_usd


def test_the_command_writes_the_result_and_exits_by_the_verdicts(
    tmp_path: Path,
    pdfs: list[Path],
    labels: Path,
    topic: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from literate.cli import main

    perspectives = [[EMAILS], [OTHER]]

    def factory(name: str, tracker: CostTracker, **options: Any) -> FakeRuntime:
        return _agents(perspectives[0])(tracker)

    monkeypatch.setattr("literate.cli.make_runtime", factory)
    for slug, code in (("ok", 0), ("missed", 1)):
        out = tmp_path / f"{slug}.json"
        args = ["--papers", str(pdfs[0].parent), "--labels", str(labels), "--protocol"]
        args += [str(PROTOCOL), "--topic", str(topic), "--runtime", "fake", "--model", "fake-1"]
        args += ["--slug", slug, "--out", str(out)]
        assert main(["--projects-dir", str(tmp_path / "projects"), "eval-search", *args]) == code
        data = json.loads(out.read_text())
        assert {"slug", "model", "seed", "papers", "topic", "gaps", "query", "stopped"} <= set(data)
        assert SearchEvalResult.model_validate(data).papers == 5
        perspectives.pop(0)
    assert "perspective_named: false" in capsys.readouterr().out


def test_the_eval_refuses_bad_inputs_and_existing_projects(
    tmp_path: Path, pdfs: list[Path], labels: Path, topic: Path
) -> None:
    bad = tmp_path / "bad.yaml"
    bad.write_text(topic.read_text().replace("delta.pdf", "zeta.pdf"))
    with pytest.raises(EvalError, match="zeta.pdf"):
        _run(tmp_path, pdfs, labels, bad)
    (tmp_path / "projects" / "eval-search-gap").mkdir(parents=True)
    with pytest.raises(EvalError, match="exists"):
        _run(tmp_path, pdfs, labels, topic)


# ---- helpers ----------------------------------------------------------------------------------


def test_term_matching_is_by_whole_words_or_plurals_with_a_trailing_wildcard() -> None:
    assert term_in("Large Language Models (LLMs) reason", "language model*")
    assert term_in("Large Language Models (LLMs)", "LLM") and term_in("boxes", "box")
    assert not term_in("Language modelling", "language model")
    assert term_in("Two novellas", '"novel*"') and term_in("LLMs", '"LLM"')
    assert term_in("multi-step reasoning", "multi-step reasoning")
    assert not term_in("emailing", "mail") and about("E-mail threads", ["e-mail"])


def test_offline_recall_needs_every_concept() -> None:
    concepts = [Concept(name="a", terms=("llm",)), Concept(name="b", terms=("story", "novel*"))]
    texts = {"p1": "An LLM reads novels", "p2": "An LLM reads code", "p3": "A story"}
    assert offline_recall(texts, concepts) == (pytest.approx(1 / 3), ("p2", "p3"))
    assert offline_recall({}, concepts) == (None, ())


def test_core_stemmed_concepts_find_the_included_studies_the_live_plan_missed() -> None:
    # #678: the titles of the studies two published reviews included (SYNERGY), and the concept
    # blocks of the plan the query agent drafted for each in the live run of 2026-12-25
    fixture = Path(__file__).parent / "fixtures" / "search" / "replication_titles.json"
    reviews = json.loads(fixture.read_text())["reviews"]
    assert {k: len(v["titles"]) for k, v in reviews.items()} == {
        "Radjenovic_2013": 48,
        "Hall_2012": 104,
    }

    def recall(titles: list[str], blocks: list[list[str]]) -> float:
        concepts = [Concept(name=f"c{n}", terms=tuple(b)) for n, b in enumerate(blocks)]
        found, _ = offline_recall({str(n): t for n, t in enumerate(titles)}, concepts)
        assert found is not None
        return found

    # two core ideas, single words and stems: what the prompt now asks for
    core = [
        ["fault*", "defect*", "bug*", "failure*", "error*"],
        ["predict*", "estimat*", "model*", "classif*", "prone*"],
    ]
    for review in reviews.values():
        assert len(review["live_plan"]) == 4  # a block for every facet of the question
        assert recall(review["titles"], review["live_plan"]) < 0.05
        assert recall(review["titles"], core) > 0.7
    # the narrow phrase is what misses: "fault prediction" against "Predicting fault-proneness"
    title = "Predicting fault-proneness using OO metrics. An industrial case study"
    assert title in reviews["Radjenovic_2013"]["titles"]
    assert not concepts_match(title, [Concept(name="c", terms=("fault prediction",))])
    split = [Concept(name="a", terms=("fault*",)), Concept(name="b", terms=("predict*",))]
    assert concepts_match(title, split)


def test_the_gap_section_reads_the_analysis_its_own_run_recorded(tmp_path: Path) -> None:
    from literate.core.flow import ProjectFlow
    from literate.core.gaps import GapAnalysis, analysis_to_yaml
    from literate.eval_search import _gaps
    from literate.stages.gaps import GapOutcome

    flow = ProjectFlow.create(tmp_path, "gaps", "Gaps", "scoping")
    for missing in ("emails", "court records"):
        gap = Gap(id="G1", kind="topic", missing=missing, why="w", evidence="e")
        analysis = GapAnalysis(protocol_version=1, library_size=3, gaps=(gap,))
        flow.store.write_version("gap_analysis", analysis_to_yaml(analysis))
    first = GapOutcome(ok=True, stop_reason="completed", version=1, gaps=1)
    assert [g.missing for g in _gaps(flow, first)] == ["emails"]  # not the latest, version 2
    failed = GapOutcome(ok=False, stop_reason="error", reason="the API is down")
    with pytest.raises(EvalError, match="the gap analysis failed: the API is down"):
        _gaps(flow, failed)


def test_same_gap_and_false_gaps() -> None:
    def gap(i: int, missing: str, *terms: str) -> Gap:
        return Gap(id=f"G{i}", kind="topic", missing=missing, why="w", evidence="e", terms=terms)

    full = [gap(1, "Human evaluation of reasoning chains")]
    planted = [
        gap(1, "Human judgements of reasoning", "human evaluation"),
        gap(2, "Email benchmarks"),
        gap(3, "Multilingual corpora"),
    ]
    assert same_gap(planted[0], full[0]) and not same_gap(planted[2], full[0])
    assert false_gaps(planted, full, ["email"]) == ["G3"]


def test_drop_categories_removes_only_the_named_ones() -> None:
    text, _ = load_protocol(PROTOCOL)
    reduced = yaml.safe_load(drop_categories(text, {"Q2": ["emails or messages"]}))
    (q2,) = [q for q in reduced["questions"] if q["id"] == "Q2"]
    assert "emails or messages" not in q2["categories"] and len(q2["categories"]) == 4
    with pytest.raises(EvalError, match="Q9"):
        drop_categories(text, {"Q9": ["x"]})
    with pytest.raises(EvalError, match="no question Q2 with categories"):
        drop_categories(text, {"Q2": ["poems"]})
    keep_one = ["emails or messages", "encyclopedic or web text"]
    keep_one += ["scientific or technical documents", "Other"]
    with pytest.raises(EvalError, match="breaks the protocol"):
        drop_categories(text, {"Q2": keep_one})


@pytest.mark.search_off
def test_the_eval_needs_searching_switched_on(
    tmp_path: Path, pdfs: list[Path], labels: Path, topic: Path
) -> None:
    with pytest.raises(EvalError, match="LITERATE_SEARCH=on"):
        _run(tmp_path, pdfs, labels, topic)
    assert not (tmp_path / "projects").exists()
