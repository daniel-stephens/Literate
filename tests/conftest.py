"""Fixtures shared by every test."""

from __future__ import annotations

import pytest

from literate.connectors import arxiv


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "arxiv_pacing: keep arXiv's real pacing and backoff")


@pytest.fixture(autouse=True)
def _no_arxiv_pacing(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Replayed arXiv answers need no spacing; a test marked ``arxiv_pacing`` keeps it (with a
    fake clock)."""
    if request.node.get_closest_marker("arxiv_pacing") is None:
        monkeypatch.setattr(arxiv, "MIN_INTERVAL", 0.0)
        monkeypatch.setattr(arxiv, "BACKOFF", 0.0)
