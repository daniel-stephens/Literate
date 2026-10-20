"""The shared checkpoint views hold no CLI or API code (issue H5-1a)."""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "literate"


def _imports(path: Path) -> set[str]:
    names = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
        elif isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
    return names


def test_views_import_neither_the_cli_nor_the_api() -> None:
    imported = _imports(SRC / "core" / "views.py")
    assert not {n for n in imported if n.startswith(("literate.cli", "literate.api"))}


def test_the_cli_holds_no_show_logic() -> None:
    tree = ast.parse((SRC / "cli.py").read_text())
    functions = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    assert not {f for f in functions if f.startswith("_show_")}
