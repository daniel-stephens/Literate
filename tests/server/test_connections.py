"""A person's own model connections (H13-6a): keys encrypted at rest and never answered, logged or
recorded; each person's own; the "Where your papers go" page names its host; and the addresses it
may send to."""

from __future__ import annotations

import logging
from typing import Any

import pytest
from cryptography.fernet import Fernet
from django.db import connection

from literate_server.activity.models import Activity
from literate_server.connections import address, secret
from literate_server.connections.models import ModelConnection
from tests.api.backends import ApiBackend, ApiClient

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
