"""Method guides for the scoping agents (H1-10): loading, choosing by review type, packaging."""

from __future__ import annotations

import tomllib
from importlib import resources
from pathlib import Path

import pytest

from literate.core.review_types import REVIEW_TYPES
from literate.skills import USES, SkillError, load_skill, method_for


@pytest.mark.parametrize("review_type", REVIEW_TYPES)
def test_every_review_type_has_a_framework(review_type: str) -> None:
    framework = load_skill(f"framework-{review_type}")
    assert framework.startswith("## Framework:")
    assert "Summary labels to use:" in framework and "enough to draft" in framework


@pytest.mark.parametrize("use", USES)
def test_method_is_the_use_guide_then_the_framework(use: str) -> None:
    method = method_for("scoping", use)
    assert method == f"{load_skill(use)}\n\n{load_skill('framework-scoping')}"
    assert "PCC" in method and "PICO" not in method
    assert "PICO" in method_for("systematic", use)


@pytest.mark.parametrize("name", ["missing", "../interview", "framework-unknown", ""])
def test_an_unknown_guide_raises(name: str) -> None:
    with pytest.raises(SkillError):
        load_skill(name)


def test_an_unknown_use_or_review_type_raises() -> None:
    with pytest.raises(SkillError, match="no skill for 'chat'"):
        method_for("scoping", "chat")
    with pytest.raises(SkillError, match="no framework for review type 'umbrella'"):
        method_for("umbrella", "interview")


def test_the_guides_are_package_data() -> None:
    files = {f.name for f in resources.files("literate.skills").iterdir() if f.name.endswith(".md")}
    expected = {f"{use}.md" for use in USES} | {f"framework-{t}.md" for t in REVIEW_TYPES}
    assert expected <= files
    root = Path(__file__).resolve().parents[2]
    config = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    assert "*.md" in config["tool"]["setuptools"]["package-data"]["literate.skills"]
