"""Fixtures shared by every test."""

from __future__ import annotations

import pytest

from literate.connectors import arxiv, base


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "arxiv_pacing: keep arXiv's real pacing and backoff")
    config.addinivalue_line("markers", "search_off: run with searching switched off (the default)")
    config.addinivalue_line("markers", "blind_check: run with the blind check of H3-6 in force")


@pytest.fixture(autouse=True)
def _searching(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Searching is switched on for tests of the search code (they use recorded answers, never
    the network); a test marked ``search_off`` runs as the app does by default (H2-16a)."""
    if request.node.get_closest_marker("search_off") is None:
        monkeypatch.setenv(base.SEARCH_ENV, "on")
    else:
        monkeypatch.delenv(base.SEARCH_ENV, raising=False)


@pytest.fixture(autouse=True)
def _no_arxiv_pacing(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Replayed arXiv answers need no spacing; a test marked ``arxiv_pacing`` keeps it (with a
    fake clock). Every test starts with no request remembered, so no pacing carries over."""
    monkeypatch.setattr(base, "_LAST_REQUEST", {})
    if request.node.get_closest_marker("arxiv_pacing") is None:
        monkeypatch.setattr(arxiv, "MIN_INTERVAL", 0.0)
        monkeypatch.setattr(arxiv, "BACKOFF", 0.0)


@pytest.fixture(autouse=True)
def _blind_check(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """The blind check (H3-6) needs 10 more labels before the agent screens past the sample; tests
    of screening itself run without it, and a test marked ``blind_check`` runs with it."""
    if request.node.get_closest_marker("blind_check") is not None:
        return
    from literate.core import dual, holdout
    from literate.core.holdout import CheckState
    from literate.stages import filter as filter_stage
    from literate.stages import guide_agent

    monkeypatch.setattr(
        filter_stage, "check_state", lambda store, sample: CheckState(status="none")
    )
    for module in (holdout, dual, guide_agent):  # no check pending: confirm, hidden verdicts, guide
        monkeypatch.setattr(module, "pending_check", lambda store: ())
