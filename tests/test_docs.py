"""The docs name real code and link to real files (issue H5-6)."""

from __future__ import annotations

import importlib
import re
import shlex
from pathlib import Path

import pytest

from literate.api.app import create_app
from literate.cli import EXIT_OK, main
from literate.core.flow import ProjectFlow
from literate.core.protocol import protocol_to_yaml
from literate.core.store import ProjectStore
from tests.stages.test_filter import PROTOCOL

ROOT = Path(__file__).resolve().parents[1]
DOCS = [ROOT / "README.md", ROOT / "docs" / "extending.md"]
NAME = re.compile(r"`(literate(?:\.[A-Za-z_][A-Za-z0-9_]*)+)`")
LINK = re.compile(r"\]\(([^)#\s]+)(?:#[^)]*)?\)")


def _names() -> list[str]:
    return sorted({m for doc in DOCS for m in NAME.findall(doc.read_text())})


def _resolve(dotted: str) -> object:
    parts = dotted.split(".")
    for cut in range(len(parts), 0, -1):  # the longest importable module, then attributes
        try:
            obj: object = importlib.import_module(".".join(parts[:cut]))
        except ModuleNotFoundError:
            continue
        for attr in parts[cut:]:
            obj = getattr(obj, attr)
        return obj
    raise ModuleNotFoundError(dotted)


def test_the_docs_name_code() -> None:
    assert len(_names()) >= 30  # the extension guide is about real code


@pytest.mark.parametrize("dotted", _names())
def test_every_named_object_exists(dotted: str) -> None:
    _resolve(dotted)  # AttributeError or ModuleNotFoundError fails the test


@pytest.mark.parametrize(
    "doc", [*DOCS, *sorted((ROOT / "docs").glob("*.md"))], ids=lambda p: p.name
)
def test_relative_links_resolve(doc: Path) -> None:
    for target in LINK.findall(doc.read_text()):
        if "://" in target or target.startswith("mailto:"):
            continue
        assert (doc.parent / target).exists(), f"{doc.name}: {target}"


def test_extending_covers_the_four_extensions() -> None:
    text = (ROOT / "docs" / "extending.md").read_text()
    for heading in ("## Add a stage", "## Add a tool", "## Add a runtime", "## Add a review type"):
        assert heading in text


# ---- the README's systematic walkthrough (#430) --------------------------------------------------

SYSTEMATIC = "### A systematic review"
ROUTE = re.compile(r"`(GET|POST|PUT|PATCH|DELETE) (/projects/[^`]+)`")


def _systematic_section() -> str:
    text = (ROOT / "README.md").read_text()
    assert SYSTEMATIC in text
    return text.split(SYSTEMATIC, 1)[1].split("\n## ", 1)[0]


def _walkthrough_commands() -> list[list[str]]:
    block = _systematic_section().split("```\n", 2)[1]
    return [shlex.split(line)[1:] for line in block.splitlines() if line.startswith("literate ")]


@pytest.mark.search_off
def test_the_systematic_walkthrough_commands_run(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each command of the walkthrough's block runs, in order, on a fresh project. Scoping (an
    agent's draft and a person's approval) is done on the web page, so the test adopts a protocol
    the way ``tests.ingest.test_upload._to_upload`` does before the first import."""
    monkeypatch.setenv("USER", "dana")
    commands = _walkthrough_commands()
    assert [c[0] for c in commands] == [
        "new", "approve", "import", "approve", "decide", "status", "export",
    ]  # fmt: skip
    exports = ROOT / "tests" / "fixtures" / "exports"
    for argv in commands:
        slug = argv[1]
        if argv[0] == "import":
            store = ProjectStore.open(tmp_path, slug)
            flow = ProjectFlow(store)
            store.write_version("protocol", protocol_to_yaml(PROTOCOL))
            flow.start_drafting("scoping")
            flow.submit("scoping")
            flow.approve("scoping", by="dana")
            argv = [str(exports / a) if a.endswith(".ris") else a for a in argv]
        if argv[0] == "decide":
            paper = ProjectStore.open(tmp_path, slug).list_papers()[0]
            argv = [paper if a == "p-1a2b3c" else a for a in argv]
        code = main(["--projects-dir", str(tmp_path), *argv])
        assert code == EXIT_OK, (argv, capsys.readouterr().err)
    store = ProjectStore.open(tmp_path, "my-sr")
    assert store.meta.review_type == "systematic"
    assert store.report_artifact_path("prisma_2020_checklist.md") is not None
    blind = [d for d in store.read("decisions") if d.by == "dana"]
    assert len(blind) == 1 and blind[0].blind


def test_the_systematic_walkthrough_names_real_routes() -> None:
    paths = create_app(ROOT / "projects").openapi()["paths"]
    routes = {(method.upper(), path) for path, ops in paths.items() for method in ops}
    named = ROUTE.findall(_systematic_section())
    assert named
    for method, path in named:
        assert (method, path) in routes, f"{method} {path}"
