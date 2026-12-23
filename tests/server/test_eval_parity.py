# ruff: noqa: F811  (pytest fixtures imported from tests.test_evaluation are test arguments)
"""The port-parity eval (H10-8): the eval on the Postgres store measures what it measures on the
folder store, and ``python -m literate_server evalparity`` runs and compares the two."""

from __future__ import annotations

import json
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connections

from literate.core.flow import ProjectFlow
from literate.core.prisma import prisma
from literate.core.store import ProjectStore
from literate.core.store_api import Store
from literate.evaluation import (
    EvalError,
    EvalResult,
    paper_id_for,
    parity_differences,
    run_eval,
)
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from tests.api.backends import ApiBackend
from tests.test_evaluation import _auto, _runtime, _script, labels, pdfs  # noqa: F401  (fixtures)

TIMES = {"wall_seconds", "total_wall_seconds"}


def _on_postgres(backend: ApiBackend, pdfs: list[Path], labels: Path, **kw: Any) -> EvalResult:
    return run_eval(
        backend.root,  # where backend.open() looks for the file bytes
        pdfs,
        labels,
        kw.pop("runtime", _runtime()),
        store_type=backend.store_type,
        after_job=connections.close_all,
        **kw,
    )


def _on_folder(root: Path, pdfs: list[Path], labels: Path, **kw: Any) -> EvalResult:
    """The eval on the folder store (named: the ``backend`` fixture makes Postgres the default)."""
    return run_eval(
        root, pdfs, labels, kw.pop("runtime", _runtime()), store_type=ProjectStore, **kw
    )


def _records(store: Store) -> dict[str, Any]:
    """What a review is made of, without the times records were written at."""
    return {
        "papers": sorted(store.list_papers()),
        "decisions": [(d.paper_id, d.by, d.decision, d.criterion) for d in store.read("decisions")],
        "answers": sorted(
            (a.paper_id, a.question_id, a.by, a.found, a.answer, a.quote, a.quote_check)
            for a in store.read("answers")
        ),
        "events": [(e.kind, e.stage, e.by) for e in store.read("events") if e.kind[:4] != "job."],
        "costs": [
            (c.stage, c.model, c.tokens_in, c.tokens_out, c.usd) for c in store.read("costs")
        ],
        "prisma": prisma(store).model_dump(),
        "protocol": store.read_version("protocol", store.meta.protocol_version),
        "reports": [store.read_version("report", v) for v in store.list_versions("report")],
    }


def test_the_eval_on_postgres_measures_and_records_what_it_does_on_the_folder_store(
    backend: ApiBackend,
    tmp_path: Path,
    pdfs: list[Path],
    labels: Path,
) -> None:
    on_folder = _on_folder(tmp_path / "projects", pdfs, labels)
    on_postgres = _on_postgres(backend, pdfs, labels)

    assert on_folder.reached == on_postgres.reached == "done"
    assert parity_differences(on_folder, on_postgres, noise={}) == []
    # on a scripted runtime every measure is the same, not only the ones parity compares
    assert on_folder.model_dump(exclude=TIMES) == on_postgres.model_dump(exclude=TIMES)
    assert on_postgres.quote_checks == {"exact": 2, "fuzzy": 0, "wrong_page": 0, "not_found": 0}
    folder = ProjectStore.open(tmp_path / "projects", "eval-benchmarks")
    postgres = backend.open("eval-benchmarks")
    assert isinstance(postgres, backend.store_type) and not isinstance(postgres, ProjectStore)
    assert not (backend.root / "eval-benchmarks" / "events.jsonl").exists()  # records: in tables
    assert _records(folder) == _records(postgres)


def test_a_made_up_quote_is_caught_on_both_stores(
    backend: ApiBackend,
    tmp_path: Path,
    pdfs: list[Path],
    labels: Path,
) -> None:
    paper = paper_id_for(pdfs[0])  # an included paper whose answer quotes a sentence not in it
    on_folder = _on_folder(tmp_path / "projects", pdfs, labels, runtime=_runtime(paper))
    on_postgres = _on_postgres(backend, pdfs, labels, runtime=_runtime(paper))
    assert on_folder.quote_checks["not_found"] == on_postgres.quote_checks["not_found"] == 1
    assert on_folder.stopped == on_postgres.stopped and on_postgres.stopped is not None
    assert parity_differences(on_folder, on_postgres, noise={}) == []


def test_the_eval_never_writes_over_a_project_in_postgres(
    backend: ApiBackend,
    pdfs: list[Path],
    labels: Path,
) -> None:
    ProjectFlow.create(backend.root, "taken", "Taken", "scoping", store_type=backend.store_type)
    events = len(backend.open("taken").read("events"))
    with pytest.raises(EvalError, match="'taken' exists"):
        _on_postgres(backend, pdfs, labels, slug="taken")
    assert len(backend.open("taken").read("events")) == events


def _command(
    backend: ApiBackend, tmp_path: Path, pdfs: list[Path], labels: Path, **options: Any
) -> tuple[Path, StringIO]:
    out = StringIO()
    report = tmp_path / "report.json"
    backend.database()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("django.conf.settings.LITERATE_FILES_DIR", str(tmp_path / "files"))
        call_command(
            "evalparity",
            papers=str(pdfs[0].parent),
            labels=str(labels),
            slug="parity",
            runtime="fake",
            projects=str(tmp_path / "projects"),
            out=str(report),
            stdout=out,
            **options,
        )
    return report, out


def test_evalparity_runs_both_stores_and_writes_the_report(
    backend: ApiBackend,
    tmp_path: Path,
    pdfs: list[Path],
    labels: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def factory(name: str, tracker: CostTracker, **options: Any) -> FakeRuntime:
        return FakeRuntime(_script(), tracker)

    command = "literate_server.store.management.commands.evalparity"
    monkeypatch.setattr(f"{command}.make_runtime", factory)
    report, out = _command(backend, tmp_path, pdfs, labels)
    data = json.loads(report.read_text())
    assert data["slug"] == "parity" and data["differences"] == []
    assert data["folder"]["reached"] == data["postgres"]["reached"] == "done"
    assert data["noise"]["quote_check_rate"] > 0
    assert "parity: the counts are the same" in out.getvalue()
    # both runs are kept, each in its own store, under the one slug
    assert ProjectStore.open(tmp_path / "projects", "parity").meta.slug == "parity"
    assert backend.open("parity").meta.slug == "parity"

    # run again: the slug is taken, and nothing is run or written over
    with pytest.raises(CommandError, match="'parity' in .*projects, 'parity' in the database"):
        _command(backend, tmp_path, pdfs, labels)


@pytest.mark.parametrize("taken", ["parity", "parity-2"])
def test_evalparity_runs_nothing_when_a_slug_it_may_use_is_taken_in_postgres_only(
    backend: ApiBackend,
    tmp_path: Path,
    pdfs: list[Path],
    labels: Path,
    monkeypatch: pytest.MonkeyPatch,
    taken: str,
) -> None:
    started = _scoping_fails_in(set(), monkeypatch)
    ProjectFlow.create(backend.root, taken, "Taken", "scoping", store_type=backend.store_type)
    with pytest.raises(CommandError, match=f"project '{taken}' in the database exists"):
        _command(backend, tmp_path, pdfs, labels, scoping_attempts=2)
    assert started == []  # no runtime was built: nothing ran and nothing was spent
    assert not (tmp_path / "projects").exists()  # the folder run left no project
    assert not (tmp_path / "report.json").exists()


def test_evalparity_runs_nothing_when_a_retry_slug_is_taken_in_the_folder(
    backend: ApiBackend,
    tmp_path: Path,
    pdfs: list[Path],
    labels: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = _scoping_fails_in(set(), monkeypatch)
    (tmp_path / "projects" / "parity-3").mkdir(parents=True)
    with pytest.raises(CommandError, match="'parity-3' in .*projects exists"):
        _command(backend, tmp_path, pdfs, labels)
    assert started == [] and not backend.store_type.list_projects(tmp_path / "files")


def test_evalparity_fails_when_the_two_stores_differ(
    backend: ApiBackend,
    tmp_path: Path,
    pdfs: list[Path],
    labels: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runs: list[int] = []

    def factory(name: str, tracker: CostTracker, **options: Any) -> FakeRuntime:
        runs.append(1)  # the second run (Postgres) makes every quote up
        paper = "every" if len(runs) > 1 else None
        script = _script()

        def answer(messages: list[Any]) -> Any:
            turn = script(messages)
            if paper and "answers" in (turn.output or {}):
                for item in turn.output["answers"]:
                    if item.get("found"):
                        item["quote"] = "A sentence that is in none of these papers, anywhere."
            return turn

        return FakeRuntime(answer, tracker)

    command = "literate_server.store.management.commands.evalparity"
    monkeypatch.setattr(f"{command}.make_runtime", factory)
    with pytest.raises(CommandError, match="the two stores differ: .*quote_check_rate"):
        _command(backend, tmp_path, pdfs, labels)
    data = json.loads((tmp_path / "report.json").read_text())  # the report is written first
    assert any(line.startswith("quote_check_rate") for line in data["differences"])


def _scoping_fails_in(runs: set[int], monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Runtimes whose scoping draft is not a protocol in the eval runs numbered ``runs`` (from 1,
    one runtime a run); the list grows by one for each run started."""
    started: list[int] = []

    def factory(name: str, tracker: CostTracker, **options: Any) -> FakeRuntime:
        started.append(len(started) + 1)
        script, broken = _script(), started[-1] in runs

        def answer(messages: list[Any]) -> Any:
            turn = script(messages)
            scoping = not any(
                mark in messages[0].content for mark in ("<papers>", "Questions:\n", "Criteria:\n")
            )
            return FakeTurn.final({"not": "a protocol"}) if broken and scoping else turn

        return FakeRuntime(answer, tracker)

    command = "literate_server.store.management.commands.evalparity"
    monkeypatch.setattr(f"{command}.make_runtime", factory)
    return started


def test_evalparity_tries_again_when_a_run_stops_at_scoping(
    backend: ApiBackend,
    tmp_path: Path,
    pdfs: list[Path],
    labels: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = _scoping_fails_in({2}, monkeypatch)  # the first run on Postgres
    report, out = _command(backend, tmp_path, pdfs, labels)
    data = json.loads(report.read_text())
    assert started == [1, 2, 3]  # the folder once; Postgres twice
    assert data["differences"] == []
    assert data["folder"]["slug"] == "parity" and data["postgres"]["slug"] == "parity-2"
    assert data["given_up_at_scoping"]["folder"] == []
    [given_up] = data["given_up_at_scoping"]["postgres"]
    assert given_up["slug"] == "parity" and given_up["stopped"].startswith("scoping: ")
    assert "postgres: parity stopped at scoping; trying again" in out.getvalue()
    assert backend.open("parity").meta.slug == "parity"  # the run given up on is kept too


def test_evalparity_does_not_call_two_runs_that_measured_nothing_parity(
    backend: ApiBackend,
    tmp_path: Path,
    pdfs: list[Path],
    labels: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = _scoping_fails_in({1, 2, 3, 4}, monkeypatch)
    with pytest.raises(CommandError, match="quote_check_rate: neither run measured it"):
        _command(backend, tmp_path, pdfs, labels, scoping_attempts=2)
    assert started == [1, 2, 3, 4]  # two tries on each store, then it stops
    data = json.loads((tmp_path / "report.json").read_text())
    assert data["folder"]["reached"] == data["postgres"]["reached"] == "scoping"
    assert len(data["given_up_at_scoping"]["folder"]) == 1


def test_evalparity_needs_papers(backend: ApiBackend, tmp_path: Path, labels: Path) -> None:
    backend.database()
    with pytest.raises(CommandError, match="no PDFs"):
        call_command("evalparity", papers=str(tmp_path / "none"), labels=str(labels))
