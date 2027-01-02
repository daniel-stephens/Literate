"""Attempts (H13-4a, #629): branching a project copies its records at the branch point and never
changes the original; the family list, the roles that may branch, and the folder store's refusal."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from literate.core.models import ChatMessage, Event, PageText
from literate.core.store import (
    ATTEMPT_STARTED,
    CONFIG_FILE,
    LOGS,
    META_FILE,
    SUBDIRS,
    AttemptsNotSupportedError,
    ProjectStore,
)
from literate.core.store_api import Store
from literate_server import members
from tests.api.backends import TEST_USER, ApiBackend
from tests.core.store_suite import _one_of_each_log, decision, paper
from tests.server.test_members_routes import _client

pytestmark = pytest.mark.postgres

EVERYTHING = (META_FILE, CONFIG_FILE, *(f"{log}.jsonl" for log in LOGS), *SUBDIRS, "attachments")
"""Every top-level name of the folder layout: ``layout_files`` of these is the whole project."""


def _postgres() -> Any:
    from literate_server.store.postgres import PostgresStore

    return PostgresStore


def _layout(store: Store) -> dict[str, bytes]:
    return dict(store.layout_files(EVERYTHING))


def _full(store: Store) -> None:
    """Give ``store`` a record of every kind the store keeps."""
    for log, record in _one_of_each_log().items():
        store.append(log, record)  # type: ignore[arg-type]
    store.write_version("protocol", "questions: []\n")
    store.write_version("brief", "the brief\n")
    store.write_paper(paper("p1"))
    store.write_pages("p1", [PageText(page=1, text="page one")])
    store.write_note("p1", "a note")
    store.add_file("library.ris", b"TY  - JOUR\nER  -\n")
    store.add_attachment("scope.txt", b"scope", "scope")
    store.add_attachment("old.txt", b"old", "old")
    store.withdraw_attachment("old.txt")
    store.write_report_artifact("prisma.md", "# PRISMA\n")
    store.write_config_text("llm: {}\n")
    store.update_meta(funding="a grant")


def test_an_attempt_has_every_record_at_the_branch_point(db: None, tmp_path: Path) -> None:
    original = _postgres().create(tmp_path, "demo", "Demo", "scoping")
    _full(original)
    before = _layout(original)
    point = original.last_event_number()

    attempt = original.branch("Other criteria", "dana", "try narrower criteria")

    assert attempt.slug == "demo-attempt-1"
    assert attempt.meta.name == "Other criteria" and attempt.meta.funding == "a grant"
    assert _layout(original) == before  # the original is not touched
    copied = _layout(attempt)
    for path, data in before.items():
        if path not in (META_FILE, "events.jsonl"):
            assert copied[path] == data, path
    assert set(copied) == set(before)
    events = attempt.read("events")
    assert events[:-1] == original.read("events")
    started = events[-1]
    assert started.kind == ATTEMPT_STARTED and started.by == "dana"
    assert started.data == {"from": "demo", "point": point, "note": "try narrower criteria"}
    assert attempt.read_file("library.ris") == original.read_file("library.ris")
    assert attempt.read_pages("p1") == original.read_pages("p1")


def test_writes_to_an_attempt_and_to_its_original_stay_apart(db: None, tmp_path: Path) -> None:
    original = _postgres().create(tmp_path, "demo", "Demo", "scoping")
    _full(original)
    attempt = original.branch("Attempt", "dana")
    kept_original, kept_attempt = _layout(original), _layout(attempt)

    attempt.append("decisions", decision(paper_id="p2", decision="exclude", reason="off topic"))
    attempt.write_version("protocol", "questions: [changed]\n")
    attempt.append("events", Event(kind="note", data={"x": 1}))
    attempt.write_paper(paper("p1", year=2020))
    attempt.add_file("library.ris", b"changed")
    assert _layout(original) == kept_original

    original.append("chat", ChatMessage(role="user", text="more"))
    original.write_version("protocol", "questions: [other]\n")
    original.write_note("p1", "changed note")
    reopened = _postgres().open(tmp_path, attempt.slug)
    assert [c.text for c in reopened.read("chat")] == ["search for more papers"]
    assert reopened.read_note("p1") == "a note"
    assert reopened.list_versions("protocol") == [1, 2]
    assert reopened.read_version("protocol", 2) == "questions: [changed]\n"
    assert _layout(attempt) != kept_attempt  # its own writes are kept


def test_the_folder_store_refuses_an_attempt(tmp_path: Path) -> None:
    store = ProjectStore.create(tmp_path, "demo", "Demo", "scoping")
    before = sorted(p.name for p in tmp_path.iterdir())
    with pytest.raises(AttemptsNotSupportedError, match="cannot make attempts"):
        store.branch("Attempt", "dana")
    assert sorted(p.name for p in tmp_path.iterdir()) == before


def _branch(client: Any, slug: str, name: str) -> dict[str, Any]:
    answer = client.post(f"projects/{slug}/attempts", json={"by": "x", "name": name})
    assert answer.status_code == 201, answer.text
    made: dict[str, Any] = answer.json()
    return made


def test_the_family_lists_the_root_and_nested_attempts(backend: ApiBackend) -> None:
    backend.create("demo")
    backend.own("demo", "ana", members.REVIEWER)
    owner = backend.client()
    first = _branch(owner, "demo", "Wider queries")
    assert first["slug"] == "demo-attempt-1" and first["parent"] == "demo"
    assert first["made_by"] == TEST_USER and first["checkpoint"] == "project"
    ana = _client(backend, "ana")  # a reviewer may branch, and owns what she makes
    nested = _branch(ana, "demo-attempt-1", "Narrower criteria")
    assert nested["slug"] == "demo-attempt-2" and nested["made_by"] == "ana"

    listed = owner.get("projects/demo-attempt-2/attempts")
    assert listed.status_code == 200, listed.text
    family = listed.json()
    assert family["root"] == "demo"
    rows = {p["slug"]: p for p in family["projects"]}
    assert [p["slug"] for p in family["projects"]] == ["demo", "demo-attempt-1", "demo-attempt-2"]
    assert rows["demo"]["parent"] is None and rows["demo"]["point"] is None
    assert rows["demo-attempt-2"]["parent"] == "demo-attempt-1"
    events = backend.open("demo-attempt-1").read("events")
    assert rows["demo-attempt-2"]["point"] == len(events)
    assert {p["status"] for p in family["projects"]} == {"awaiting_review"}

    status = owner.get("projects/demo-attempt-2").json()
    assert status["attempt_of"] == {"slug": "demo-attempt-1", "point": len(events)}
    assert owner.get("projects/demo").json()["attempt_of"] is None
    roles = ana.get("projects/demo-attempt-2/members").json()["members"]
    assert {r["username"]: r["role"] for r in roles} == {TEST_USER: "owner", "ana": "owner"}
    roles = owner.get("projects/demo-attempt-1/members").json()["members"]
    assert {r["username"]: r["role"] for r in roles} == {TEST_USER: "owner", "ana": "reviewer"}


def test_the_family_finds_every_maker_in_one_query(
    backend: ApiBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    # #631: one query over the event log for the whole family, not one per project
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from literate_server.routes import attempts

    backend.create("demo")
    backend.own("demo", "ana", members.REVIEWER)
    _branch(backend.client(), "demo", "Wider queries")
    _branch(_client(backend, "ana"), "demo-attempt-1", "Narrower criteria")  # holds a copied start
    _branch(backend.client(), "demo", "A third way")
    projects = attempts.family("demo")
    with CaptureQueriesContext(connection) as queries:
        made_by = attempts.makers(projects)
    assert len(queries) == 1
    by_slug = {p.slug: made_by.get(p.pk) for p in projects}
    assert by_slug == {
        "demo": None,
        "demo-attempt-1": TEST_USER,
        "demo-attempt-2": "ana",  # not the maker of the attempt it was branched from
        "demo-attempt-3": TEST_USER,
    }
    # the route too: one lookup for the whole family, not one per project (its queries run on
    # the server's own connection, so the calls are counted instead)
    calls: list[list[str]] = []
    real = attempts.makers

    def counted(listed: list[Any]) -> dict[int, str | None]:
        calls.append([p.slug for p in listed])
        return real(listed)

    monkeypatch.setattr(attempts, "makers", counted)
    listed = backend.client().get("projects/demo/attempts").json()["projects"]
    assert {p["slug"]: p["made_by"] for p in listed} == by_slug
    assert calls == [list(by_slug)]


def test_read_only_gets_403_and_a_non_member_404(backend: ApiBackend) -> None:
    backend.create("demo")
    backend.own("demo", "carl", members.READ_ONLY)
    carl = _client(backend, "carl")
    refused = carl.post("projects/demo/attempts", json={"by": "carl", "name": "Mine"})
    assert refused.status_code == 403, refused.text
    assert carl.get("projects/demo/attempts").status_code == 200  # reading is allowed
    eve = _client(backend, "eve")
    for answer in (
        eve.post("projects/demo/attempts", json={"by": "eve", "name": "Mine"}),
        eve.get("projects/demo/attempts"),
    ):
        assert answer.status_code == 404, answer.text
    assert backend.store_type.list_projects(backend.root) == ["demo"]


def test_the_family_leaves_out_projects_the_caller_is_not_on(backend: ApiBackend) -> None:
    backend.create("demo")
    owner = backend.client()
    _branch(owner, "demo", "Second")
    backend.own("demo-attempt-1", "ana", members.READ_ONLY)
    ana = _client(backend, "ana")
    family = ana.get("projects/demo-attempt-1/attempts").json()
    assert family["root"] is None
    assert [p["slug"] for p in family["projects"]] == ["demo-attempt-1"]


def test_an_attempt_keeps_a_connection_only_for_its_owner(backend: ApiBackend) -> None:
    """A reviewer's attempt does not run on the owner's connection (and key, and budget); the
    owner's own attempt does (#630 R1-1)."""
    from cryptography.fernet import Fernet

    from literate.core.review_config import load_config
    from literate_server.connections import secret

    backend.create("demo")
    os.environ[secret.SECRET_ENV] = Fernet.generate_key().decode()
    try:
        owner = backend.client()
        made = owner.post(
            "connections",
            json={
                "name": "Lab",
                "kind": "openai",
                "model": "gpt-4.1",
                "api_key": "sk-not-real-12345",
            },
        ).json()
        named = owner.put(
            "projects/demo/config",
            json={"by": TEST_USER, "connection": made["id"], "tasks": {"chat": made["id"]}},
        )
        assert named.status_code == 200, named.text
        backend.own("demo", "ben", members.REVIEWER)
        ben = _client(backend, "ben")
        theirs = ben.post("projects/demo/attempts", json={"by": "ben", "name": "  Ben's  "}).json()
        assert theirs["name"] == "Ben's"
        assert load_config(backend.open(theirs["slug"])).connection is None
        assert load_config(backend.open(theirs["slug"])).tasks == {}  # a task's too (#1057)
        mine = owner.post("projects/demo/attempts", json={"by": TEST_USER, "name": "Mine"}).json()
        assert load_config(backend.open(mine["slug"])).connection == made["id"]
        assert load_config(backend.open(mine["slug"])).tasks == {"chat": made["id"]}
        assert load_config(backend.open("demo")).connection == made["id"]  # the original keeps it
    finally:
        del os.environ[secret.SECRET_ENV]


def test_a_superuser_asking_of_no_project_gets_404(backend: ApiBackend) -> None:
    from django.contrib.auth import get_user_model

    backend.create("demo")
    _client(backend, "root")
    get_user_model().objects.filter(username="root").update(is_superuser=True)
    root = _client(backend, "root")
    assert root.get("projects/nothing/attempts").status_code == 404


def test_the_project_list_names_each_attempts_original(backend: ApiBackend) -> None:
    backend.create("demo")
    owner = backend.client()
    _branch(owner, "demo", "Wider queries")
    _branch(owner, "demo-attempt-1", "Narrower criteria")
    listed = owner.get("projects").json()
    assert sorted(listed["projects"]) == ["demo", "demo-attempt-1", "demo-attempt-2"]
    assert listed["attempt_of"] == {"demo-attempt-1": "demo", "demo-attempt-2": "demo-attempt-1"}
    backend.own("demo-attempt-2", "ana", members.READ_ONLY)  # only what ana may see is listed
    assert _client(backend, "ana").get("projects").json() == {
        "projects": ["demo-attempt-2"],
        "attempt_of": {"demo-attempt-2": "demo-attempt-1"},
    }
