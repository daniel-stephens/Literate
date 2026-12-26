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

    def test_a_decision_line_still_being_written_waits(self, store: Store) -> None:
        """#847: the folder log is read from a byte offset; a line with no newline yet is not
        returned and the cursor stays before it, then it is returned once finished."""
        from tests.core.store_suite import decision

        store.append("decisions", decision(paper_id="p1"))
        cursor, first = store.read_decisions_since(0)
        assert [d.paper_id for d in first] == ["p1"]
        line = decision(paper_id="p2").model_dump_json().encode() + b"\n"
        path = store._path / "decisions.jsonl"  # type: ignore[attr-defined]
        with open(path, "ab") as handle:
            handle.write(line[:20])  # half written
        assert store.read_decisions_since(cursor) == (cursor, [])
        with open(path, "ab") as handle:
            handle.write(line[20:])
        later, new = store.read_decisions_since(cursor)
        assert [d.paper_id for d in new] == ["p2"] and later == cursor + len(line)

    def test_a_bad_decision_line_is_named_by_its_own_offset(self, store: Store) -> None:
        """#847: the error names the bad line's offset, not where the read began."""
        from literate.core.store import CorruptProjectError
        from tests.core.store_suite import decision

        good = decision(paper_id="p1").model_dump_json().encode() + b"\n"
        path = store._path / "decisions.jsonl"  # type: ignore[attr-defined]
        start = path.stat().st_size
        with open(path, "ab") as handle:
            handle.write(good + b"{not json}\n")
        with pytest.raises(CorruptProjectError, match=f"at byte {start + len(good)}:"):
            store.read_decisions_since(start)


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
