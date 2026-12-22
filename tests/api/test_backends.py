"""The two servers answer alike (H10-4a1): the error shape and codes, the per-project write lock,
and the harness that runs every API test on both (``tests/api/backends.py``)."""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest
from _pytest.outcomes import Skipped
from pydantic import BaseModel, Field

from literate.api.context import InputError
from literate.api.projects import start_job
from literate.core.jobs import JobEnv, job_kind
from literate.core.machine import TransitionError
from literate.core.models import CostRecord
from literate.core.paths import InvalidNameError
from literate.core.store import StoreError
from tests.api.backends import PARTS, UNPORTED, ApiBackend, ApiClient, route_of, route_table

HOLD_SECONDS = 0.3
_GATE = threading.Event()


@job_kind("test.wait")
def _wait_for_the_gate(env: JobEnv, args: dict[str, Any]) -> str:
    assert _GATE.wait(10)
    return "waited"


@job_kind("test.read-note")
def _read_note(env: JobEnv, args: dict[str, Any]) -> str:
    return env.store.read_file("note.txt").decode()


def _probe(client: ApiClient) -> None:
    """``GET /probe/{slug}/{error}``: open the project, then raise the named error."""

    def probe(slug: str, error: str) -> dict[str, Any]:
        if error == "unknown":
            client.context.store(slug)  # ProjectNotFoundError for a project that is not there
        raises = {
            "refused": TransitionError("cannot approve scoping: it is not awaiting review"),
            "invalid": InvalidNameError("invalid slug 'Bad Slug'"),
            "store": StoreError("events.jsonl line 3 is not valid JSON"),
            "bug": RuntimeError("a bug"),
        }
        if error in raises:
            raise raises[error]
        return {"slug": slug}

    client.add_route("GET", "/probe/{slug}/{error}", probe)


@pytest.mark.parametrize(
    ("error", "status", "detail"),
    [
        ("unknown", 404, "no project 'ghost'"),
        ("refused", 409, "cannot approve scoping: it is not awaiting review"),
        ("invalid", 422, "invalid slug 'Bad Slug'"),
        ("store", 500, "events.jsonl line 3 is not valid JSON"),
    ],
)
def test_errors_answer_with_the_same_code_and_detail(
    backend: ApiBackend, error: str, status: int, detail: str
) -> None:
    client = backend.client()
    _probe(client)
    response = client.get(f"/probe/ghost/{error}")
    assert response.status_code == status
    assert list(response.json()) == ["detail"]
    # the folder store names its folder after the slug ("no project 'ghost' under /…")
    assert response.json()["detail"].startswith(detail)


def test_an_unexpected_error_is_a_plain_500(backend: ApiBackend) -> None:
    client = backend.client(raise_server_exceptions=False)
    _probe(client)
    response = client.get("/probe/ghost/bug")
    assert response.status_code == 500 and response.text == "Internal Server Error"


def test_an_unexpected_error_reaches_the_test(backend: ApiBackend) -> None:
    client = backend.client()  # raise_server_exceptions, as for TestClient
    _probe(client)
    with pytest.raises(RuntimeError, match="a bug"):
        client.get("/probe/ghost/bug")


def test_an_existing_project_opens_through_the_context(backend: ApiBackend) -> None:
    backend.create("demo")
    client = backend.client()
    _probe(client)
    assert client.get("/probe/demo/none").json() == {"slug": "demo"}


# ---- the per-project write lock --------------------------------------------------------------


def _hold_route(client: ApiClient, spans: list[tuple[str, float, float]]) -> None:
    """``POST /hold/{slug}/{tag}``: hold the project's write lock for ``HOLD_SECONDS``."""

    def hold(slug: str, tag: str) -> dict[str, str]:
        with client.context.writing(slug):
            start = time.monotonic()
            time.sleep(HOLD_SECONDS)
            spans.append((tag, start, time.monotonic()))
        return {"held": tag}

    client.add_route("POST", "/hold/{slug}/{tag}", hold)


def _two_writes(backend: ApiBackend, slugs: tuple[str, str]) -> list[tuple[str, float, float]]:
    backend.store_type  # noqa: B018  (the database, before the threads use it)
    client = backend.client()
    spans: list[tuple[str, float, float]] = []
    _hold_route(client, spans)
    statuses: list[int] = []
    barrier = threading.Barrier(2, timeout=10)

    def write(slug: str, tag: str) -> None:
        barrier.wait()
        statuses.append(client.post(f"/hold/{slug}/{tag}").status_code)

    threads = [threading.Thread(target=write, args=(slug, f"w{i}")) for i, slug in enumerate(slugs)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert statuses == [200, 200]
    return sorted(spans, key=lambda span: span[1])


def test_two_writes_to_one_project_wait_for_each_other(backend: ApiBackend) -> None:
    (_, _, first_end), (_, second_start, _) = _two_writes(backend, ("demo", "demo"))
    assert second_start >= first_end  # the second began only after the first let go


def test_writes_to_two_projects_do_not_wait(backend: ApiBackend) -> None:
    (_, _, first_end), (_, second_start, _) = _two_writes(backend, ("one", "two"))
    assert second_start < first_end  # they held their locks at the same time


def _start_route(client: ApiClient) -> None:
    """``POST /start/{slug}/{kind}``: start a test job kind under the write lock."""

    def start(slug: str, kind: str) -> dict[str, Any]:
        with client.context.writing(slug):
            return start_job(
                client.context, client.context.store(slug), kind, kind, {}, stage="project"
            )

    client.add_route("POST", "/start/{slug}/{kind}", start)


def _job(client: ApiClient, slug: str, job_id: str) -> dict[str, Any]:
    deadline = time.monotonic() + 10
    while (state := client.get(f"/projects/{slug}/jobs/{job_id}").json())["state"] == "running":
        assert time.monotonic() < deadline, "the job did not finish"
        time.sleep(0.02)
    return dict(state)


def test_a_write_is_refused_while_a_run_is_in_progress(backend: ApiBackend) -> None:
    backend.create("demo")
    client = backend.client()
    _hold_route(client, [])
    _start_route(client)
    _GATE.clear()
    job_id = client.post("/start/demo/test.wait").json()["job_id"]
    response = client.post("/hold/demo/w")
    assert response.status_code == 409 and "in progress" in response.json()["detail"]
    _GATE.set()
    assert _job(client, "demo", job_id)["result"] == "waited"
    assert client.post("/hold/demo/w").status_code == 200


def test_a_write_to_a_slug_that_cannot_be_a_project_is_a_422(backend: ApiBackend) -> None:
    client = backend.client()
    _hold_route(client, [])
    assert client.post("/hold/Bad.Slug/w").status_code == 422


def test_a_job_started_under_the_lock_sees_what_the_request_wrote(backend: ApiBackend) -> None:
    """The lock holds no transaction: the job (a worker thread or, on Django, the Celery worker)
    reads a file the request has just added, while the request still holds the lock (on Django a
    transaction around the work would hide the file and the job's own row)."""
    backend.create("demo")
    client = backend.client()

    def add_and_read(slug: str) -> dict[str, Any]:
        with client.context.writing(slug):
            store = client.context.store(slug)
            store.add_file("note.txt", b"written by the request")
            started = start_job(
                client.context, store, "read", "test.read-note", {}, stage="project"
            )
            job_id = started["job_id"]
            deadline = time.monotonic() + 10
            while (state := client.context.projects.status(slug, job_id))["state"] == "running":
                assert time.monotonic() < deadline, "the job did not finish"
                time.sleep(0.01)
        return {"state": state["state"], "result": state["result"], "error": state["error"]}

    client.add_route("POST", "/add-and-read/{slug}", add_and_read)
    response = client.post("/add-and-read/demo")
    assert response.json() == {"state": "done", "result": "written by the request", "error": None}


def test_a_write_before_an_error_is_kept(backend: ApiBackend) -> None:
    """A paid call's cost recorded under the lock survives an error after it (AGENTS §4)."""
    backend.create("demo")
    client = backend.client()

    def cost_then_fail(slug: str) -> dict[str, str]:
        with client.context.writing(slug):
            cost = CostRecord(
                runtime="fake", model="m", tokens_in=1, tokens_out=1, usd=0.5, prompt_hash="h"
            )
            client.context.store(slug).append("costs", cost)
            raise InputError("the reply could not be stored")

    client.add_route("POST", "/cost-then-fail/{slug}", cost_then_fail)
    response = client.post("/cost-then-fail/demo")
    assert response.status_code == 422
    assert [c.usd for c in backend.open("demo").read("costs")] == [0.5]


def test_the_lock_is_released_when_the_work_under_it_raises(backend: ApiBackend) -> None:
    client = backend.client()
    _hold_route(client, [])

    def fail(slug: str) -> dict[str, str]:
        with client.context.writing(slug):
            raise TransitionError("refused")

    client.add_route("POST", "/fail/{slug}", fail)
    assert client.post("/fail/demo").status_code == 409
    started = time.monotonic()
    assert client.post("/hold/demo/after").status_code == 200  # not left waiting
    assert time.monotonic() - started < HOLD_SECONDS + 5


def test_a_dropped_connection_releases_the_lock(backend: ApiBackend) -> None:
    """On Django the lock belongs to the database session: when the connection goes, so does the
    lock, and the next write to the project is not left waiting."""
    client = backend.client()
    _hold_route(client, [])

    def drop(slug: str) -> dict[str, str]:
        with client.context.writing(slug):
            if backend.is_django:
                from django.db import connection

                connection.close()  # as if the connection had broken under the lock
        return {"dropped": slug}

    client.add_route("POST", "/drop/{slug}", drop)
    assert client.post("/drop/demo").status_code == 200
    started = time.monotonic()
    assert client.post("/hold/demo/after").status_code == 200
    assert time.monotonic() - started < HOLD_SECONDS + 5


# ---- what the framework itself answers -----------------------------------------------------------


class Body(BaseModel):
    by: str
    count: int = Field(ge=1)


def _body_route(client: ApiClient) -> None:
    def echo(body: Body) -> dict[str, Any]:
        return body.model_dump()

    client.add_route("POST", "/echo", echo)


def test_a_body_is_read_and_checked_alike(backend: ApiBackend) -> None:
    client = backend.client()
    _body_route(client)
    assert client.post("/echo", json={"by": "dana", "count": 2}).json() == {
        "by": "dana",
        "count": 2,
    }
    for bad in ({"by": "dana"}, {"by": "dana", "count": 0}, {"count": 2}):
        response = client.post("/echo", json=bad)
        assert response.status_code == 422, bad
        assert list(response.json()) == ["detail"] and response.json()["detail"], bad


def test_a_body_that_is_not_json_is_a_422(backend: ApiBackend) -> None:
    client = backend.client()
    _body_route(client)
    response = client.post(
        "/echo", content=b"{not json", headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 422
    assert list(response.json()) == ["detail"] and response.json()["detail"]


def test_a_wrong_method_and_an_unknown_path_answer_with_a_detail(backend: ApiBackend) -> None:
    client = backend.client()
    _body_route(client)
    wrong = client.get("/echo")
    assert wrong.status_code == 405 and wrong.json() == {"detail": "Method Not Allowed"}
    assert "POST" in wrong.headers["allow"]
    unknown = client.get("/no/such/path")
    assert unknown.status_code == 404 and unknown.json() == {"detail": "Not Found"}


# ---- the harness ---------------------------------------------------------------------------------


def test_every_route_of_the_table_is_found_with_its_group() -> None:
    for method, path, function, group, _lock, _stream in route_table():
        concrete = path.replace("{slug}", "demo").replace("{checkpoint}", "filter")
        concrete = concrete.replace("{", "x").replace("}", "")
        found = route_of(method, concrete)
        part = PARTS.get(group, {}).get(function.split(".")[0], group)
        assert found is not None and found[1] == part, (method, path)


def test_a_literal_segment_wins_over_a_parameter() -> None:
    assert route_of("POST", "/projects/demo/checkpoints/scoping/run") == (
        "/projects/{slug}/checkpoints/scoping/run",
        "H10-4b",
    )
    assert route_of("POST", "/projects/demo/checkpoints/filter/run") == (
        "/projects/{slug}/checkpoints/{checkpoint}/run",
        "H10-4a",
    )
    assert route_of("GET", "/health") is None


def test_unported_groups_are_named_in_the_route_table() -> None:
    named = {row[3] for row in route_table()}
    parts = {part for group in named & set(PARTS) for part in PARTS[group].values()}
    assert named | parts >= UNPORTED


def test_a_group_ported_in_parts_names_the_part_of_each_route() -> None:
    for group, parts in PARTS.items():
        modules = {f.split(".")[0] for _m, _p, f, g, *_ in route_table() if g == group}
        assert modules == set(parts), group  # every route of the group is in a part
    assert route_of("POST", "/projects/demo/decisions") == ("/projects/{slug}/decisions", "H10-4d1")
    assert route_of("GET", "/projects/demo/fulltext") == ("/projects/{slug}/fulltext", "H10-4d2")


def test_a_request_to_an_unported_route_skips_on_django_only(backend: ApiBackend) -> None:
    unported = sorted(UNPORTED)
    if not unported:
        pytest.skip("every group is ported")
    method, path = next((m, p) for m, p, _f, g, *_ in route_table() if g == unported[0])
    client = backend.client()
    concrete = path.replace("{slug}", "demo").replace("{checkpoint}", "filter")
    if backend.is_django:
        with pytest.raises(Skipped, match=f"route group {unported[0]} not ported yet"):
            client.request(method, concrete)
    else:
        client.request(method, concrete)  # served (whatever it answers)


@pytest.mark.folder_only("checks the marker itself")
def test_a_folder_only_test_runs_on_fastapi_only(backend: ApiBackend) -> None:
    assert backend.name == "fastapi"
