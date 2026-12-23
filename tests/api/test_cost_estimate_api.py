"""``GET /projects/{slug}/cost-estimate``: a run's cost before it starts (H13-5a)."""

from __future__ import annotations

import pytest

from literate.core.models import PaperRecord
from literate.runtime.cost import CostTracker
from literate_server import members
from tests.api.backends import ApiBackend

pytestmark = pytest.mark.postgres


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LITERATE_RUNTIME", "openai")
    monkeypatch.delenv("LITERATE_OPENAI_MODEL", raising=False)
    monkeypatch.setenv("LITERATE_BUDGET_USD", "25")


def test_the_estimate_answers_range_budget_spent_left_and_fits(backend: ApiBackend) -> None:
    flow = backend.create("demo")
    for n in range(12):
        flow.store.write_paper(PaperRecord(id=f"p-{n:02d}", title=f"Paper {n}"))
    CostTracker(flow.store, budget_usd=25.0).record(
        runtime="openai",
        model="gpt-4o",
        tokens_in=400_000,
        tokens_out=0,
        stage="scoping",
        prompt_hash="h",
    )  # $1
    client = backend.client()
    assert client.put("projects/demo/config", json={"by": "x", "budget_usd": 5}).status_code == 200
    answer = client.get("projects/demo/cost-estimate?run=filter")
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert (body["run"], body["checkpoint"], body["items"], body["unit"]) == (
        "filter",
        "filter",
        12,
        "paper",
    )
    assert (body["runtime"], body["model"], body["source"]) == ("openai", "gpt-4o-mini", "defaults")
    assert (body["budget_usd"], body["spent_usd"], body["left_usd"]) == (5.0, 1.0, 4.0)
    assert body["fits"] == "yes"
    mine, *others = body["estimates"]
    assert mine["model"] == "gpt-4o-mini" and mine["configured"] is True
    assert 0 < mine["low_usd"] < mine["high_usd"]
    assert set(mine) == {"model", "low_usd", "high_usd", "configured", "price_source"}
    pro = next(e for e in others if e["model"] == "gpt-5-pro")
    assert pro["high_usd"] > mine["high_usd"] and pro["configured"] is False


def test_an_unknown_run_is_refused(backend: ApiBackend) -> None:
    backend.create("demo")
    answer = backend.client().get("projects/demo/cost-estimate?run=launch")
    assert answer.status_code == 422 and "no agent run 'launch'" in answer.json()["detail"]
    assert backend.client().get("projects/demo/cost-estimate").status_code == 422


def test_404_and_reads_as_the_project_routes_do(backend: ApiBackend) -> None:
    backend.create("demo")
    owner = backend.client()
    assert owner.get("projects/ghost/cost-estimate?run=filter").status_code == 404
    outsider = backend.client(user="ben")
    refused = outsider.get("projects/demo/cost-estimate?run=filter")
    assert refused.status_code == 404 and refused.json() == {"detail": "no project 'demo'"}
    backend.own("demo", "rita", members.READ_ONLY)  # a read: any member may see it
    assert (
        backend.client(user="rita").get("projects/demo/cost-estimate?run=review").status_code == 200
    )
    assert backend.client(login=False).get(
        "projects/demo/cost-estimate?run=filter"
    ).status_code in (
        401,
        403,
    )
