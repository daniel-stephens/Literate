"""Smoke tests for the package layout (issue #1, H0-1)."""

import importlib

import pytest

import literate
from literate.__main__ import main

SUBPACKAGES = ["core", "runtime", "tools", "stages", "ingest", "export", "api"]


def test_version_and_subpackages() -> None:
    assert literate.__version__
    for name in SUBPACKAGES:
        module = importlib.import_module(f"literate.{name}")
        assert module.__doc__, f"literate.{name} needs a module docstring"


def test_the_connectors_are_gone() -> None:
    # #974: the database connectors were taken out; nothing may import them
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("literate.connectors")


def test_main_prints_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert literate.__version__ in capsys.readouterr().out


def test_main_without_args_prints_help(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 2
    assert "approve" in capsys.readouterr().err


def test_request_urls_are_not_logged_at_info() -> None:
    """Review of #979, R1-1: the HTTP clients' INFO lines carry request URLs, which may hold a
    model address's token; quieted when any part of ``literate`` is imported, and by the server."""
    import logging

    import literate

    for name in literate.QUIET_LOGGERS:
        assert logging.getLogger(name).getEffectiveLevel() >= logging.WARNING, name
