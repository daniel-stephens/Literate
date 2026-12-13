"""Registration, funding and competing interests over the API (H8-13, #430)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from literate.api.app import create_app
from literate.core.reporting import REPORTING_UPDATED
from literate.core.store import ProjectStore
from literate.export.prisma2020 import prisma_2020_checklist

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


def _client(tmp_path: Path) -> TestClient:
    client = TestClient(create_app(tmp_path), raise_server_exceptions=False)
    made = client.post("/projects", json={"slug": "sr", "name": "SR", "review_type": "systematic"})
    assert made.status_code == 201
    return client


def test_reporting_details_round_trip_into_the_checklist(tmp_path: Path) -> None:
    client = _client(tmp_path)
    assert client.get("/projects/sr/reporting").json() == {
        "registration": None,
        "funding": None,
        "competing_interests": None,
    }
    saved = client.put("/projects/sr/reporting", json=BODY)
    assert saved.status_code == 200, saved.text
    assert saved.json()["registration"]["id"] == "10.17605/OSF.IO/ABCDE"
    assert client.get("/projects/sr/reporting").json() == saved.json()
    store = ProjectStore.open(tmp_path, "sr")
    items = {i.item: i for i in prisma_2020_checklist(store).items}
    assert items["24a"].status == "reported" and "OSF Registries" in items["24a"].recorded
    assert "NIST grant" in items["25"].recorded
    assert "None declared." in items["26"].recorded
    events = [e for e in store.read("events") if e.kind == REPORTING_UPDATED]
    assert [(e.by, e.data["changed"]) for e in events] == [
        ("dana", ["registration", "funding", "competing_interests"])
    ]


def test_blank_text_clears_and_no_change_logs_nothing(tmp_path: Path) -> None:
    client = _client(tmp_path)
    assert client.put("/projects/sr/reporting", json=BODY).is_success
    cleared = client.put(
        "/projects/sr/reporting",
        json={**BODY, "registration": None, "funding": "  ", "competing_interests": None},
    )
    assert cleared.json() == {"registration": None, "funding": None, "competing_interests": None}
    assert client.put("/projects/sr/reporting", json={"by": "dana"}).is_success  # same: no event
    store = ProjectStore.open(tmp_path, "sr")
    assert len([e for e in store.read("events") if e.kind == REPORTING_UPDATED]) == 2
    assert store.meta.funding is None


def test_refusals(tmp_path: Path) -> None:
    client = _client(tmp_path)
    agent = client.put("/projects/sr/reporting", json={**BODY, "by": "agent"})
    assert agent.status_code == 422 and "human id" in agent.json()["detail"]
    bad_date = {**BODY, "registration": {**BODY["registration"], "registered_on": "soon"}}  # type: ignore[dict-item]
    assert client.put("/projects/sr/reporting", json=bad_date).status_code == 422
    assert client.get("/projects/nope/reporting").status_code == 404
    assert ProjectStore.open(tmp_path, "sr").meta.registration is None
