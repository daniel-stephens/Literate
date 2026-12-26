"""Full-text screening over the API (issue #383, H8-3a)."""

from __future__ import annotations

from pathlib import Path

from starlette.testclient import TestClient

from literate.runtime.fake import FakeTurn
from tests.api.test_run import Factory, client, factory  # noqa: F401  (fixtures)
from tests.stages.test_filter import HUMAN
from tests.stages.test_fulltext import out, to_fulltext


def _poll(api: TestClient, job_id: str) -> dict:  # type: ignore[type-arg]
    import time

    for _ in range(500):
        state = api.get(f"/projects/sys/jobs/{job_id}").json()
        if state["state"] != "running":
            return dict(state)
        time.sleep(0.01)
    raise AssertionError("the job did not finish")


def test_run_decide_retrieve_link_and_read_the_counts(
    client: TestClient,  # noqa: F811
    factory: Factory,  # noqa: F811
    tmp_path: Path,
) -> None:
    to_fulltext(tmp_path)
    factory.scripts.append([FakeTurn.final(out(e2="met"))])
    started = client.post("/projects/sys/fulltext/run", json={})
    assert started.status_code == 202, started.text
    done = _poll(client, started.json()["job_id"])
    assert done["state"] == "done" and done["result"]["stop_reason"] == "waiting", done
    gone = client.post(
        "/projects/sys/fulltext/retrievals",
        json={"by": HUMAN, "paper": "nopdf", "reason": "no copy anywhere"},
    )
    assert gone.status_code == 200 and gone.json()["retrieval"]["status"] == "not_retrieved"
    confirmed = client.post(
        "/projects/sys/fulltext/confirmations", json={"by": HUMAN, "papers": ["uns"]}
    )
    assert confirmed.status_code == 422 and "screens blind" in confirmed.json()["detail"]
    blind = client.post(  # a systematic review decides blind, never by confirming (H8-4)
        "/projects/sys/fulltext/decisions",
        json={"by": HUMAN, "paper": "uns", "decision": "exclude", "criterion": "E2", "reason": "x"},
    )
    assert blind.json()["recorded"]["blind"] is True
    decided = client.post(
        "/projects/sys/fulltext/decisions",
        json={"by": HUMAN, "paper": "inc", "decision": "include", "reason": "fits"},
    )
    assert decided.status_code == 200, decided.text
    linked = client.post(
        "/projects/sys/fulltext/studies",
        json={"by": HUMAN, "reports": ["inc", "uns"], "primary": "inc"},
    )
    assert linked.json()["study"]["study_id"] == "inc"
    state = client.get("/projects/sys/fulltext").json()
    assert [(r["paper"], r["retrieval"], r["study"]) for r in state["reports"]] == [
        ("inc", "retrieved", "inc"),
        ("nopdf", "not_retrieved", "nopdf"),
        ("uns", "retrieved", "inc"),
    ]
    counts = state["counts"]
    assert counts["sought"] == 3 and counts["not_retrieved"] == 1
    assert counts["excluded"] == {"E2": 1}  # the person's exclusion of a linked report (H8-11)
    assert counts["included_reports"] == 1 and counts["included_studies"] == 1
    assert counts["undecided"] == 0 and "waiting" not in counts


def test_a_studys_primary_report_is_given_after_it_moves(
    client: TestClient,  # noqa: F811
    tmp_path: Path,
) -> None:
    """#414: a study keeps its id when its primary report is relinked to another study, so each
    report also says which report is the study's primary one now."""
    to_fulltext(tmp_path)

    def link(reports: list[str], primary: str) -> None:
        body = {"by": HUMAN, "reports": reports, "primary": primary}
        assert client.post("/projects/sys/fulltext/studies", json=body).status_code == 200

    def rows() -> dict[str, tuple[str, str]]:
        reports = client.get("/projects/sys/fulltext").json()["reports"]
        return {r["paper"]: (r["study"], r["primary_report"]) for r in reports}

    assert rows() == {"inc": ("inc", "inc"), "nopdf": ("nopdf", "nopdf"), "uns": ("uns", "uns")}
    link(["inc", "uns", "nopdf"], "inc")
    assert rows() == {"inc": ("inc", "inc"), "nopdf": ("inc", "inc"), "uns": ("inc", "inc")}
    # the primary report leaves for another study: study "inc" keeps its id and the other two
    link(["inc", "exc"], "exc")
    after = rows()
    assert after["inc"] == ("exc", "exc")
    # the id stays, and the first remaining report in link order is the primary one now
    assert after["uns"] == after["nopdf"] == ("inc", "uns")


def test_a_separating_link_is_refused_and_reports_can_be_unlinked(
    client: TestClient,  # noqa: F811
    tmp_path: Path,
) -> None:
    """#772: a link that would leave out reports of its primary report's study is a 422 naming
    them; ``…/studies/unlink`` takes reports out, and the others stay linked."""
    to_fulltext(tmp_path)
    url = "/projects/sys/fulltext/studies"

    def studies_now() -> dict[str, str]:
        reports = client.get("/projects/sys/fulltext").json()["reports"]
        return {r["paper"]: r["study"] for r in reports}

    made = client.post(
        url, json={"by": HUMAN, "reports": ["inc", "uns", "nopdf"], "primary": "inc"}
    )
    assert made.status_code == 200
    refused = client.post(url, json={"by": HUMAN, "reports": ["inc", "exc"], "primary": "inc"})
    assert refused.status_code == 422, refused.text
    assert (
        "(uns)" in refused.text
        and "(nopdf)" in refused.text
        and "unlink them first" in refused.text
    )
    assert studies_now() == {"inc": "inc", "nopdf": "inc", "uns": "inc"}
    out = client.post(f"{url}/unlink", json={"by": HUMAN, "reports": ["nopdf"]})
    assert out.status_code == 200 and [s["study_id"] for s in out.json()["studies"]] == ["nopdf"]
    assert studies_now() == {"inc": "inc", "nopdf": "nopdf", "uns": "inc"}
    again = client.post(f"{url}/unlink", json={"by": HUMAN, "reports": ["nopdf"]})
    assert again.status_code == 422 and "not linked to another report" in again.text
    assert client.post(f"{url}/unlink", json={"by": HUMAN, "reports": []}).status_code == 422


def test_a_hidden_title_and_abstract_verdict_is_in_no_count(
    client: TestClient,  # noqa: F811
    tmp_path: Path,
) -> None:
    """#447: a paper the agent alone screened in at title/abstract is not listed (its verdict is
    hidden in a two-reviewer review), so it is not in ``sought`` or ``undecided`` either."""
    from literate.core.models import Decision, PaperRecord

    flow = to_fulltext(tmp_path)
    flow.store.write_paper(PaperRecord(id="late", title="Paper late", year=2024))
    flow.store.append(
        "decisions",
        Decision(
            paper_id="late",
            stage="filter",
            decision="include",
            criterion="I1",
            reason="Fits.",
            confidence=0.9,
            by="filter-agent",
            protocol_version=1,
        ),
    )
    state = client.get("/projects/sys/fulltext").json()
    listed = [r["paper"] for r in state["reports"]]
    assert listed == ["inc", "nopdf", "uns"]
    assert state["counts"]["sought"] == len(listed) == 3
    assert state["counts"]["undecided"] == 3 and state["counts"]["assessed"] == 0


def test_refusals_write_nothing(client: TestClient, tmp_path: Path) -> None:  # noqa: F811
    to_fulltext(tmp_path)
    two = client.post(
        "/projects/sys/fulltext/decisions",
        json={
            "by": HUMAN,
            "paper": "inc",
            "decision": "exclude",
            "criterion": "I1,E1",
            "reason": "two reasons",
        },
    )
    assert two.status_code == 422 and "exactly one reason" in two.json()["detail"]
    off = client.post(
        "/projects/demo/fulltext/retrievals",
        json={"by": HUMAN, "paper": "x", "reason": "gone"},
    )
    assert off.status_code == 409
    run_off = client.post("/projects/demo/fulltext/run", json={})
    assert run_off.status_code == 409
    waiting = client.post(  # no text and not marked not retrieved (H8-11)
        "/projects/sys/fulltext/decisions",
        json={"by": HUMAN, "paper": "nopdf", "decision": "include", "reason": "fits"},
    )
    assert waiting.status_code == 409
    assert "nopdf is waiting for its full text" in waiting.json()["detail"]
    assert client.get("/projects/sys/fulltext").json()["counts"]["assessed"] == 0


def test_each_report_lists_every_report_of_its_study(
    client: TestClient,  # noqa: F811
    tmp_path: Path,
) -> None:
    """#853: "exc" was excluded at title and abstract, so it is not listed at full text, but a
    report linked with it still names it, as a link that left it out would be refused."""
    to_fulltext(tmp_path)

    def members() -> dict[str, list[str]]:
        reports = client.get("/projects/sys/fulltext").json()["reports"]
        return {r["paper"]: r["study_reports"] for r in reports}

    assert members() == {"inc": ["inc"], "nopdf": ["nopdf"], "uns": ["uns"]}  # each on its own
    body = {"by": HUMAN, "reports": ["inc", "exc"], "primary": "exc"}
    assert client.post("/projects/sys/fulltext/studies", json=body).status_code == 200
    listed = members()
    assert "exc" not in listed and listed["inc"] == ["inc", "exc"]
    # so the page can keep "exc" in a new link, which is accepted
    again = {"by": HUMAN, "reports": ["exc", "inc", "uns"], "primary": "exc"}
    assert client.post("/projects/sys/fulltext/studies", json=again).status_code == 200
    assert members()["uns"] == ["exc", "inc", "uns"]
