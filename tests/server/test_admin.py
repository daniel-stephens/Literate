"""The admin page (H12-5a): superusers only, its log-in under the H12-4a limits and recorded,
the activity record read-only, a lock-out undone by deleting its rows, reserved names and the last
owner refused, its writes recorded without values, its CSS served with DEBUG off."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import Client, override_settings

from literate_server.accounts.models import LoginFailure
from literate_server.activity.models import Activity
from literate_server.admin import ChangeUserForm
from literate_server.members import LAST_OWNER
from literate_server.ratelimit import too_many
from literate_server.store.models import Membership
from tests.api.backends import TEST_USER, ApiBackend
from tests.server.test_activity import _containing
from tests.server.test_auth import PASSWORD

pytestmark = pytest.mark.postgres

WRONG = "not the password at all"
NEW = {"slug": "demo", "name": "Demo", "review_type": "scoping"}


@pytest.fixture
def users(backend: ApiBackend) -> Iterator[None]:
    """A superuser ``root`` and a staff (not superuser) ``sam``, both with :data:`PASSWORD`;
    the accounts these tests made are deleted after."""
    backend.database()
    model = get_user_model()
    model.objects.create_superuser("root", password=PASSWORD)
    model.objects.create_user("sam", password=PASSWORD, is_staff=True)
    yield
    model.objects.exclude(username=TEST_USER).delete()


def _admin(username: str = "root") -> Client:
    client = Client()
    client.force_login(get_user_model().objects.get(username=username))
    return client


def _log_in(client: Client, password: str, username: str = "root") -> object:
    return client.post(
        "/admin/login/", {"username": username, "password": password, "next": "/admin/"}
    )


def _kinds(route: str) -> list[tuple[str, str, int | None]]:
    return list(
        Activity.objects.filter(route=route)
        .order_by("id")
        .values_list("username", "kind", "status")
    )


def test_only_an_active_superuser_gets_the_admin_index(users: None) -> None:
    anonymous = Client().get("/admin/")
    assert anonymous.status_code == 302 and anonymous["Location"].startswith("/admin/login/")
    staff = _admin("sam").get("/admin/")  # is_staff alone is not enough
    assert staff.status_code == 302 and staff["Location"].startswith("/admin/login/")
    index = _admin().get("/admin/")
    assert index.status_code == 200 and b"Literate admin" in index.content
    get_user_model().objects.filter(username="root").update(is_active=False)
    assert _admin().get("/admin/").status_code == 302


def test_the_admin_login_is_limited_counted_recorded_and_unlocked_by_deleting_the_rows(
    users: None,
) -> None:
    client = Client()
    for _ in range(5):
        assert _log_in(client, WRONG).status_code == 200  # the form again, with its error
    refused = _log_in(client, PASSWORD)
    assert refused.status_code == 429
    assert too_many(int(refused["Retry-After"])).encode() in refused.content
    assert LoginFailure.objects.filter(key="user:root").count() == 5  # the API's rows
    assert _log_in(Client(), PASSWORD, username="sam").status_code == 200  # not an admin
    assert _kinds("/admin/login/") == [("root", "login-failed", 200)] * 5 + [
        ("root", "login-refused", 429),
        ("sam", "login-failed", 200),
    ]

    other = Client()
    other.force_login(get_user_model().objects.get(username="sam"))
    get_user_model().objects.filter(username="sam").update(is_superuser=True)
    listed = other.get("/admin/accounts/loginfailure/")
    assert listed.status_code == 200 and b"user:root" in listed.content
    assert LoginFailure.objects.filter(key__startswith="pair:root@").count() == 5
    found = other.get("/admin/accounts/loginfailure/?q=root")  # the guide's search: the name alone
    assert b"user:root" in found.content and b"pair:root@" in found.content
    mine = LoginFailure.objects.filter(key="user:root") | LoginFailure.objects.filter(
        key__startswith="pair:root@"
    )
    for row in mine:  # the username's rows and its rows at each address
        page = f"/admin/accounts/loginfailure/{row.pk}/delete/"
        assert other.post(page, {"post": "yes"}).status_code == 302
    logged_in = _log_in(client, PASSWORD)
    assert logged_in.status_code == 302 and logged_in["Location"] == "/admin/"
    assert client.get("/admin/").status_code == 200
    assert _kinds("/admin/login/")[-1] == ("root", "login", 302)


def test_a_blank_password_counts_as_a_failure_and_never_as_a_log_in(users: None) -> None:
    client = Client()
    for _ in range(4):
        assert _log_in(client, WRONG).status_code == 200
    assert _log_in(client, "").status_code == 200  # the form again: the password is required
    assert LoginFailure.objects.filter(key="user:root").count() == 5  # not cleared
    _log_in(client, WRONG)
    assert _log_in(client, PASSWORD).status_code == 429
    assert not Activity.objects.filter(kind="login").exists()


def test_the_lists_open_and_the_activity_record_is_read_only(
    users: None, backend: ApiBackend
) -> None:
    assert backend.client().post("projects", json=NEW).status_code == 201
    admin = _admin()
    for page in (
        "/admin/auth/user/",
        "/admin/store/membership/?role__exact=owner",
        "/admin/activity/activity/?q=tester",
        "/admin/accounts/loginfailure/",
    ):
        assert admin.get(page).status_code == 200, page
    row = Activity.objects.get(username=TEST_USER)
    assert admin.get("/admin/activity/activity/add/").status_code == 403
    assert (
        admin.post(f"/admin/activity/activity/{row.pk}/change/", {"kind": "x"}).status_code == 403
    )
    assert (
        admin.post(f"/admin/activity/activity/{row.pk}/delete/", {"post": "yes"}).status_code == 403
    )
    assert Activity.objects.get(pk=row.pk).kind == "write"


@pytest.mark.parametrize("name", ["agent", "auto", "system", "screening-agent", "literate-cli"])
def test_a_name_kept_for_the_agents_is_refused(users: None, name: str) -> None:
    answer = _admin().post(
        "/admin/auth/user/add/",
        {"username": name, "usable_password": "true", "password1": PASSWORD, "password2": PASSWORD},
    )
    assert answer.status_code == 200 and b"kept for the agents" in answer.content
    assert not get_user_model().objects.filter(username=name).exists()
    sam = get_user_model().objects.get(username="sam")
    form = ChangeUserForm(data={"username": name, "date_joined": sam.date_joined}, instance=sam)
    assert not form.is_valid() and "username" in form.errors
    with pytest.raises(CommandError, match="kept for the agents"):
        call_command("adduser", name, "--password-stdin")  # refused before the password


def test_the_last_active_owner_is_neither_demoted_nor_removed(
    users: None, backend: ApiBackend
) -> None:
    assert backend.client().post("projects", json=NEW).status_code == 201
    owner = Membership.objects.get(user__username=TEST_USER)
    admin = _admin()
    page = f"/admin/store/membership/{owner.pk}/"
    fields = {"project": owner.project_id, "user": owner.user_id, "role": "reviewer"}
    demoted = admin.post(page + "change/", fields)
    assert demoted.status_code == 200 and LAST_OWNER.encode() in demoted.content
    removed = admin.post(page + "delete/", {"post": "yes"}, follow=True)
    assert LAST_OWNER.encode() in removed.content
    assert Membership.objects.get(pk=owner.pk).role == "owner"

    assert admin.get("/admin/store/membership/abc/delete/").status_code == 302  # no such row

    sam = get_user_model().objects.get(username="sam")
    added = admin.post("/admin/store/membership/add/", {**fields, "user": sam.pk, "role": "owner"})
    assert added.status_code == 302
    assert admin.post(page + "change/", fields).status_code == 302  # another owner now
    assert Membership.objects.get(pk=owner.pk).role == "reviewer"


def test_the_only_active_owners_account_is_neither_deleted_nor_deactivated(
    users: None, backend: ApiBackend
) -> None:
    # #577: deleting the account takes its memberships with it, and an inactive owner is no owner
    assert backend.client().post("projects", json=NEW).status_code == 201
    model = get_user_model()
    owner = model.objects.get(username=TEST_USER)
    admin = _admin()
    page = f"/admin/auth/user/{owner.pk}/"
    refusal = b"Without this account, demo would have no active owner"
    deleted = admin.post(page + "delete/", {"post": "yes"}, follow=True)
    assert refusal in deleted.content and model.objects.filter(pk=owner.pk).exists()
    fields = {"username": TEST_USER, "date_joined_0": "2026-12-23", "date_joined_1": "09:00:00"}
    off = admin.post(page + "change/", fields)  # no "is_active": the box is unticked
    assert off.status_code == 200 and refusal in off.content
    assert model.objects.get(pk=owner.pk).is_active
    assert admin.post(page + "change/", {**fields, "is_active": "on"}).status_code == 302
    listed = admin.get("/admin/auth/user/")
    assert b"delete_selected" not in listed.content  # no bulk delete around the check
    assert admin.get("/admin/auth/user/abc/delete/").status_code == 302  # no such row

    # with a second active owner, both are allowed
    sam = model.objects.get(username="sam")
    Membership.objects.create(
        project=Membership.objects.get(user=owner).project, user=sam, role="owner"
    )
    assert admin.post(page + "change/", fields).status_code == 302
    assert not model.objects.get(pk=owner.pk).is_active
    # sam is now the only active owner; an account that is already inactive may be deleted
    refused = admin.post(f"/admin/auth/user/{sam.pk}/delete/", {"post": "yes"}, follow=True)
    assert refusal in refused.content
    assert admin.post(page + "delete/", {"post": "yes"}).status_code == 302
    assert not model.objects.filter(pk=owner.pk).exists()


def test_logging_out_of_the_admin_is_recorded(users: None) -> None:
    admin = _admin()
    assert admin.get("/admin/logout/").status_code == 405  # Django logs out on POST only
    assert _kinds("/admin/logout/") == []
    assert admin.post("/admin/logout/").status_code == 200
    assert _kinds("/admin/logout/") == [("root", "logout", 200)]
    assert admin.get("/admin/").status_code == 302  # logged out
    Client().post("/admin/logout/")  # nobody to log out: nothing recorded
    assert _kinds("/admin/logout/") == [("root", "logout", 200)]


def test_an_admin_write_is_recorded_without_its_values(users: None) -> None:
    admin = _admin()
    secret = "Zebulon-Quartz"
    added = admin.post(
        "/admin/auth/user/add/",
        {
            "username": "ada",
            "usable_password": "true",
            "password1": secret * 2,
            "password2": secret * 2,
        },
    )
    assert added.status_code == 302
    ada = get_user_model().objects.get(username="ada")
    page = f"/admin/auth/user/{ada.pk}/change/"
    changed = admin.post(
        page,
        {
            "username": "ada",
            "first_name": secret,
            "is_active": "on",
            "date_joined_0": "2026-12-23",
            "date_joined_1": "09:00:00",
        },
    )
    assert changed.status_code == 302
    assert get_user_model().objects.get(pk=ada.pk).first_name == secret
    assert list(
        Activity.objects.filter(kind="admin").order_by("id").values_list("username", "route")
    ) == [("root", f"add auth.user {ada.pk}: ada"), ("root", f"change auth.user {ada.pk}: ada")]
    assert _containing(secret) == 0


def test_the_admins_css_is_served_with_debug_off(backend: ApiBackend) -> None:
    backend.database()
    with override_settings(DEBUG=False):
        css = Client().get("/static/admin/css/base.css")
        assert css.status_code == 200
        assert css["Content-Type"].startswith("text/css")
        assert Client().get("/static/admin/css/missing.css").status_code == 404
