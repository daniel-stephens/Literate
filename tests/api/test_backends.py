"""The two servers answer alike (H10-4a1): the error shape and codes, the per-project write lock,
and the harness that runs every API test on both (``tests/api/backends.py``)."""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest
from _pytest.outcomes import Skipped

from literate.core.machine import TransitionError
from literate.core.paths import InvalidNameError
from literate.core.store import StoreError
from tests.api.backends import UNPORTED, ApiBackend, ApiClient, route_of, route_table

HOLD_SECONDS = 0.3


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


def test_a_write_is_refused_while_a_run_is_in_progress(backend: ApiBackend) -> None:
    client = backend.client()
    _hold_route(client, [])
    client.context.projects.claim("demo")
    response = client.post("/hold/demo/w")
    assert response.status_code == 409 and "in progress" in response.json()["detail"]
    client.context.projects.release("demo")
    assert client.post("/hold/demo/w").status_code == 200


def test_a_write_to_a_slug_that_cannot_be_a_project_is_a_422(backend: ApiBackend) -> None:
    client = backend.client()
    _hold_route(client, [])
    assert client.post("/hold/Bad.Slug/w").status_code == 422


# ---- the harness ---------------------------------------------------------------------------------


def test_every_route_of_the_table_is_found_with_its_group() -> None:
    for method, path, _function, group, _lock, _stream in route_table():
        concrete = path.replace("{slug}", "demo").replace("{checkpoint}", "filter")
        concrete = concrete.replace("{", "x").replace("}", "")
        found = route_of(method, concrete)
        assert found is not None and found[1] == group, (method, path)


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
    assert {row[3] for row in route_table()} >= UNPORTED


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
