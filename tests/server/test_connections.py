"""A person's own model connections (H13-6a): keys encrypted at rest and never answered, logged or
recorded; each person's own; a review that names one runs on it and is estimated with its prices;
the "Where your papers go" page names its host; and the addresses it may send to."""

from __future__ import annotations

import logging
from typing import Any

import httpx2
import pytest
from cryptography.fernet import Fernet
from django.db import connection

from literate.api.context import InputError
from literate.core.jobs import JobEnv
from literate.core.review_config import load_config
from literate_server.activity.models import Activity
from literate_server.connections import address, secret
from literate_server.connections.models import ModelConnection
from literate_server.routes import connections as connection_routes
from literate_server.routes.config import NOT_YOURS
from tests.api.backends import TEST_USER, ApiBackend, ApiClient

pytestmark = pytest.mark.postgres

KEY = "sk-own-key-not-real-7f3a9c2e1b"
ADDRESSES = {
    "api.lab.example.org": ["93.184.216.34"],
    "localhost": ["127.0.0.1", "::1"],
    "gpu.internal": ["10.1.2.3"],
    "sneaky.example.org": ["169.254.169.254"],
    "mapped.example.org": ["::ffff:169.254.169.254"],
    "nat64.example.org": ["64:ff9b::a9fe:a9fe"],  # 169.254.169.254 through NAT64
    "sixtofour.example.org": ["2002:a9fe:a9fe::1"],  # 169.254.169.254 through 6to4
}
OPENAI = {"name": "Lab OpenAI", "kind": "openai", "model": "gpt-4.1", "api_key": KEY}
OLLAMA = {
    "name": "Ollama",
    "kind": "openai-compatible",
    "model": "llama3.1",
    "base_url": "http://localhost:11434/v1",
}


def _resolve(host: str, port: int) -> list[str]:
    if host not in ADDRESSES:
        raise OSError("no such host")
    return ADDRESSES[host]


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    """A key secret, ``localhost`` allowed as a model server, and no DNS."""
    monkeypatch.setenv(secret.SECRET_ENV, Fernet.generate_key().decode())
    monkeypatch.setenv(address.HOSTS_ENV, "localhost")
    monkeypatch.setattr(address, "resolve", _resolve)
    monkeypatch.delenv("LITERATE_BUDGET_USD", raising=False)


@pytest.fixture
def client(backend: ApiBackend) -> ApiClient:
    """A client of ``dana``, who owns the project ``demo``."""
    backend.create("demo")
    return backend.client()


def _create(client: ApiClient, body: dict[str, Any]) -> dict[str, Any]:
    answer = client.post("connections", json=body)
    assert answer.status_code == 201, answer.text
    return dict(answer.json())


def _name_in_config(client: ApiClient, connection_id: int | None) -> Any:
    return client.put("projects/demo/config", json={"by": TEST_USER, "connection": connection_id})


def test_the_key_is_encrypted_at_rest_and_never_answered_logged_or_recorded(
    client: ApiClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    made = _create(client, OPENAI)
    assert made["has_key"] is True and made["key_last4"] == KEY[-4:] and made["host"]
    with connection.cursor() as cursor:
        cursor.execute("SELECT * FROM model_connections")
        rows = cursor.fetchall()
    assert len(rows) == 1 and KEY not in repr(rows)  # the column never holds the plain key
    row = ModelConnection.objects.get()
    assert secret.decrypt(row.key_token, row.name) == KEY

    renamed = client.put(f"connections/{made['id']}", json={**OPENAI, "api_key": None, "name": "B"})
    assert renamed.status_code == 200 and renamed.json()["has_key"] is True  # the key is kept
    assert ModelConnection.objects.get().key_token == row.key_token
    answers = [
        client.get("connections").text,
        renamed.text,
        client.post("connections", json={**OPENAI, "price_in": 1}).text,  # a refusal
        client.post("connections", json={**OPENAI, "kind": "gemini"}).text,  # ninja's would echo
    ]
    assert all(KEY not in text for text in answers)
    assert "price_in" in answers[2] or "both prices" in answers[2]
    assert KEY not in caplog.text
    assert KEY not in repr(list(Activity.objects.values()))
    assert Activity.objects.filter(route="/connections").exists()


def test_a_key_without_the_servers_secret_is_refused_but_a_keyless_local_one_is_saved(
    client: ApiClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(secret.SECRET_ENV)
    refused = client.post("connections", json=OPENAI)
    assert refused.status_code == 422 and refused.json()["detail"] == secret.NO_SECRET
    assert not ModelConnection.objects.exists()
    local = _create(client, OLLAMA)
    assert local["has_key"] is False and local["free"] is True and local["host"] == "localhost"


def test_a_persons_connections_are_their_own(backend: ApiBackend, client: ApiClient) -> None:
    made = _create(client, OPENAI)
    ben = client.as_user("ben")
    assert ben.get("connections").json() == []
    assert ben.put(f"connections/{made['id']}", json=OPENAI).status_code == 404
    assert ben.delete(f"connections/{made['id']}").status_code == 404
    assert client.get("connections").json() == [made]
    assert client.delete(f"connections/{made['id']}").status_code == 204
    assert not ModelConnection.objects.exists()


def test_only_an_owner_names_a_connection_and_only_their_own(client: ApiClient) -> None:
    mine = _create(client, OPENAI)
    ben = client.as_user("ben", "demo")  # a reviewer of demo
    bens = _create(ben, {**OPENAI, "name": "Ben's"})
    assert _name_in_config(ben, bens["id"]).status_code == 403
    taken = _name_in_config(client, bens["id"])
    assert taken.status_code == 422 and taken.json()["detail"] == NOT_YOURS.format(id=bens["id"])
    assert _name_in_config(client, mine["id"]).json()["connection"] == mine["id"]
    assert _name_in_config(ben, mine["id"]).status_code == 200  # keeping it is a reviewer's right


def test_a_review_runs_on_its_connection_with_its_key_and_prices(
    backend: ApiBackend, client: ApiClient
) -> None:
    priced = _create(client, {**OPENAI, "price_in": 7.0, "price_out": 21.0})
    assert _name_in_config(client, priced["id"]).status_code == 200
    store = backend.open("demo")
    tracker, runtime, model = client.context.runtime_for(store, None, None)
    assert runtime.name == "openai" and model == "gpt-4.1"
    assert runtime._client.api_key == KEY  # type: ignore[attr-defined]
    assert tracker.price_of("gpt-4.1") == (7.0, 21.0)
    estimate = client.get("projects/demo/cost-estimate", params={"run": "scoping"}).json()
    mine = estimate["estimates"][0]
    assert (mine["model"], mine["price_source"], mine["configured"]) == (
        "gpt-4.1",
        "connection",
        True,
    )
    assert mine["high_usd"] == pytest.approx((12_000 * 7 + 3_000 * 21) / 1e6 * 1.5)

    local = _create(client, {**OLLAMA, "api_key": "ollama-key"})
    _name_in_config(client, local["id"])
    _, runtime, model = client.context.runtime_for(store, None, None)
    assert runtime.name == "local" and model == "llama3.1"
    assert runtime.base_url == "http://localhost:11434/v1"  # type: ignore[attr-defined]
    assert runtime._client.api_key == "ollama-key" and runtime.free  # type: ignore[attr-defined]
    free = client.get("projects/demo/cost-estimate", params={"run": "scoping"}).json()
    assert free["estimates"][0]["price_source"] == "free" and free["fits"] == "yes"


def test_an_unpriced_connection_only_maybe_fits_and_a_gone_one_is_refused(
    backend: ApiBackend, client: ApiClient
) -> None:
    unpriced = _create(client, {**OPENAI, "model": "house-model"})
    _name_in_config(client, unpriced["id"])
    estimate = client.get("projects/demo/cost-estimate", params={"run": "scoping"}).json()
    assert estimate["estimates"][0]["price_source"] == "unpriced" and estimate["fits"] == "maybe"
    client.delete(f"connections/{unpriced['id']}")
    with pytest.raises(InputError, match="no longer exists"):
        client.context.runtime_for(backend.open("demo"), None, None)


def test_a_connection_whose_owner_no_longer_owns_the_project_is_refused(
    backend: ApiBackend, client: ApiClient
) -> None:
    """Made a reviewer (another person owns it now), the connection's owner no longer pays."""
    made = _create(client, OPENAI)
    _name_in_config(client, made["id"])
    client.context.runtime_for(backend.open("demo"), None, None)  # runs while dana owns it
    backend.own("demo", "lee")  # a second owner, so dana is not the last one
    backend.own("demo", TEST_USER, "reviewer")
    with pytest.raises(InputError, match="no longer owns the project"):
        client.context.runtime_for(backend.open("demo"), None, None)
    estimate = client.get("projects/demo/cost-estimate", params={"run": "scoping"})
    assert estimate.status_code == 422 and "no longer owns" in estimate.json()["detail"]


def test_the_data_use_page_names_a_connections_host(client: ApiClient) -> None:
    _create(client, {**OLLAMA, "name": "GPU", "base_url": "https://api.lab.example.org/v1"})
    providers = client.get("data-use").json()["providers"]
    mine = [p for p in providers if p["connection"] == "GPU"]
    assert mine == [
        {
            "runtime": "local",
            "host": "api.lab.example.org",
            "on_this_server": False,
            "default": False,
            "models": ["llama3.1"],
            "note": None,
            "connection": "GPU",
        }
    ]
    ben = client.as_user("ben", "demo")
    assert not [p for p in ben.get("data-use").json()["providers"] if p["connection"]]
    _name_in_config(client, client.get("connections").json()[0]["id"])
    seen = ben.get("data-use", params={"project": "demo"}).json()["providers"]
    assert [p["host"] for p in seen if p["connection"]] == ["api.lab.example.org"]


def test_data_use_drops_a_named_connection_whose_owner_left(
    backend: ApiBackend, client: ApiClient
) -> None:
    """Runs on it are refused once its owner is no longer an owner, so it is not listed (#615
    R1-3); the owner still sees it among their own."""
    _name_in_config(client, _create(client, OPENAI)["id"])
    ben = client.as_user("ben", "demo")

    def hosts(who: ApiClient) -> list[str]:
        found = who.get("data-use", params={"project": "demo"}).json()["providers"]
        return [p["host"] for p in found if p["connection"]]

    assert hosts(ben) == ["api.openai.com"]
    backend.own("demo", "lee")
    backend.own("demo", TEST_USER, "reviewer")
    assert hosts(ben) == []
    assert hosts(client) == ["api.openai.com"]


@pytest.mark.parametrize(
    ("url", "words"),
    [
        ("http://sneaky.example.org/v1", "link-local"),
        ("http://mapped.example.org/v1", "link-local"),
        ("http://nat64.example.org/v1", "link-local"),
        ("http://sixtofour.example.org/v1", "link-local"),
        ("http://169.254.169.254/latest", "link-local"),
        ("http://metadata.google.internal/v1", "metadata"),
        ("http://gpu.internal:8000/v1", address.HOSTS_ENV),
        ("http://nowhere.example.org/v1", "cannot be found"),
        ("file:///etc/passwd", "not an http(s) URL"),
        ("ftp://user:token@host/v1", "not an http(s) URL"),
    ],
)
def test_a_connection_may_not_point_inside_the_servers_network(
    client: ApiClient, url: str, words: str
) -> None:
    refused = client.post("connections", json={**OLLAMA, "base_url": url})
    assert refused.status_code == 422 and words in refused.json()["detail"]
    assert "token" not in refused.text  # an address is never echoed back


def test_a_key_is_replaced_only_when_sent_and_never_removed_from_an_openai_one(
    client: ApiClient,
) -> None:
    made = _create(client, OPENAI)
    assert made["key_last4"] == KEY[-4:]
    kept = client.put(
        f"connections/{made['id']}", json={k: v for k, v in OPENAI.items() if k != "api_key"}
    )
    assert kept.status_code == 200 and kept.json()["key_last4"] == KEY[-4:]
    new = "sk-another-key-not-real-0000aa11"
    replaced = client.put(f"connections/{made['id']}", json={**OPENAI, "api_key": new})
    assert replaced.json()["key_last4"] == new[-4:]
    removed = client.put(f"connections/{made['id']}", json={**OPENAI, "api_key": ""})
    assert removed.status_code == 422 and "needs an API key" in removed.json()["detail"]
    assert client.get("connections").json()[0]["key_last4"] == new[-4:]  # left untouched
    short = _create(client, {**OLLAMA, "name": "Gateway", "api_key": "abcd"})
    assert short["has_key"] and short["key_last4"] is None  # a short token is never shown


def test_an_allowed_address_that_moves_is_refused_when_the_run_starts(
    backend: ApiBackend, client: ApiClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = _create(client, {**OLLAMA, "base_url": "https://api.lab.example.org/v1"})
    _name_in_config(client, made["id"])
    monkeypatch.setitem(ADDRESSES, "api.lab.example.org", ["169.254.169.254"])
    with pytest.raises(InputError, match="link-local"):
        client.context.runtime_for(backend.open("demo"), None, None)


def test_the_secret_rotates_and_a_lost_one_asks_for_the_key_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old = Fernet.generate_key().decode()
    monkeypatch.setenv(secret.SECRET_ENV, old)
    token = secret.encrypt(KEY)
    new = Fernet.generate_key().decode()
    monkeypatch.setenv(secret.SECRET_ENV, f"{new}, {old}")
    assert secret.decrypt(token, "Lab") == KEY and secret.decrypt(secret.encrypt("x"), "y") == "x"
    monkeypatch.setenv(secret.SECRET_ENV, new)
    with pytest.raises(secret.KeySecretError, match="enter the key again") as lost:
        secret.decrypt(token, "Lab")
    assert KEY not in str(lost.value) and new not in str(lost.value)
    monkeypatch.setenv(secret.SECRET_ENV, "not-a-fernet-key")
    with pytest.raises(secret.KeySecretError, match="not a valid Fernet key"):
        secret.encrypt(KEY)


def _provider(seen: list[httpx2.Request], status: int = 200) -> httpx2.MockTransport:
    """A provider that lists two models and records what it was asked."""

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        if request.url.path.endswith("/api/show"):
            return httpx2.Response(200, json={"capabilities": ["completion", "tools"]})
        return httpx2.Response(status, json={"data": [{"id": "gpt-4.1"}, {"id": "llama3.1"}]})

    return httpx2.MockTransport(handle)


def test_the_owner_checks_a_connection_with_its_own_key_and_never_sees_it(
    client: ApiClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[httpx2.Request] = []
    monkeypatch.setattr(connection_routes, "CHECK_TRANSPORT", _provider(seen))
    made = _create(client, OPENAI)
    answer = client.post(f"connections/{made['id']}/check")
    assert answer.status_code == 200, answer.text
    result = answer.json()
    assert result["active"] is True and result["model"] == "gpt-4.1" and result["model_listed"]
    assert KEY not in answer.text
    assert str(seen[0].url) == "https://api.openai.com/v1/models"
    assert seen[0].headers["Authorization"] == f"Bearer {KEY}"  # its own key, no server key


def test_a_connection_check_says_why_it_failed(
    client: ApiClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[httpx2.Request] = []
    monkeypatch.setattr(connection_routes, "CHECK_TRANSPORT", _provider(seen, status=401))
    made = _create(client, OPENAI)
    result = client.post(f"connections/{made['id']}/check").json()
    assert result["active"] is False and "refused the key" in result["reason"]


def test_a_local_connection_check_asks_its_address_and_whether_it_calls_tools(
    client: ApiClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[httpx2.Request] = []
    monkeypatch.setattr(connection_routes, "CHECK_TRANSPORT", _provider(seen))
    made = _create(client, OLLAMA)
    result = client.post(f"connections/{made['id']}/check").json()
    assert result["active"] and result["model_listed"] and result["tools"] is True
    assert str(seen[0].url) == "http://localhost:11434/v1/models"
    assert "Authorization" not in seen[0].headers  # no key saved, none sent


def test_only_the_owner_checks_a_connection_and_a_moved_address_is_refused(
    client: ApiClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[httpx2.Request] = []
    monkeypatch.setattr(connection_routes, "CHECK_TRANSPORT", _provider(seen))
    made = _create(client, {**OLLAMA, "base_url": "https://api.lab.example.org/v1"})
    assert client.as_user("ben").post(f"connections/{made['id']}/check").status_code == 404
    monkeypatch.setitem(ADDRESSES, "api.lab.example.org", ["169.254.169.254"])
    refused = client.post(f"connections/{made['id']}/check")
    assert refused.status_code == 422 and "link-local" in refused.json()["detail"]
    assert seen == []  # the provider was never called


def test_an_anthropic_connection_is_checked_with_its_own_key_in_its_header(
    client: ApiClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1044 R1-2: Anthropic takes the key as ``x-api-key`` at its own URL, a page of 1,000."""
    seen: list[httpx2.Request] = []
    monkeypatch.setattr(connection_routes, "CHECK_TRANSPORT", _provider(seen))
    claude = {"name": "Lab Claude", "kind": "anthropic", "model": "gpt-4.1", "api_key": KEY}
    made = _create(client, claude)
    answer = client.post(f"connections/{made['id']}/check")
    assert answer.json()["active"] and answer.json()["model_listed"]
    assert KEY not in answer.text
    assert str(seen[0].url) == "https://api.anthropic.com/v1/models?limit=1000"
    assert seen[0].headers["x-api-key"] == KEY and "Authorization" not in seen[0].headers


def test_a_long_model_list_still_finds_the_model(
    client: ApiClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1044 R1-1: a gateway listing 500 models, the chosen one sorted last."""

    def handle(request: httpx2.Request) -> httpx2.Response:
        ids = [f"vendor/model-{n:03d}" for n in range(499)] + ["zz/llama3.1"]
        return httpx2.Response(200, json={"data": [{"id": i} for i in ids]})

    monkeypatch.setattr(connection_routes, "CHECK_TRANSPORT", httpx2.MockTransport(handle))
    made = _create(
        client, {**OLLAMA, "base_url": "https://api.lab.example.org/v1", "model": "zz/llama3.1"}
    )
    result = client.post(f"connections/{made['id']}/check").json()
    assert result["model_listed"] is True and len(result["models"]) == 200


def test_a_key_that_cannot_be_sent_is_said_not_a_server_error(
    client: ApiClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1044 R1-3: a key pasted with a curly quote cannot go in a header."""
    seen: list[httpx2.Request] = []
    monkeypatch.setattr(connection_routes, "CHECK_TRANSPORT", _provider(seen))
    made = _create(client, {**OPENAI, "api_key": "sk-pasted\u2019-from-a-document-1234"})
    answer = client.post(f"connections/{made['id']}/check")
    assert answer.status_code == 200
    assert "cannot be sent" in answer.json()["reason"] and not answer.json()["active"]


# ---- each task on its own connection, else the review's (#1057) ----


def _two(client: ApiClient) -> tuple[int, int]:
    """The review's connection (gpt-4.1 at $7/$21) and a cheap one for screening ($1/$2)."""
    review = _create(client, {**OPENAI, "price_in": 7.0, "price_out": 21.0})
    cheap = {**OPENAI, "name": "Cheap", "model": "gpt-4.1-mini", "price_in": 1.0, "price_out": 2.0}
    screening = _create(client, cheap)
    body = {"by": TEST_USER, "connection": review["id"], "tasks": {"screening": screening["id"]}}
    saved = client.put("projects/demo/config", json=body)
    assert saved.status_code == 200, saved.text
    assert saved.json()["tasks"] == {"screening": screening["id"]}
    return review["id"], screening["id"]


def test_a_task_runs_on_its_own_connection_and_the_rest_on_the_reviews(
    backend: ApiBackend, client: ApiClient
) -> None:
    _two(client)
    store = backend.open("demo")
    runtime_for = client.context.runtime_for
    assert runtime_for(store, None, None, task="screening")[2] == "gpt-4.1-mini"
    assert runtime_for(store, None, None, task="synthesis")[2] == "gpt-4.1"
    assert runtime_for(store, None, None)[2] == "gpt-4.1"
    tracker = runtime_for(store, None, None, task="screening")[0]
    assert tracker.price_of("gpt-4.1-mini") == (1.0, 2.0)
    # a job's kind (and a checkpoint run's checkpoint) names its task
    env = JobEnv(store=store, runtime_for=runtime_for)
    screening = JobEnv(store=store, runtime_for=runtime_for, kind="checkpoint.run")
    assert screening.runtime({"checkpoint": "filter"})[2] == "gpt-4.1-mini"
    assert screening.runtime({"checkpoint": "review"})[2] == "gpt-4.1"
    assert JobEnv(store=store, runtime_for=runtime_for, kind="screening.round").runtime({})[2] == (
        "gpt-4.1-mini"
    )
    assert env.runtime({})[2] == "gpt-4.1"  # no kind: the review's


def test_a_runs_estimate_prices_its_tasks_connection(client: ApiClient) -> None:
    _two(client)

    def first(run: str) -> dict[str, object]:
        answer = client.get("projects/demo/cost-estimate", params={"run": run}).json()
        return dict(answer["estimates"][0])

    screening, scoping = first("filter"), first("scoping")
    assert (screening["model"], screening["price_source"]) == ("gpt-4.1-mini", "connection")
    assert (scoping["model"], scoping["price_source"]) == ("gpt-4.1", "connection")
    assert screening["high_usd"] < scoping["high_usd"]  # $1/$2 against $7/$21 (R1-6)


def test_a_config_saved_without_tasks_keeps_them_and_an_empty_map_clears_them(
    client: ApiClient,
) -> None:
    review, screening = _two(client)
    kept = client.put("projects/demo/config", json={"by": TEST_USER, "connection": review})
    assert kept.json()["tasks"] == {"screening": screening}
    cleared = client.put(
        "projects/demo/config", json={"by": TEST_USER, "connection": review, "tasks": {}}
    )
    assert cleared.json()["tasks"] == {}
    unknown = client.put(
        "projects/demo/config", json={"by": TEST_USER, "tasks": {"writing": screening}}
    )
    assert unknown.status_code == 422


def test_only_an_owner_names_a_tasks_connection_and_only_their_own(
    backend: ApiBackend, client: ApiClient
) -> None:
    mine = _create(client, OPENAI)
    ben = client.as_user("ben", "demo")
    bens = _create(ben, {**OPENAI, "name": "Ben's"})
    body = {"by": "ben", "tasks": {"chat": bens["id"]}}
    assert ben.put("projects/demo/config", json=body).status_code == 403
    taken = client.put(
        "projects/demo/config", json={"by": TEST_USER, "tasks": {"chat": bens["id"]}}
    )
    assert taken.status_code == 422 and taken.json()["detail"] == NOT_YOURS.format(id=bens["id"])
    named = client.put(
        "projects/demo/config", json={"by": TEST_USER, "tasks": {"chat": mine["id"]}}
    )
    assert named.status_code == 200
    # keeping the one already named is open to anyone who may change the config
    kept = ben.put("projects/demo/config", json={"by": "ben", "tasks": {"chat": mine["id"]}})
    assert kept.status_code == 200, kept.text
    assert load_config(backend.open("demo")).tasks == {"chat": mine["id"]}


def test_a_deleted_tasks_connection_refuses_that_tasks_runs(
    backend: ApiBackend, client: ApiClient
) -> None:
    _, screening = _two(client)
    client.delete(f"connections/{screening}")
    with pytest.raises(InputError, match="no longer exists"):
        client.context.runtime_for(backend.open("demo"), None, None, task="screening")
    client.context.runtime_for(backend.open("demo"), None, None, task="synthesis")  # still runs


def test_a_named_connection_is_not_moved_to_another_slot_by_someone_else(
    backend: ApiBackend, client: ApiClient
) -> None:
    """#1059 R1-2: an owner's synthesis connection is not the reviewer's or another owner's to
    put on screening or on the whole review."""
    costly = _create(client, {**OPENAI, "name": "Costly"})
    body = {"by": TEST_USER, "tasks": {"synthesis": costly["id"]}}
    assert client.put("projects/demo/config", json=body).status_code == 200
    ben = client.as_user("ben", "demo")
    moved = {"by": "ben", "tasks": {"synthesis": costly["id"], "screening": costly["id"]}}
    assert ben.put("projects/demo/config", json=moved).status_code == 403
    whole = {"by": "ben", "connection": costly["id"], "tasks": {"synthesis": costly["id"]}}
    assert ben.put("projects/demo/config", json=whole).status_code == 403
    lee = client.as_user("lee", "demo", role="owner")
    taken = lee.put("projects/demo/config", json={**moved, "by": "lee"})
    assert taken.status_code == 422 and taken.json()["detail"] == NOT_YOURS.format(id=costly["id"])
    assert load_config(backend.open("demo")).tasks == {"synthesis": costly["id"]}


def test_a_broken_config_is_replaced_by_a_save_without_tasks(
    backend: ApiBackend, client: ApiClient
) -> None:
    """#1059 R1-4: the web sends no tasks; an unreadable config.yaml is still replaced."""
    backend.open("demo").write_config_text("tasks: [\n")
    saved = client.put("projects/demo/config", json={"by": TEST_USER, "model": "gpt-4.1"})
    assert saved.status_code == 200, saved.text
    assert saved.json()["tasks"] == {}


def test_data_use_names_the_host_of_each_tasks_connection(client: ApiClient) -> None:
    """#1059 R1-3: a reviewer sees where screening's papers go too."""
    gpu = {**OLLAMA, "name": "GPU", "base_url": "https://api.lab.example.org/v1"}
    made = _create(client, gpu)
    body = {"by": TEST_USER, "tasks": {"screening": made["id"]}}
    assert client.put("projects/demo/config", json=body).status_code == 200
    ben = client.as_user("ben", "demo")
    seen = ben.get("data-use", params={"project": "demo"}).json()["providers"]
    assert "api.lab.example.org" in [p["host"] for p in seen if p["connection"]]


def _catalogue(seen: list[httpx2.Request], status: int = 200) -> httpx2.MockTransport:
    """An OpenAI-like provider listing chat models and some that cannot chat."""
    ids = ["gpt-4.1", "gpt-4.1-mini", "text-embedding-3-small", "tts-1", "whisper-1", "dall-e-3"]
    ids += ["omni-moderation-latest", "gpt-4o-realtime-preview", "gpt-4o-transcribe"]

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(status, json={"data": [{"id": i} for i in ids]})

    return httpx2.MockTransport(handle)


def test_a_typed_key_lists_the_models_it_can_chat_with_and_is_never_answered(
    client: ApiClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1054: OpenAI's list without embeddings, speech, images or moderation; nothing saved."""
    seen: list[httpx2.Request] = []
    monkeypatch.setattr(connection_routes, "CHECK_TRANSPORT", _catalogue(seen))
    answer = client.post("connections/models", json={"kind": "openai", "api_key": KEY})
    assert answer.status_code == 200, answer.text
    assert answer.json() == {"active": True, "reason": None, "models": ["gpt-4.1", "gpt-4.1-mini"]}
    assert KEY not in answer.text
    assert seen[0].headers["Authorization"] == f"Bearer {KEY}"
    assert client.get("connections").json() == []  # listing saves nothing


def test_the_saved_key_of_ones_own_connection_lists_its_models(
    client: ApiClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[httpx2.Request] = []
    monkeypatch.setattr(connection_routes, "CHECK_TRANSPORT", _provider(seen))
    claude = {"name": "Lab Claude", "kind": "anthropic", "model": "gpt-4.1", "api_key": KEY}
    made = _create(client, claude)
    body = {"kind": "anthropic", "connection_id": made["id"]}
    answer = client.post("connections/models", json=body)
    assert answer.json()["models"] == ["gpt-4.1", "llama3.1"]  # not filtered: not OpenAI
    assert seen[0].headers["x-api-key"] == KEY and KEY not in answer.text
    assert client.as_user("ben").post("connections/models", json=body).status_code == 404
    assert len(seen) == 1  # another person's connection never reached the provider


def test_listing_models_refuses_a_blocked_address_no_key_and_says_a_refusal(
    client: ApiClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[httpx2.Request] = []
    monkeypatch.setattr(connection_routes, "CHECK_TRANSPORT", _provider(seen))
    blocked = {"kind": "openai-compatible", "base_url": "https://sneaky.example.org/v1"}
    refused = client.post("connections/models", json=blocked)
    assert refused.status_code == 422 and "link-local" in refused.json()["detail"]
    no_key = client.post("connections/models", json={"kind": "openai"})
    assert no_key.status_code == 422 and "needs an API key" in no_key.json()["detail"]
    no_url = client.post("connections/models", json={"kind": "openai-compatible"})
    assert no_url.status_code == 422
    assert seen == []
    local = {"kind": "openai-compatible", "base_url": "http://localhost:11434/v1"}
    assert client.post("connections/models", json=local).json()["models"] == [
        "gpt-4.1",
        "llama3.1",
    ]
    assert not any(r.url.path.endswith("/api/show") for r in seen)  # no tools question here
    monkeypatch.setattr(connection_routes, "CHECK_TRANSPORT", _catalogue([], status=401))
    result = client.post("connections/models", json={"kind": "openai", "api_key": KEY}).json()
    assert result["active"] is False and "refused the key" in result["reason"]
    assert result["models"] == []


def test_a_saved_key_goes_only_to_its_own_provider(
    client: ApiClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1055 R1-6: an OpenAI connection's key is never sent to Anthropic or a typed address."""
    seen: list[httpx2.Request] = []
    monkeypatch.setattr(connection_routes, "CHECK_TRANSPORT", _provider(seen))
    made = _create(client, OPENAI)
    for kind in ("anthropic", "openai-compatible"):
        body = {"kind": kind, "connection_id": made["id"], "base_url": "http://localhost:11434/v1"}
        refused = client.post("connections/models", json=body)
        assert refused.status_code == 422 and "its own provider" in refused.json()["detail"]
    assert seen == []


def test_openai_chat_models_are_kept_before_the_list_is_cut(
    client: ApiClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1055 R1-5: 300 fine-tuned embeddings sort first; the chat models still come back."""

    def handle(request: httpx2.Request) -> httpx2.Response:
        ids = [f"ft:text-embedding-3-small:lab:{n:03d}" for n in range(300)]
        ids += ["gpt-4.1", "gpt-3.5-turbo-instruct"]
        return httpx2.Response(200, json={"data": [{"id": i} for i in ids]})

    monkeypatch.setattr(connection_routes, "CHECK_TRANSPORT", httpx2.MockTransport(handle))
    answer = client.post("connections/models", json={"kind": "openai", "api_key": KEY}).json()
    assert answer["models"] == ["gpt-4.1"]  # instruct models cannot chat either
