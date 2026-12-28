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


def test_the_eval_refuses_since_the_query_agent_was_taken_out(
    tmp_path: Path, pdfs: list[Path], labels: Path, topic: Path
) -> None:
    # #973 took the query agent out; #974 deletes this eval
    with pytest.raises(EvalError, match="the query agent was taken out"):
        _run(tmp_path, pdfs, labels, topic)
    assert not (tmp_path / "projects").exists()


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
