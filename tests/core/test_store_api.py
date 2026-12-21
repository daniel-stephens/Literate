"""The ``Store`` contract (#472): no code outside the store uses an undeclared member, and the
folder store implements the members that replace the reach-past uses of its folder."""

from __future__ import annotations

import ast
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

import pytest

from literate.core.models import Event, ProjectMeta
from literate.core.store import ProjectStore, UnknownRecordError
from literate.core.store_api import REACH_PAST, Store, StoredFile
from literate.export.methods import BUNDLED, BUNDLED_DIRS, _files

SRC = Path(__file__).resolve().parents[2] / "src" / "literate"
OWN = {SRC / "core" / "store.py", SRC / "core" / "store_api.py"}
STORE_TYPES = {"ProjectStore", "Store"}
STORE_NAMES = {"store", "_store"}
"""Names that hold a store by convention, whether a variable, a parameter or an attribute."""
PROJECT_STORE_MEMBERS = {n for n in dir(ProjectStore) if not n.startswith("__")}
STORE_MEMBERS = {n for n in vars(Store) if not n.startswith("_")}


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    return ProjectStore.create(tmp_path, "demo", "Demo review", "scoping")


# ---- the scan ------------------------------------------------------------------------------------


def _names_type(annotation: ast.expr | None) -> bool:
    """Whether an annotation is ``ProjectStore`` or ``Store`` (bare, quoted or ``X | None``)."""
    if annotation is None:
        return False
    if isinstance(annotation, ast.Constant) and isinstance(annotation.value, str):
        return annotation.value.split("|")[0].strip() in STORE_TYPES
    if isinstance(annotation, ast.BinOp):
        return _names_type(annotation.left) or _names_type(annotation.right)
    return isinstance(annotation, ast.Name) and annotation.id in STORE_TYPES


def _store_functions(trees: list[ast.Module]) -> set[str]:
    """Functions and methods anywhere in ``src`` declared to return a store."""
    return {
        node.name
        for tree in trees
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and _names_type(node.returns)
    }


def _is_store(node: ast.expr, names: set[str], functions: set[str]) -> bool:
    """Whether ``node`` evaluates to a store, as far as names and annotations tell."""
    if isinstance(node, ast.Name):
        return node.id in names or node.id in STORE_NAMES
    if isinstance(node, ast.Attribute):
        return node.attr in STORE_NAMES
    if isinstance(node, ast.Call):
        func = node.func
        name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
        if name in functions:
            return True
        return (
            isinstance(func, ast.Attribute)
            and isinstance(func.value, ast.Name)
            and func.value.id in STORE_TYPES
            and func.attr in {"open", "create"}
        )
    return False


def store_member_uses(source: str, functions: Iterable[str] = ()) -> set[str]:
    """``ProjectStore`` members accessed on a store in ``source`` (class-level uses included).

    A name holds a store if it is conventionally named (``store``), annotated with a store type
    in the same function, or assigned from an expression that is a store.
    """
    tree = ast.parse(source)
    functions = set(functions) | _store_functions([tree])
    used: set[str] = set()
    scopes: list[ast.AST] = [tree] + [
        n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)
    ]
    for scope in scopes:
        names: set[str] = set()
        for node in ast.walk(scope):
            if isinstance(node, ast.arg) and _names_type(node.annotation):
                names.add(node.arg)
            elif (
                isinstance(node, ast.AnnAssign)
                and _names_type(node.annotation)
                and isinstance(node.target, ast.Name)
            ):
                names.add(node.target.id)
        for node in ast.walk(scope):  # assignments from a store, after the annotations
            if isinstance(node, ast.Assign) and _is_store(node.value, names, functions):
                names.update(t.id for t in node.targets if isinstance(t, ast.Name))
        for node in ast.walk(scope):
            if not isinstance(node, ast.Attribute) or node.attr not in PROJECT_STORE_MEMBERS:
                continue
            value = node.value
            if (isinstance(value, ast.Name) and value.id in STORE_TYPES) or _is_store(
                value, names, functions
            ):
                used.add(node.attr)
    return used


def _scan_src() -> dict[str, set[str]]:
    """Member -> files that use it, over every module of ``src/literate`` but the store's own."""
    files = sorted(p for p in SRC.rglob("*.py") if p not in OWN)
    trees = [ast.parse(p.read_text(encoding="utf-8")) for p in files]
    functions = _store_functions(trees)
    found: dict[str, set[str]] = {}
    for path in files:
        for member in store_member_uses(path.read_text(encoding="utf-8"), functions):
            found.setdefault(member, set()).add(str(path.relative_to(SRC)))
    return found


@pytest.mark.parametrize(
    ("snippet", "expected"),
    [
        ("def f(store):\n    store.path\n", {"path"}),
        ("def f(s: ProjectStore):\n    s.version_path('report', 1)\n", {"version_path"}),
        ("def f(flow):\n    flow.store.file_path('a')\n", {"file_path"}),
        ("x = ProjectStore.open(root, 'a').path\n", {"open", "path"}),
        ("def f():\n    s = ProjectStore.open(r, 'a')\n    s.path\n", {"open", "path"}),
        (
            "def g() -> ProjectStore: ...\ndef f():\n    g().report_artifact_path('a')\n",
            {"report_artifact_path"},
        ),
        ("def f(store):\n    store._write_meta(m)\n", {"_write_meta"}),
        ("def f(paper, other: Path):\n    paper.path\n    other.read\n", set()),
    ],
)
def test_the_scan_finds_store_members(snippet: str, expected: set[str]) -> None:
    assert store_member_uses(snippet) == expected


def test_no_code_outside_the_store_uses_an_undeclared_member() -> None:
    found = _scan_src()
    undeclared = {m: sorted(f) for m, f in found.items() if m not in STORE_MEMBERS}
    pending = {m: f for m, f in undeclared.items() if m in REACH_PAST}
    assert {m: f for m, f in undeclared.items() if m not in REACH_PAST} == {}, (
        "declare these in Store (core/store_api.py) or use a Store member instead"
    )
    # the reach-past uses still waiting for H10-2, no more: drop an entry's use and it goes here
    assert set(pending) <= {"path", "version_path", "report_artifact_path", "file_path"}


def test_store_declares_every_member_used_outside_the_store() -> None:
    used = set(_scan_src()) - set(REACH_PAST)
    assert used <= STORE_MEMBERS
    # the scan sees the bulk of the interface, so it is looking at the right names
    assert {"append", "read", "meta", "list_papers", "open", "create", "list_projects"} <= used


def test_every_reach_past_use_has_a_declared_replacement() -> None:
    assert set(REACH_PAST) == {
        "path",
        "version_path",
        "report_artifact_path",
        "file_path",
        "_write_meta",
    }
    for member, replacements in REACH_PAST.items():
        assert member in PROJECT_STORE_MEMBERS and member not in STORE_MEMBERS
        for replacement in replacements:
            assert replacement in STORE_MEMBERS and replacement in PROJECT_STORE_MEMBERS


def test_store_declares_only_project_store_members() -> None:
    assert STORE_MEMBERS <= PROJECT_STORE_MEMBERS


def test_a_project_store_is_a_store(store: ProjectStore) -> None:
    # mypy checks the same in core/store_api.py; this is the runtime view of it
    as_store: Store = store
    assert as_store.slug == "demo"


# ---- the replacements ----------------------------------------------------------------------------


def test_location_replaces_path(store: ProjectStore, tmp_path: Path) -> None:
    assert store.location == str(store.path.resolve())
    assert ProjectStore.open(tmp_path, "demo").location == store.location


def test_events_since_replaces_reading_the_log_file(store: ProjectStore) -> None:
    assert store.read_events_since(0) == [] and store.last_event_number() == 0
    for kind in ("a", "b", "c"):
        store.append("events", Event(kind=kind))
    with (store.path / "events.jsonl").open("ab") as handle:  # a blank line, then a partial one
        handle.write(b'\n{"kind": "d"')
    assert [(n, e.kind) for n, e in store.read_events_since(0)] == [(1, "a"), (2, "b"), (3, "c")]
    assert [n for n, _ in store.read_events_since(2)] == [3]
    assert store.last_event_number() == 4  # the blank line keeps its number
    with (store.path / "events.jsonl").open("ab") as handle:
        handle.write(b', "stage": null}\n')
    assert [(n, e.kind) for n, e in store.read_events_since(3)] == [(5, "d")]
    with (store.path / "events.jsonl").open("a") as log:
        log.write('{"not": "an event"}\n')  # a bad line keeps its number and is passed over
    store.append("events", Event(kind="e"))
    assert [(n, e.kind) for n, e in store.read_events_since(5)] == [(7, "e")]


def test_version_info_replaces_version_path(store: ProjectStore) -> None:
    assert store.version_info("report", 1) is None
    store.write_version("report", "# Report é\n")
    info = store.version_info("report", 1)
    assert isinstance(info, StoredFile) and info.name == "report.v001.md"
    assert info.size == len("# Report é\n".encode()) and info.modified.tzinfo is not None
    assert store.read_version("report", 1).encode() == store.version_path("report", 1).read_bytes()  # type: ignore[union-attr]


def test_report_artifact_info_and_bytes_replace_report_artifact_path(store: ProjectStore) -> None:
    assert store.report_artifact_info("availability.zip") is None
    with pytest.raises(UnknownRecordError):
        store.read_report_artifact_bytes("availability.zip")
    with pytest.raises(ValueError):
        store.report_artifact_info("other.txt")
    store.write_report_artifact("availability.zip", b"PK\x03\x04\xff")
    info = store.report_artifact_info("availability.zip")
    assert info is not None and (info.name, info.size) == ("availability.zip", 5)
    assert isinstance(info.modified, datetime)
    assert store.read_report_artifact_bytes("availability.zip") == b"PK\x03\x04\xff"


def test_open_file_replaces_file_path(store: ProjectStore) -> None:
    store.add_file("paper.pdf", b"%PDF-1.7 bytes")
    with store.open_file("paper.pdf") as handle:
        assert handle.read() == b"%PDF-1.7 bytes"
    with pytest.raises(UnknownRecordError):
        store.open_file("missing.pdf")


def test_layout_files_replaces_walking_the_folder(store: ProjectStore) -> None:
    store.write_version("protocol", "questions: []\n")
    store.append("events", Event(kind="a"))
    store.write_report_artifact("prisma.md", "# PRISMA\n")
    (store.path / "searches" / "a-b").mkdir()
    (store.path / "searches" / "a-b" / "x.json").write_text("{}")
    (store.path / "searches" / "a").mkdir()
    (store.path / "searches" / "a" / "x.json").write_text("{}")
    (store.path / "reports" / ".hidden").write_text("no")
    names = (*BUNDLED, *BUNDLED_DIRS)
    expected = [
        (p.relative_to(store.path).as_posix(), p.read_bytes()) for p in _files(store.path, names)
    ]
    assert store.layout_files(names) == expected
    assert "reports/.hidden" not in dict(expected)


def test_update_meta_replaces_write_meta_and_re_reads(store: ProjectStore, tmp_path: Path) -> None:
    stale = ProjectStore.open(tmp_path, "demo")
    store.update_meta(protocol_version=3)
    assert stale.update_meta(name="Renamed").protocol_version == 3
    assert ProjectStore.open(tmp_path, "demo").meta == ProjectMeta.model_validate(
        {**store.meta.model_dump(), "protocol_version": 3, "name": "Renamed"}
    )
