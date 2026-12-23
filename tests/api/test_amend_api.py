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
