"""The store suite run against the folder store, and the check that it tests every ``Store``
member (H10-2, #475). H10-3 adds the Postgres store here as a second subclass."""

from __future__ import annotations

import ast
import inspect
import textwrap

import pytest

from literate.core.store import ProjectStore
from literate.core.store_api import Store
from tests.core.store_suite import StoreSuite

STORE_MEMBERS = {n for n in vars(Store) if not n.startswith("_")}


class TestFolderStore(StoreSuite):
    """``ProjectStore``, the folder of SPEC §3.1."""

    @pytest.fixture
    def store_type(self) -> type[Store]:
        return ProjectStore


def members_used(test: object) -> set[str]:
    """Attribute names a test function reads, from its source."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(test)))  # type: ignore[arg-type]
    return {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}


def test_the_suite_uses_every_store_member() -> None:
    tests = [getattr(StoreSuite, n) for n in dir(StoreSuite) if n.startswith("test_")]
    used = set().union(*(members_used(t) for t in tests))
    assert sorted(STORE_MEMBERS - used) == [], "add a test for these to tests/core/store_suite.py"


def test_members_used_reads_attributes() -> None:
    def sample(store: Store) -> None:
        store.read_note("p1")
        _ = store.meta.name

    assert {"read_note", "meta", "name"} <= members_used(sample)
    assert "list_files" not in members_used(sample)
