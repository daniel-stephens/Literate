"""``copy_project`` (#980) on the folder store alone: a whole project, and its refusals."""

from __future__ import annotations

from pathlib import Path

import pytest

from literate.core.models import PaperRecord
from literate.core.store import LOGS, ProjectStore
from literate.core.store_copy import CopyError, copy_project
from tests.fixtures.searched_project import load_searched


def test_a_whole_project_is_copied(tmp_path: Path) -> None:
    source = load_searched(tmp_path / "a").store
    source.write_note("openalex-W2257979135", "read the methods twice")
    target = ProjectStore.create(tmp_path / "b", "demo", "x", "scoping")
    counts = copy_project(source, target)
    assert target.meta == source.meta.model_copy(update={"created": target.meta.created})
    for log in LOGS:
        assert target.read(log) == source.read(log)  # type: ignore[call-overload]
    assert target.read_papers() == source.read_papers()
    assert target.list_search_runs() == source.list_search_runs()
    assert target.read_note("openalex-W2257979135") == "read the methods twice"
    assert target.read_latest("query_plan") == source.read_latest("query_plan")
    assert counts.papers == len(source.list_papers()) and counts.notes == 1


def test_only_an_empty_target_is_written(tmp_path: Path) -> None:
    source = load_searched(tmp_path / "a").store
    target = ProjectStore.create(tmp_path / "b", "demo", "x", "scoping")
    target.write_paper(PaperRecord(id="p", title="Already here", source="upload"))
    with pytest.raises(CopyError, match="not empty"):
        copy_project(source, target)


def test_a_gap_in_the_version_numbers_is_refused(tmp_path: Path) -> None:
    source = load_searched(tmp_path / "a").store
    brief = Path(source.location) / "brief"
    first = sorted(brief.iterdir())[0]
    first.rename(first.with_name(first.name.replace("v001", "v009")))
    target = ProjectStore.create(tmp_path / "b", "demo", "x", "scoping")
    with pytest.raises(CopyError, match="brief versions are numbered"):
        copy_project(source, target)
