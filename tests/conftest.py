"""Fixtures shared by every test."""

from __future__ import annotations

import pytest

from literate.connectors import arxiv


@pytest.fixture(autouse=True)
def _no_arxiv_pacing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replayed arXiv answers need no spacing; the pacing itself is tested with a fake clock."""
    monkeypatch.setattr(arxiv, "MIN_INTERVAL", 0.0)
    monkeypatch.setattr(arxiv, "BACKOFF", 0.0)
