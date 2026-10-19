"""Smoke tests for the package layout (issue #1, H0-1)."""

import importlib

import literate
from literate.__main__ import main

SUBPACKAGES = ["core", "runtime", "tools", "stages", "connectors", "ingest", "export", "api"]


def test_version_and_subpackages() -> None:
    assert literate.__version__
    for name in SUBPACKAGES:
        module = importlib.import_module(f"literate.{name}")
        assert module.__doc__, f"literate.{name} needs a module docstring"


def test_main_prints_version(capsys: object) -> None:
    assert main(["--version"]) == 0
    out = capsys.readouterr().out  # type: ignore[attr-defined]
    assert literate.__version__ in out


def test_main_without_args_is_a_placeholder(capsys: object) -> None:
    assert main([]) == 0
    assert "H0-8" in capsys.readouterr().out  # type: ignore[attr-defined]
