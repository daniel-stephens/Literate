"""``by`` is the logged-in user (H12-3, ``literate_server.actor``): every route that takes ``by``
records the session's username, whatever the client sent; a read-only member cannot screen;
``adduser`` does not create an account named like an agent."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Annotated, Any, Union

import pytest
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from pydantic import BaseModel

from literate_server import actor, members
from literate_server.api import create_api
from tests.api.backends import TEST_USER, ApiBackend
from tests.api.test_person_routes import _at_filter, _at_upload
from tests.ingest.pdfgen import make_pdf

pytestmark = pytest.mark.postgres

MALLORY = "mallory"
"""A name the client sends that is not the logged-in user's."""

BY_ROUTES = {
    ("PUT", "/projects/{slug}/files/{name}"),  # ?by= (the raw body is the PDF)
    ("PUT", "/projects/{slug}/attachments/{name}"),
    ("DELETE", "/projects/{slug}/attachments/{name}"),
    ("POST", "/projects/{slug}/checkpoints/{checkpoint}/approve"),
    ("POST", "/projects/{slug}/decisions"),
    ("POST", "/projects/{slug}/answers"),
    ("POST", "/projects/{slug}/dual/adjudications"),
}
"""Some of the routes that take ``by``: the route-table test finds them all by their signature;
these make sure it finds the kinds there are (query, body)."""


def test_every_route_with_by_records_the_session_user(backend: ApiBackend) -> None:
    backend.database()
    found = set()
    for operation in actor.operations(create_api(backend.root, urls_namespace="api-actor")):
        for name, parameter in operation.signature.signature.parameters.items():
            # a body the wrapper cannot read (a dict, Any) could carry a `by` it misses
            assert parameter.annotation not in (dict, Any) and not str(
                parameter.annotation
            ).startswith("dict"), (operation.path, name)
        query, bodies = actor.by_parameters(operation)
        if query or bodies:
            for method in operation.methods:
                found.add((method, operation.path))
            assert getattr(operation.view_func, actor.WRAPPED, False), operation.path
    assert found >= BY_ROUTES
    assert len(found) >= 40  # approvals, decisions, answers, overturns, appraisal, config, …


def test_an_approval_naming_someone_else_is_recorded_as_the_user(backend: ApiBackend) -> None:
    backend.create("demo")
    response = backend.client().post(
        "/projects/demo/checkpoints/project/approve", json={"by": MALLORY}
    )
    assert response.status_code == 200, response.text
    approvals = [e for e in backend.open("demo").read("events") if e.kind == "stage.approve"]
    assert [e.by for e in approvals] == [TEST_USER]


def test_a_decision_and_an_upload_naming_someone_else(backend: ApiBackend, tmp_path: Path) -> None:
    client = backend.client()
    _at_filter(tmp_path)
    decided = client.post(
        "/projects/filt/decisions",
        json={"by": MALLORY, "rows": [{"paper": "p-abs", "decision": "include", "reason": "r"}]},
    )
    assert decided.status_code == 200, decided.text
    assert decided.json()["recorded"][0]["by"] == TEST_USER
    _at_upload(tmp_path)
    pdf = make_pdf([["A paper about LLM evaluation"]])
    response = client.put(f"/projects/up/files/paper.pdf?by={MALLORY}", content=pdf)
    assert response.status_code == 200, response.text
    events = backend.open("up").read("events")
    assert MALLORY not in str(events)
    assert events[-1].kind == "stage.submit" and events[-1].by == TEST_USER


def test_the_named_user_is_recorded_for_another_account(backend: ApiBackend) -> None:
    backend.create("demo")
    backend.own("demo", "ben", members.REVIEWER)
    ben = backend.client(user="ben")
    response = ben.post("/projects/demo/checkpoints/project/approve", json={"by": TEST_USER})
    assert response.status_code == 200, response.text
    assert backend.open("demo").read("events")[-1].by == "ben"


def test_a_read_only_member_cannot_screen(backend: ApiBackend, tmp_path: Path) -> None:
    _at_filter(tmp_path)
    backend.own("filt", "rita", members.READ_ONLY)
    before = len(backend.open("filt").read("decisions"))
    rita = backend.client(user="rita")
    refused = rita.post(
        "/projects/filt/decisions",
        json={"by": "rita", "rows": [{"paper": "p-abs", "decision": "include", "reason": "r"}]},
    )
    assert refused.status_code == 403
    assert refused.json() == {"detail": members.READ_ONLY_REFUSED}
    assert len(backend.open("filt").read("decisions")) == before


@pytest.mark.parametrize("username", ["filter-agent", "literate-cli"])
def test_an_account_named_like_an_agent_cannot_act(backend: ApiBackend, username: str) -> None:
    """``createsuperuser`` can still make such an account; it cannot approve, upload or decide.
    The reserved names are refused by the core
    (``tests/api/test_app.py::test_approve_needs_a_person``)."""
    backend.create("demo")
    backend.own("demo", username, members.REVIEWER)
    client = backend.client(user=username)
    response = client.post("/projects/demo/checkpoints/project/approve", json={"by": "dana"})
    assert response.status_code == 403
    assert response.json() == {"detail": actor.NOT_A_PERSON}
    events = backend.open("demo").read("events")
    assert not [e for e in events if e.kind == "stage.approve"]


def test_the_models_inside_an_optional_or_annotated_body_are_found() -> None:
    class WithBy(BaseModel):
        by: str = ""

    class WithoutBy(BaseModel):
        name: str = ""

    assert actor._models(WithBy | None) == [WithBy]
    assert actor._models(Union[WithBy, None]) == [WithBy]  # noqa: UP007 (typing.Union)
    assert actor._models(Annotated[WithBy | None, "body"]) == [WithBy]
    assert actor._models(WithoutBy | WithBy) == [WithoutBy, WithBy]
    assert actor._models(str | None) == []


@pytest.mark.parametrize("username", ["agent", "auto", "filter-agent", "literate-cli"])
def test_adduser_refuses_a_name_kept_for_the_agents(
    backend: ApiBackend, monkeypatch: pytest.MonkeyPatch, username: str
) -> None:
    backend.database()
    monkeypatch.setenv("LITERATE_NEW_PASSWORD", "a long enough passphrase 42")
    get_user_model().objects.filter(username=username).delete()  # users outlive a test
    with pytest.raises(CommandError, match="kept for the agents"):
        call_command("adduser", username, stdout=io.StringIO())
    assert not get_user_model().objects.filter(username=username).exists()
