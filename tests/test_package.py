"""Smoke tests for the package layout (issue #1, H0-1)."""

import importlib

import pytest

import literate
from literate.__main__ import main

SUBPACKAGES = ["core", "runtime", "tools", "stages", "connectors", "ingest", "export", "api"]


def test_version_and_subpackages() -> None:
    assert literate.__version__
    for name in SUBPACKAGES:
        module = importlib.import_module(f"literate.{name}")
        assert module.__doc__, f"literate.{name} needs a module docstring"


def test_main_prints_version(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--version"]) == 0
    assert literate.__version__ in capsys.readouterr().out


def test_main_without_args_is_a_placeholder(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 0
    assert "H0-8" in capsys.readouterr().out
