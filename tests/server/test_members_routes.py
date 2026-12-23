"""The members routes (H12-2b): an owner adds, re-roles and removes members; a project keeps at
least one owner; ``GET /users`` lists the active accounts' names for the picker."""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model

from literate_server import members
from literate_server.routes import members as member_routes
from tests.api.backends import TEST_USER, ApiBackend, ApiClient

pytestmark = pytest.mark.postgres


def _account(backend: ApiBackend, username: str, *, active: bool = True) -> None:
    backend.database()
    user, _ = get_user_model().objects.get_or_create(
        username=username, defaults={"email": f"{username}@example.org"}
    )
    user.is_active = active
    user.save()


def _client(backend: ApiBackend, username: str) -> ApiClient:
    _account(backend, username)
    client = backend.client(login=False)
    client.log_in(username)
    return client


def _listed(client: ApiClient) -> dict[str, str]:
    answer = client.get("projects/demo/members")
    assert answer.status_code == 200, answer.text
    return {row["username"]: row["role"] for row in answer.json()["members"]}


def test_an_owner_adds_re_roles_and_removes_a_member(backend: ApiBackend) -> None:
    backend.create("demo")
    _account(backend, "ana")
    owner = backend.client()
    added = owner.put("projects/demo/members/ana", json={"role": "reviewer"})
    assert added.status_code == 200, added.text
    assert added.json() == {"username": "ana", "role": "reviewer"}
    assert _listed(owner) == {TEST_USER: "owner", "ana": "reviewer"}
    assert owner.put("projects/demo/members/ana", json={"role": "read-only"}).status_code == 200
    assert _listed(owner)["ana"] == "read-only"
    removed = owner.delete("projects/demo/members/ana")
    assert removed.status_code == 200, removed.text
    assert _listed(owner) == {TEST_USER: "owner"}


@pytest.mark.parametrize("role", [members.REVIEWER, members.READ_ONLY])
def test_other_roles_read_the_list_but_get_403_on_each_change(
    backend: ApiBackend, role: str
) -> None:
    backend.create("demo")
    backend.own("demo", "ana", members.REVIEWER)
    backend.own("demo", "carl", role)
    carl = _client(backend, "carl")
    listed = carl.get("projects/demo/members")
    assert listed.status_code == 200
    assert listed.json()["role"] == role
    for answer in (
        carl.put("projects/demo/members/ana", json={"role": "owner"}),
        carl.put("projects/demo/members/carl", json={"role": "owner"}),
        carl.delete("projects/demo/members/ana"),
    ):
        assert answer.status_code == 403, answer.text
    assert _listed(carl) == {TEST_USER: "owner", "ana": "reviewer", "carl": role}


def test_the_last_owner_cannot_be_removed_or_demoted(backend: ApiBackend) -> None:
    backend.create("demo")
    owner = backend.client()
    for answer in (
        owner.delete(f"projects/demo/members/{TEST_USER}"),
        owner.put(f"projects/demo/members/{TEST_USER}", json={"role": "reviewer"}),
    ):
        assert answer.status_code == 409, answer.text
        assert answer.json() == {"detail": member_routes.LAST_OWNER}
    assert _listed(owner) == {TEST_USER: "owner"}
    backend.own("demo", "ana", members.OWNER)  # with a second owner, either may step down
    assert owner.put(f"projects/demo/members/{TEST_USER}", json={"role": "reviewer"}).json() == {
        "username": TEST_USER,
        "role": "reviewer",
    }


def test_an_owner_whose_account_is_inactive_does_not_count(backend: ApiBackend) -> None:
    backend.create("demo")
    owner = backend.client()
    backend.own("demo", "ana", members.OWNER)
    get_user_model().objects.filter(username="ana").update(is_active=False)
    answer = owner.delete(f"projects/demo/members/{TEST_USER}")
    assert answer.status_code == 409, answer.text
    assert owner.delete("projects/demo/members/ana").status_code == 200  # an inactive one may go


def test_an_unknown_username_gets_404_with_a_plain_message(backend: ApiBackend) -> None:
    backend.create("demo")
    _account(backend, "gone", active=False)
    _account(backend, "ana")
    owner = backend.client()
    for name in ("ghost", "gone"):  # an inactive account cannot be added either
        answer = owner.put(f"projects/demo/members/{name}", json={"role": "reviewer"})
        assert answer.status_code == 404
        assert answer.json() == {"detail": member_routes.NO_ACCOUNT.format(username=name)}
    answer = owner.delete("projects/demo/members/ana")  # an account, but not on the project
    assert answer.status_code == 404
    assert answer.json() == {"detail": member_routes.NOT_A_MEMBER.format(username="ana")}


def test_an_unknown_role_is_refused(backend: ApiBackend) -> None:
    backend.create("demo")
    _account(backend, "ana")
    answer = backend.client().put("projects/demo/members/ana", json={"role": "admin"})
    assert answer.status_code == 422
    assert _listed(backend.client()) == {TEST_USER: "owner"}


def test_a_project_status_gives_the_callers_role(backend: ApiBackend) -> None:
    backend.create("demo")
    backend.own("demo", "rita", members.READ_ONLY)
    assert backend.client().get("projects/demo").json()["role"] == "owner"
    assert _client(backend, "rita").get("projects/demo").json()["role"] == "read-only"


def test_users_needs_a_login_and_gives_active_names_only(backend: ApiBackend) -> None:
    backend.create("demo")
    _account(backend, "ben")
    _account(backend, "gone", active=False)
    assert backend.client(login=False).get("users").status_code == 401
    answer = backend.client().get("users")
    assert answer.status_code == 200
    names = answer.json()["users"]  # accounts of earlier tests stay; this one's are checked
    assert {"ben", TEST_USER} <= set(names) and "gone" not in names
    assert names == sorted(names)
    assert "@" not in answer.text  # names only: no emails
