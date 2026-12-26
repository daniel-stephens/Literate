"""The amendment routes (H1-11b)."""

from __future__ import annotations

from pathlib import Path

from literate.core.flow import ProjectFlow
from tests.api.backends import ApiBackend
from tests.core.test_amend import _text
from tests.stages.test_review import _to_review

HUMAN = "dana"
URL = "/projects/demo/protocol/amendments"


def test_amend_and_list(backend: ApiBackend, tmp_path: Path) -> None:
    _to_review(ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping"))
    client = backend.client()
    assert client.get(URL).json() == {"amendments": []}
    text = _text(inclusion=[{"id": "I1", "text": "Evaluates a large language model"}])
    made = client.post(URL, json={"by": HUMAN, "text": text, "reason": "Large models only."})
    assert made.status_code == 200, made.text
    body = made.json()
    assert (body["from_version"], body["version"], body["went_back_to"]) == (1, 2, "filter")
    assert (body["checkpoint"], body["status"]) == ("filter", "awaiting_review")
    assert body["changes"]["criteria"] == [{"id": "I1", "change": "changed"}]
    (listed,) = client.get(URL).json()["amendments"]
    assert listed["reason"] == "Large models only." and listed["by"] == HUMAN


def test_refusals(backend: ApiBackend, tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    client = backend.client()
    early = client.post(URL, json={"by": HUMAN, "text": _text(), "reason": "Why"})
    assert early.status_code == 409 and "edit the draft instead" in early.json()["detail"]
    _to_review(flow)
    same = client.post(URL, json={"by": HUMAN, "text": _text(), "reason": "Why"})
    assert same.status_code == 422 and "changes nothing" in same.json()["detail"]
    agent = client.as_user("review-agent", "demo").post(
        URL, json={"by": "review-agent", "text": _text(review_question="Q?"), "reason": "Why"}
    )
    assert agent.status_code == 403  # an account named like an agent (literate_server.actor)
    blank = client.post(URL, json={"by": HUMAN, "text": _text(review_question="Q?"), "reason": ""})
    assert blank.status_code == 422
    assert client.get(URL).json() == {"amendments": []}


def test_an_amendment_of_a_replaced_version_is_refused(backend: ApiBackend, tmp_path: Path) -> None:
    """#324: an amendment names the version it was written against; when another amendment
    replaced it meanwhile, it is refused instead of undoing the newer one. Without a base
    version (an older client) it is not checked."""
    _to_review(ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping"))
    client = backend.client()
    first = _text(inclusion=[{"id": "I1", "text": "Evaluates a large language model"}])
    body = {"by": HUMAN, "text": first, "reason": "Large models only.", "base_version": 1}
    assert client.post(URL, json=body).status_code == 200  # v1 was in force: v2 now
    stale = _text(review_question="Q?")
    late = client.post(URL, json={**body, "text": stale, "reason": "Another", "base_version": 1})
    assert late.status_code == 409
    assert "written against protocol v1, but v2 is in force now" in late.json()["detail"]
    assert len(client.get(URL).json()["amendments"]) == 1  # nothing written
    fresh = client.post(URL, json={**body, "text": stale, "reason": "Another", "base_version": 2})
    assert fresh.status_code == 200 and fresh.json()["version"] == 3
    unchecked = _text(review_question="Q again?")
    old = client.post(URL, json={"by": HUMAN, "text": unchecked, "reason": "From an old page"})
    assert old.status_code == 200  # no base version: not checked, as before
    fresh_body = {"by": HUMAN, "text": _text(review_question="Q3?"), "reason": "Why"}
    assert client.post(URL, json={**fresh_body, "base_version": 0}).status_code == 422


def test_before_scoping_is_approved_the_refusal_says_to_edit_the_draft(
    backend: ApiBackend, tmp_path: Path
) -> None:
    """#324 R1-1: the version check comes after the usual refusals, so a project still at
    scoping is told to edit the draft, not that v0 is in force."""
    ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    client = backend.client()
    body = {"by": HUMAN, "text": _text(), "reason": "Why", "base_version": 1}
    early = client.post(URL, json=body)
    assert early.status_code == 409 and "edit the draft instead" in early.json()["detail"]
