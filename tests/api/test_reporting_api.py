"""Registration, funding and competing interests over the API (H8-13, #430)."""

from __future__ import annotations

from starlette.testclient import TestClient

from literate.core.reporting import REPORTING_UPDATED
from literate.export.prisma2020 import prisma_2020_checklist
from tests.api.backends import ApiBackend

BODY = {
    "by": "dana",
    "registration": {
        "registry": "OSF Registries",
        "id": "10.17605/OSF.IO/ABCDE",
        "registered_on": "2026-11-02",
    },
    "funding": "NIST grant 70NANB",
    "competing_interests": "None declared.",
}


def _client(backend: ApiBackend) -> TestClient:
    client = backend.client(raise_server_exceptions=False)
    made = client.post("/projects", json={"slug": "sr", "name": "SR", "review_type": "systematic"})
    assert made.status_code == 201
    return client


def test_reporting_details_round_trip_into_the_checklist(backend: ApiBackend) -> None:
    client = _client(backend)
    assert client.get("/projects/sr/reporting").json() == {
        "registration": None,
        "not_registered": False,
        "funding": None,
        "competing_interests": None,
    }
    saved = client.put("/projects/sr/reporting", json=BODY)
    assert saved.status_code == 200, saved.text
    assert saved.json()["registration"]["id"] == "10.17605/OSF.IO/ABCDE"
    assert client.get("/projects/sr/reporting").json() == saved.json()
    store = backend.open("sr")
    items = {i.item: i for i in prisma_2020_checklist(store).items}
    assert items["24a"].status == "reported" and "OSF Registries" in items["24a"].recorded
    assert "NIST grant" in items["25"].recorded
    assert "None declared." in items["26"].recorded
    events = [e for e in store.read("events") if e.kind == REPORTING_UPDATED]
    assert [(e.by, e.data["changed"]) for e in events] == [
        ("dana", ["registration", "funding", "competing_interests"])
    ]


def test_blank_text_clears_and_no_change_logs_nothing(backend: ApiBackend) -> None:
    client = _client(backend)
    assert client.put("/projects/sr/reporting", json=BODY).is_success
    cleared = client.put(
        "/projects/sr/reporting",
        json={**BODY, "registration": None, "funding": "  ", "competing_interests": None},
    )
    assert cleared.json() == {
        "registration": None,
        "not_registered": False,
        "funding": None,
        "competing_interests": None,
    }
    assert client.put("/projects/sr/reporting", json={"by": "dana"}).is_success  # same: no event
    store = backend.open("sr")
    assert len([e for e in store.read("events") if e.kind == REPORTING_UPDATED]) == 2
    assert store.meta.funding is None


def test_refusals(backend: ApiBackend) -> None:
    client = _client(backend)
    agent = client.as_user("agent", "sr").put(
        "/projects/sr/reporting", json={**BODY, "by": "agent"}
    )
    assert agent.status_code == 422 and "human id" in agent.json()["detail"]
    bad_date = {**BODY, "registration": {**BODY["registration"], "registered_on": "soon"}}  # type: ignore[dict-item]
    assert client.put("/projects/sr/reporting", json=bad_date).status_code == 422
    assert client.get("/projects/nope/reporting").status_code == 404
    assert backend.open("sr").meta.registration is None


def test_a_person_records_that_the_review_is_not_registered(backend: ApiBackend) -> None:
    """#747: item 24a asks the report to say so; "nothing recorded" is not the same statement."""
    client = _client(backend)
    store = backend.open("sr")
    unsaid = {i.item: i for i in prisma_2020_checklist(store).items}["24a"]
    assert unsaid.status == "not reported" and "whether the review is registered" in unsaid.recorded
    saved = client.put("/projects/sr/reporting", json={"by": "dana", "not_registered": True})
    assert saved.status_code == 200 and saved.json()["not_registered"] is True
    item = {i.item: i for i in prisma_2020_checklist(backend.open("sr")).items}["24a"]
    assert (item.status, item.recorded) == (
        "reported",
        "The review was not registered (recorded by dana).",
    )
    both = client.put("/projects/sr/reporting", json={**BODY, "not_registered": True})
    assert both.status_code == 422 and "cannot be recorded as not registered" in both.text
    # a registration recorded later takes the statement back
    assert client.put("/projects/sr/reporting", json=BODY).json()["not_registered"] is False
    events = [e for e in backend.open("sr").read("events") if e.kind == REPORTING_UPDATED]
    assert events[0].data["changed"] == ["not_registered"]
    assert events[-1].data["changed"][:2] == ["registration", "not_registered"]
