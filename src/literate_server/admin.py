"""The admin page at ``/admin/`` (H12-5a, SPEC §3.10 "Accounts"): Django's admin site for the
server's owner, to manage accounts from a browser instead of the command line.

- Only an active **superuser** may use it (``adduser --admin``); ``is_staff`` alone is not enough.
- Its log-in form is under the same limits as ``POST /api/auth/login``
  (:mod:`literate_server.ratelimit`): a refusal answers 429 with ``Retry-After``, and the attempts
  are recorded in the activity record as ``login``, ``login-failed`` or ``login-refused``.
- Users (add, deactivate, set a password; a name kept for the agents is refused; the only active
  owner of a project is neither deleted nor deactivated), project members (a project keeps an
  active owner, as the API's 409), the activity record (read-only, for superusers too) and
  log-in failures (deleting a name's ``user:<name>`` and ``pair:<name>@<address>`` rows unlocks
  that account).
- Feedback sent with the web UI's Feedback button (H12-5b): listed newest first, filtered and
  searched; only its status can be changed, nothing added; a superuser may delete it.
- Every add, change and delete made here is recorded as an ``admin`` row: the model and the
  object's id and name, never the field values or a password.
"""

from __future__ import annotations

from typing import Any

from django import forms
from django.contrib import admin, messages
from django.contrib.admin.forms import AdminAuthenticationForm
from django.contrib.admin.utils import unquote
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.forms import AdminUserCreationForm, UserChangeForm
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Model, QuerySet
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect

from literate_server import members, ratelimit
from literate_server.accounts.models import LoginFailure
from literate_server.accounts.names import refused
from literate_server.activity.models import Activity
from literate_server.activity.record import known_username, record
from literate_server.feedback.models import Feedback
from literate_server.store.models import ROLES, Membership

LOGIN_ROUTE = "/admin/login/"
LOGOUT_ROUTE = "/admin/logout/"
ONLY_OWNER = (
    "Without this account, {projects} would have no active owner: make someone else an owner"
    " there before deleting or deactivating it"
)
NOT_AN_ADMIN = "This account cannot use the admin page: it needs an admin (superuser) account."


class LimitedLoginForm(AdminAuthenticationForm):
    """The admin's log-in form under the H12-4a limits, for superusers only. ``outcome`` says
    what happened (the activity record's kind) and ``wait`` the seconds of a refusal."""

    outcome = "login-failed"
    wait: int | None = None
    right_password = False

    def clean(self) -> dict[str, Any]:
        """Refuse over the limit, whatever the password; count a wrong or blank password; clear
        the username's failures only when the log-in succeeded."""
        username = str(self.cleaned_data.get("username") or "")
        address = ratelimit.client_address(self.request) if self.request else "unknown"
        self.wait = ratelimit.retry_after(username, address)
        if self.wait is not None:
            self.outcome = "login-refused"
            raise ValidationError(ratelimit.too_many(self.wait), code="too_many")
        try:
            cleaned = super().clean()
        except ValidationError:
            if not self.right_password:  # a person without admin rights is not an attacker
                ratelimit.record_failure(username, address)
            raise
        if self.user_cache is None or self.errors:  # e.g. a blank password: nothing was checked
            ratelimit.record_failure(username, address)
            return cleaned
        ratelimit.clear(username, address)
        self.outcome = "login"
        return cleaned

    def confirm_login_allowed(self, user: Any) -> None:
        """Only an active superuser may log in here."""
        self.right_password = True
        if not (user.is_active and user.is_superuser):
            raise ValidationError(NOT_AN_ADMIN, code="not_admin")


class LiterateAdminSite(admin.AdminSite):
    """The admin site: superusers only, its log-in limited and recorded."""

    site_header = "Literate admin"
    site_title = "Literate admin"
    index_title = "Accounts"
    login_form = LimitedLoginForm

    def has_permission(self, request: HttpRequest) -> bool:
        """An active superuser only."""
        user = request.user
        return bool(user.is_active and getattr(user, "is_superuser", False))

    def login(self, request: HttpRequest, extra_context: dict[str, Any] | None = None) -> Any:
        """Django's admin log-in, a refusal answering 429 with ``Retry-After``, every attempt
        recorded (the username only when such an account exists)."""
        response = super().login(request, extra_context)
        if request.method != "POST":
            return response
        form = getattr(response, "context_data", None) or {}
        form = form.get("form")
        outcome = form.outcome if isinstance(form, LimitedLoginForm) else "login"
        if isinstance(form, LimitedLoginForm) and form.wait is not None:
            response.status_code = 429
            response["Retry-After"] = str(form.wait)
        record(
            outcome,
            username=known_username(request.POST.get("username", "")),
            address=ratelimit.client_address(request),
            method="POST",
            route=LOGIN_ROUTE,
            status=response.status_code,
        )
        return response

    def logout(self, request: HttpRequest, extra_context: dict[str, Any] | None = None) -> Any:
        """Django's admin log-out, recorded as ``logout`` like the API's (#577); a request that
        logs nobody out (a GET, or no session) records nothing."""
        username = request.user.get_username() if request.user.is_authenticated else ""
        response = super().logout(request, extra_context)
        if username and request.method == "POST":
            record(
                "logout",
                username=username,
                address=ratelimit.client_address(request),
                method="POST",
                route=LOGOUT_ROUTE,
                status=response.status_code,
            )
        return response


site = LiterateAdminSite(name="admin")


class Recorded(admin.ModelAdmin):  # type: ignore[type-arg]
    """Records each add, change and delete in the activity record, never the field values."""

    def _record(self, request: HttpRequest, verb: str, obj: Model) -> None:
        record(
            "admin",
            username=request.user.get_username(),
            address=ratelimit.client_address(request),
            method=request.method or "",
            route=f"{verb} {obj._meta.label_lower} {obj.pk}: {obj}",
        )

    def log_addition(self, request: HttpRequest, obj: Model, message: Any) -> Any:
        """Django's history entry, and an ``admin`` row."""
        self._record(request, "add", obj)
        return super().log_addition(request, obj, message)

    def log_change(self, request: HttpRequest, obj: Model, message: Any) -> Any:
        """Django's history entry, and an ``admin`` row."""
        self._record(request, "change", obj)
        return super().log_change(request, obj, message)

    def log_deletions(self, request: HttpRequest, queryset: Any) -> Any:
        """Django's history entries, and an ``admin`` row per object."""
        for obj in queryset:
            self._record(request, "delete", obj)
        return super().log_deletions(request, queryset)


def _person(username: str) -> str:
    reason = refused(username)
    if reason is not None:
        raise ValidationError(reason, code="reserved")
    return username


class AddUserForm(AdminUserCreationForm):
    """Django's add-user form, refusing a name kept for the agents."""

    def clean_username(self) -> str:
        """The username, unless kept for the agents."""
        return _person(super().clean_username())


class ChangeUserForm(UserChangeForm):  # type: ignore[type-arg]
    """Django's change-user form, refusing a name kept for the agents."""

    def clean_username(self) -> str:
        """The username, unless kept for the agents."""
        return _person(self.cleaned_data["username"])

    def clean(self) -> dict[str, Any]:
        """Refuse to deactivate the only active owner of a project (#577): an owner who cannot
        log in does not count as one."""
        cleaned = super().clean() or {}
        user = self.instance
        if user.pk is not None and cleaned.get("is_active") is False:
            was_active = get_user_model().objects.filter(pk=user.pk, is_active=True).exists()
            projects = members.only_owner_of(user.get_username()) if was_active else []
            if projects:
                raise ValidationError(
                    ONLY_OWNER.format(projects=", ".join(projects)), code="last_owner"
                )
        return cleaned


@admin.register(get_user_model(), site=site)
class Users(Recorded, UserAdmin):  # type: ignore[type-arg]
    """Accounts: add one, deactivate one, set a password."""

    add_form = AddUserForm
    form = ChangeUserForm
    actions = None  # a delete goes through delete_view, which keeps every project an owner

    def delete_view(
        self, request: HttpRequest, object_id: str, extra_context: dict[str, Any] | None = None
    ) -> HttpResponse:
        """Django's delete page, unless the account is the only active owner of a project: the
        delete would take its memberships with it (#577)."""
        with transaction.atomic():  # the owners' rows stay locked until the delete
            user = self.get_object(request, unquote(object_id))  # None for a bad id
            projects = members.only_owner_of(user.get_username()) if user is not None else []
            if projects:
                message = ONLY_OWNER.format(projects=", ".join(projects))
                self.message_user(request, message, messages.ERROR)
                return HttpResponseRedirect("../change/")
            return super().delete_view(request, object_id, extra_context)


class MembershipForm(forms.ModelForm):  # type: ignore[type-arg]
    """A membership; taking the last active owner's role away is refused."""

    role = forms.ChoiceField(choices=[(role, role) for role in ROLES])

    class Meta:
        model = Membership
        fields = ("project", "user", "role")

    def clean(self) -> dict[str, Any]:
        """Refuse to demote or move the project's last active owner."""
        cleaned = super().clean() or {}
        if self.instance.pk is None:
            return cleaned
        before = Membership.objects.select_related("project", "user").get(pk=self.instance.pk)
        moved = cleaned.get("project") != before.project or cleaned.get("user") != before.user
        if (moved or cleaned.get("role") != members.OWNER) and members.leaves_no_owner(
            before.project.slug, before.user.username
        ):
            raise ValidationError(members.LAST_OWNER, code="last_owner")
        return cleaned


@admin.register(Membership, site=site)
class Members(Recorded):
    """Who is on which project, in which role."""

    form = MembershipForm
    list_display = ("project", "user", "role")
    list_filter = ("project__slug", "role")
    search_fields = ("user__username", "project__slug")
    actions = None  # a delete goes through delete_view, which keeps an owner

    def delete_view(
        self, request: HttpRequest, object_id: str, extra_context: dict[str, Any] | None = None
    ) -> HttpResponse:
        """Django's delete page, unless it would remove the project's last active owner."""
        with transaction.atomic():  # the owners' rows stay locked until the delete
            member = self.get_object(request, unquote(object_id))  # None for a bad id
            if member is not None and members.leaves_no_owner(
                member.project.slug, member.user.username
            ):
                self.message_user(request, members.LAST_OWNER, messages.ERROR)
                return HttpResponseRedirect("../change/")
            return super().delete_view(request, object_id, extra_context)


class ReadOnly(admin.ModelAdmin):  # type: ignore[type-arg]
    """Listed, never added or changed."""

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Nobody adds rows here."""
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        """Nobody changes rows here."""
        return False


@admin.register(Activity, site=site)
class ActivityAdmin(ReadOnly):
    """Who did what: append-only, so not deleted here either."""

    list_display = ("at", "username", "kind", "project", "method", "route", "status", "address")
    list_filter = ("kind", "at")
    search_fields = ("username",)
    date_hierarchy = "at"

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        """Rows are append-only (``pruneactivity`` is the one way out)."""
        return False


@admin.register(LoginFailure, site=site)
class LoginFailures(Recorded, ReadOnly):
    """Failed log-ins; deleting an account's ``user:<name>`` and ``pair:<name>@<address>`` rows
    unlocks it."""

    list_display = ("key", "at")
    search_fields = ("key",)

    def get_queryset(self, request: HttpRequest) -> QuerySet[LoginFailure]:
        """Newest first."""
        return super().get_queryset(request).order_by("-at")


PREVIEW = 80
"""How much of a comment's text the feedback list shows."""


@admin.register(Feedback, site=site)
class FeedbackAdmin(Recorded):
    """Comments from the Feedback button: read them, mark them read or done."""

    list_display = ("created", "user", "kind", "status", "project", "page", "start")
    list_filter = ("status", "kind", "project")
    search_fields = ("text", "user__username")
    fields = ("created", "user", "kind", "project", "page", "text", "status")
    readonly_fields = ("created", "user", "kind", "project", "page", "text")

    @admin.display(description="text")
    def start(self, obj: Feedback) -> str:
        """The start of the text."""
        return obj.text if len(obj.text) <= PREVIEW else obj.text[:PREVIEW].rstrip() + "…"

    def get_queryset(self, request: HttpRequest) -> QuerySet[Feedback]:
        """Newest first, with the sender."""
        return super().get_queryset(request).select_related("user").order_by("-created", "-id")

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Feedback comes from the web UI only."""
        return False
