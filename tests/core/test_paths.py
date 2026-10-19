"""Name validation and the projects root (issue #3, H0-2)."""

from pathlib import Path

import pytest

from literate.core import paths
from literate.core.paths import (
    InvalidNameError,
    projects_root,
    validate_filename,
    validate_id,
    validate_slug,
)

BAD_SLUGS = ["a\n", "", "A", "-x", "a/b", "../x", "a..b", "a b", "a" * 65, "x\\y", ".", "ü"]
BAD_IDS = ["", "-x", "_x", "a/b", "../x", "a.b", "a b", "a" * 129, ".", "a\n"]
BAD_FILENAMES = [
    "a.pdf\n",
    "",
    ".env",
    "..",
    "../x",
    "a/b",
    "a\\b",
    "a..b",
    "x" * 201,
    "a.",
    "a ",
    "_x",
    "a\tb",
]


@pytest.mark.parametrize("slug", BAD_SLUGS)
def test_invalid_slugs_rejected(slug: str) -> None:
    with pytest.raises(InvalidNameError):
        validate_slug(slug)


@pytest.mark.parametrize("slug", ["a", "my-review", "x1", "a" * 64, "2026-llm-eval"])
def test_valid_slugs_accepted(slug: str) -> None:
    assert validate_slug(slug) == slug


@pytest.mark.parametrize("value", BAD_IDS)
def test_invalid_ids_rejected(value: str) -> None:
    with pytest.raises(InvalidNameError):
        validate_id(value)


@pytest.mark.parametrize("value", ["p1", "arxiv-2401_12345", "A" * 128, "sha256-abc"])
def test_valid_ids_accepted(value: str) -> None:
    assert validate_id(value) == value


@pytest.mark.parametrize("name", BAD_FILENAMES)
def test_invalid_filenames_rejected(name: str) -> None:
    with pytest.raises(InvalidNameError):
        validate_filename(name)


@pytest.mark.parametrize(
    "name",
    ["paper.pdf", "My Notes v2.md", "a-b_c.txt", "Müller 2023.pdf", "résumé.pdf", "論文.pdf"],
)
def test_valid_filenames_accepted(name: str) -> None:
    assert validate_filename(name) == name


def test_filenames_are_nfc_normalised() -> None:
    decomposed = "Mu\u0308ller.pdf"  # u + combining diaeresis
    composed = "M\u00fcller.pdf"
    assert decomposed != composed
    assert validate_filename(decomposed) == composed


def test_projects_root_defaults_and_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(paths.PROJECTS_DIR_ENV, raising=False)
    assert projects_root() == Path("projects")
    monkeypatch.setenv(paths.PROJECTS_DIR_ENV, "/tmp/somewhere")
    assert projects_root() == Path("/tmp/somewhere")
