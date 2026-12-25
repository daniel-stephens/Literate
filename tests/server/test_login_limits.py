"""Log-in limits (H12-4a): wrong passwords per username and per address, counted in Postgres,
with a fake clock."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.conf import settings
from django.test import RequestFactory, override_settings

from literate_server import ratelimit
from literate_server.accounts.models import LoginFailure
from literate_server.auth import WRONG_LOGIN
from tests.api.backends import ApiBackend, ApiClient
from tests.server.test_auth import PASSWORD, _user

pytestmark = pytest.mark.postgres

WRONG = "not the password at all"


class FakeClock:
    """The time the limiter sees, moved by the test."""

    def __init__(self) -> None:
        self.now = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    fake = FakeClock()
    monkeypatch.setattr(ratelimit, "clock", fake)
    return fake


def _try(client: ApiClient, password: str, username: str = "dana") -> Any:
    if settings.CSRF_COOKIE_NAME not in client.cookies:
        client.get("auth/me")  # the CSRF cookie, as the log-in form asks for it
    token = client.cookies[settings.CSRF_COOKIE_NAME]
    return client.post(
        "auth/login",
        json={"username": username, "password": password},
        headers={"X-CSRFToken": token},
    )


def test_the_sixth_wrong_password_is_refused_and_so_is_the_right_one_until_the_window_passes(
    backend: ApiBackend, clock: FakeClock
) -> None:
    _user(backend)
    client = backend.client(login=False)
    for _ in range(5):
        answer = _try(client, WRONG)
        assert answer.status_code == 401 and answer.json() == {"detail": WRONG_LOGIN}
        clock.advance(60)  # failures at 0, 1, 2, 3 and 4 minutes; now 5
    sixth = _try(client, WRONG)
    assert sixth.status_code == 429
    assert sixth.headers["Retry-After"] == str(10 * 60)  # the first one leaves at 15 minutes
    assert sixth.json() == {"detail": "Too many failed log-ins: try again in 10 minutes."}
    right = _try(client, PASSWORD)
    assert right.status_code == 429 and "Retry-After" in right.headers
    assert client.get("projects").status_code == 401  # no session

    clock.advance(10 * 60 - 1)
    assert _try(client, PASSWORD).headers["Retry-After"] == "1"
    clock.advance(1)  # the first failure is out of the window: one try is free again
    assert _try(client, PASSWORD).status_code == 200
    assert client.get("projects").status_code == 200


def test_a_refused_attempt_is_not_counted_so_the_window_ends_on_its_own(
    backend: ApiBackend, clock: FakeClock
) -> None:
    _user(backend)
    client = backend.client(login=False)
    for _ in range(5):
        _try(client, WRONG)
    for _ in range(10):  # an attacker keeps trying while refused
        assert _try(client, WRONG).status_code == 429
        clock.advance(60)
    clock.advance(5 * 60 + 1)
    assert _try(client, PASSWORD).status_code == 200


def test_failures_from_one_address_across_many_usernames_are_limited(
    backend: ApiBackend, clock: FakeClock
) -> None:
    _user(backend)
    client = backend.client(login=False)
    with override_settings(LITERATE_LOGIN_MAX_FAILURES_PER_ADDRESS=4):
        for name in ("ana", "ben", "cai", "dev"):
            assert _try(client, WRONG, username=name).status_code == 401
        refused = _try(client, PASSWORD)  # dana has no failure of her own
        assert refused.status_code == 429 and int(refused.headers["Retry-After"]) == 15 * 60


def test_a_successful_log_in_clears_the_usernames_failures(
    backend: ApiBackend, clock: FakeClock
) -> None:
    _user(backend)
    client = backend.client(login=False)
    for _ in range(4):
        _try(client, WRONG)
    assert _try(client, PASSWORD).status_code == 200
    other = backend.client(login=False)
    for _ in range(4):  # four more: without the clearing this would be nine
        assert _try(other, WRONG).status_code == 401
    assert _try(other, PASSWORD).status_code == 200


def test_two_web_processes_share_the_count(backend: ApiBackend, clock: FakeClock) -> None:
    """Two APIs (as two web processes) over one database: failures in one count in the other."""
    _user(backend)
    first, second = backend.client(login=False), backend.client(login=False)
    for client in (first, second, first, second, first):
        assert _try(client, WRONG).status_code == 401
    assert _try(second, PASSWORD).status_code == 429
    assert _try(first, PASSWORD).status_code == 429


def test_old_failures_are_deleted_when_one_is_written(
    backend: ApiBackend, clock: FakeClock
) -> None:
    from literate_server.accounts.models import LoginFailure

    _user(backend)
    client = backend.client(login=False)
    _try(client, WRONG, username="ana")
    clock.advance(15 * 60)
    _try(client, WRONG, username="ben")
    assert sorted(LoginFailure.objects.values_list("key", flat=True)) == [
        "addr:testclient",
        "pair:ben@testclient",
        "user:ben",
    ]


def _request(**meta: str) -> Any:
    return RequestFactory().post("/api/auth/login", REMOTE_ADDR="198.51.100.4", **meta)


def test_x_forwarded_for_is_ignored_unless_the_proxy_is_trusted() -> None:
    forwarded = _request(HTTP_X_FORWARDED_FOR="203.0.113.7, 10.0.0.2")
    with override_settings(LITERATE_TRUSTED_PROXY=False):
        assert ratelimit.client_address(forwarded) == "198.51.100.4"
    with override_settings(LITERATE_TRUSTED_PROXY=True):
        assert ratelimit.client_address(forwarded) == "203.0.113.7"  # the first hop
        assert ratelimit.client_address(_request()) == "198.51.100.4"
        not_an_address = _request(HTTP_X_FORWARDED_FOR="evil, 10.0.0.2")
        assert ratelimit.client_address(not_an_address) == "198.51.100.4"


def test_without_a_trusted_proxy_a_forged_header_does_not_dodge_the_address_limit(
    backend: ApiBackend, clock: FakeClock
) -> None:
    _user(backend)
    client = backend.client(login=False)
    with override_settings(LITERATE_LOGIN_MAX_FAILURES_PER_ADDRESS=2):
        for hop in ("203.0.113.1", "203.0.113.2"):
            client.headers["X-Forwarded-For"] = hop
            assert _try(client, WRONG, username=hop).status_code == 401
        client.headers["X-Forwarded-For"] = "203.0.113.3"
        assert _try(client, PASSWORD).status_code == 429


def test_a_blank_username_counts_against_the_address_only(backend: ApiBackend) -> None:
    backend.database()
    LoginFailure.objects.all().delete()
    ratelimit.record_failure("", "203.0.113.9")
    assert sorted(LoginFailure.objects.values_list("key", flat=True)) == ["addr:203.0.113.9"]


# ---- per username and address, with a bounded total per username (#546) ---------------------


def _fail(username: str, address: str, times: int) -> None:
    for _ in range(times):
        ratelimit.record_failure(username, address)


def test_guesses_from_one_address_do_not_lock_the_username_at_another(
    backend: ApiBackend, clock: FakeClock
) -> None:
    backend.database()
    _fail("dana", "203.0.113.5", 5)
    assert ratelimit.retry_after("dana", "203.0.113.5") == 15 * 60  # that address is refused
    assert ratelimit.retry_after("dana", "198.51.100.7") is None  # dana, at home, is not
    assert ratelimit.retry_after("DANA", "203.0.113.5") == 15 * 60  # whatever the case


def test_many_addresses_cannot_each_take_five_tries_without_limit(
    backend: ApiBackend, clock: FakeClock
) -> None:
    backend.database()
    for n in range(5):  # four tries each from five addresses: no pair is over its limit of 5
        _fail("dana", f"203.0.113.{n}", 4)
        assert ratelimit.retry_after("dana", f"203.0.113.{n}") == (None if n < 4 else 15 * 60)
    # 20 in the window: the username is refused from an address that never failed
    assert ratelimit.retry_after("dana", "198.51.100.7") == 15 * 60
    assert ratelimit.retry_after("ben", "198.51.100.7") is None  # another username is not
    clock.advance(15 * 60)
    assert ratelimit.retry_after("dana", "198.51.100.7") is None  # and it runs out on its own
    with override_settings(LITERATE_LOGIN_MAX_FAILURES_PER_USERNAME=2):
        _fail("ben", "203.0.113.1", 1)
        _fail("ben", "203.0.113.2", 1)
        assert ratelimit.retry_after("ben", "198.51.100.7") == 15 * 60


def test_a_log_in_clears_only_the_usernames_failures_at_its_own_address(
    backend: ApiBackend, clock: FakeClock
) -> None:
    from literate_server.accounts.models import LoginFailure

    backend.database()
    _fail("dana", "198.51.100.7", 4)
    _fail("dana", "203.0.113.5", 5)
    ratelimit.clear("dana", "198.51.100.7")  # dana logs in at home
    keys = sorted(LoginFailure.objects.values_list("key", flat=True).distinct())
    assert keys == [
        "addr:198.51.100.7",
        "addr:203.0.113.5",
        "pair:dana@203.0.113.5",
        "user:dana",
    ]
    assert LoginFailure.objects.filter(key="user:dana").count() == 9  # the total is not reset
    assert ratelimit.retry_after("dana", "203.0.113.5") == 15 * 60  # the guesser stays refused
    assert ratelimit.retry_after("dana", "198.51.100.7") is None
    ratelimit.clear("", "198.51.100.7")  # a blank username has nothing to clear
    assert LoginFailure.objects.filter(key__startswith="addr:").count() == 9


def test_the_longest_username_and_address_fit_the_key(backend: ApiBackend) -> None:
    from literate_server.accounts.models import LoginFailure

    backend.database()
    address = "2001:0db8:85a3:0000:0000:8a2e:0370:7334"  # 39 characters
    ratelimit.record_failure("N" * 150, address)
    longest = max(LoginFailure.objects.values_list("key", flat=True), key=len)
    assert longest == f"pair:{'n' * 150}@{address}" and len(longest) <= 200
