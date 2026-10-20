"""The shared checkpoint views hold no CLI or API code (issue H5-1a)."""

from __future__ import annotations

from pathlib import Path


def test_views_import_neither_the_cli_nor_the_api() -> None:
    source = (Path(__file__).resolve().parents[1] / "src/literate/core/views.py").read_text()
    assert "literate.cli" not in source and "literate.api" not in source
    cli = (Path(__file__).resolve().parents[1] / "src/literate/cli.py").read_text()
    assert "def _show_" not in cli  # the show logic lives in core.views
