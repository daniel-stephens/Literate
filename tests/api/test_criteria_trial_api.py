"""The criteria trial over the API (H7-2a, #351)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from literate.core.flow import ProjectFlow
from literate.core.protocol import protocol_to_yaml
from literate.core.store import ProjectStore
from literate.runtime.fake import FakeTurn
from tests.api.test_run import Factory, _wait, client, factory  # noqa: F401  (fixtures)
from tests.stages.test_filter import PAPERS, PROTOCOL, _output


def _draft(tmp_path: Path, papers: tuple = PAPERS) -> None:  # type: ignore[type-arg]
    flow = ProjectFlow(ProjectStore.open(tmp_path, "demo"))
    for paper in papers:
        flow.store.write_paper(paper)
    flow.start_drafting("scoping", by="scoping-agent")
    flow.store.write_version("protocol", protocol_to_yaml(PROTOCOL))
    flow.submit("scoping", by="scoping-agent")


def test_a_trial_runs_as_a_job_and_is_read_back(
    client: TestClient,  # noqa: F811
    factory: Factory,  # noqa: F811
    tmp_path: Path,
) -> None:
    assert client.get("/projects/demo/checkpoints/scoping/criteria-trial").json() is None
    _draft(tmp_path)
    factory.scripts.append([FakeTurn.final(_output(e1="met"))])
    started = client.post("/projects/demo/checkpoints/scoping/criteria-trial", json={})
    assert started.status_code == 202, started.text
    done = _wait(client, started.json()["job_id"])
    assert done["state"] == "done", done
    view = client.get("/projects/demo/checkpoints/scoping/criteria-trial").json()
    assert view["current"] is True and view["trial"]["protocol_version"] == 1
    assert [(r["paper_id"], r["decision"]) for r in view["trial"]["rows"]] == [
        ("p-abs", "exclude"),
        ("p-text", "exclude"),
    ]
    assert ProjectStore.open(tmp_path, "demo").read("decisions") == []


def test_a_trial_is_refused_before_a_draft_and_with_no_papers(
    client: TestClient,  # noqa: F811
    tmp_path: Path,
) -> None:
    refused = client.post("/projects/demo/checkpoints/scoping/criteria-trial", json={})
    assert refused.status_code == 422  # the library is empty, checked first
    _draft(tmp_path, papers=())
    assert (
        client.post("/projects/demo/checkpoints/scoping/criteria-trial", json={}).status_code == 422
    )
    ProjectStore.open(tmp_path, "demo").write_paper(PAPERS[0])
    flow = ProjectFlow(ProjectStore.open(tmp_path, "demo"))
    flow.approve("scoping", by="dana")
    late = client.post("/projects/demo/checkpoints/scoping/criteria-trial", json={})
    assert late.status_code == 409 and "awaits review" in late.json()["detail"]
