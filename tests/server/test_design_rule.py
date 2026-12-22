"""Design rule 8 (SPEC §2): `src/literate` never imports Django, Celery or `literate_server`."""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[2] / "src" / "literate"
FORBIDDEN = ("django", "ninja", "celery", "literate_server")


def _imported_roots(path: Path) -> set[str]:
    roots: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            roots.add(node.module.split(".")[0])
    return roots


def test_literate_source_never_imports_django_or_the_server() -> None:
    files = sorted(PACKAGE.rglob("*.py"))
    assert len(files) > 20  # the scan really walks the package
    offenders = {
        str(f.relative_to(PACKAGE)): sorted(_imported_roots(f) & set(FORBIDDEN)) for f in files
    }
    assert {f: r for f, r in offenders.items() if r} == {}


def test_the_scan_catches_a_forbidden_import(tmp_path: Path) -> None:
    bad = tmp_path / "bad.py"
    bad.write_text("import django.db\nfrom literate_server.api import api\n")
    assert _imported_roots(bad) >= {"django", "literate_server"}


def test_importing_literate_and_its_api_loads_no_django() -> None:
    code = (
        "import sys, pkgutil, importlib, literate, literate.cli, literate.api\n"
        "for m in pkgutil.iter_modules(literate.api.__path__):\n"
        "    importlib.import_module('literate.api.' + m.name)\n"
        "roots = {'django', 'celery', 'literate_server'}\n"
        "bad = sorted(m for m in sys.modules if m.split('.')[0] in roots)\n"
        "assert not bad, bad\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True)
