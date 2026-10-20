"""The docs name real code and link to real files (issue H5-6)."""

from __future__ import annotations

import importlib
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DOCS = [ROOT / "README.md", ROOT / "docs" / "extending.md"]
NAME = re.compile(r"`(literate(?:\.[A-Za-z_][A-Za-z0-9_]*)+)`")
LINK = re.compile(r"\]\(([^)#\s]+)(?:#[^)]*)?\)")


def _names() -> list[str]:
    return sorted({m for doc in DOCS for m in NAME.findall(doc.read_text())})


def _resolve(dotted: str) -> object:
    parts = dotted.split(".")
    for cut in range(len(parts), 0, -1):  # the longest importable module, then attributes
        try:
            obj: object = importlib.import_module(".".join(parts[:cut]))
        except ModuleNotFoundError:
            continue
        for attr in parts[cut:]:
            obj = getattr(obj, attr)
        return obj
    raise ModuleNotFoundError(dotted)


def test_the_docs_name_code() -> None:
    assert len(_names()) >= 30  # the extension guide is about real code


@pytest.mark.parametrize("dotted", _names())
def test_every_named_object_exists(dotted: str) -> None:
    _resolve(dotted)  # AttributeError or ModuleNotFoundError fails the test


@pytest.mark.parametrize(
    "doc", [*DOCS, *sorted((ROOT / "docs").glob("*.md"))], ids=lambda p: p.name
)
def test_relative_links_resolve(doc: Path) -> None:
    for target in LINK.findall(doc.read_text()):
        if "://" in target or target.startswith("mailto:"):
            continue
        assert (doc.parent / target).exists(), f"{doc.name}: {target}"


def test_extending_covers_the_four_extensions() -> None:
    text = (ROOT / "docs" / "extending.md").read_text()
    for heading in ("## Add a stage", "## Add a tool", "## Add a runtime", "## Add a review type"):
        assert heading in text
