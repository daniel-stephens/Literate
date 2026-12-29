"""Settings come only from the environment and refuse to start without what they need
(SPEC §3.10)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from literate_server.config import DEV_SECRET_KEY, ConfigError, load

DB = "postgres://u:p@db:5432/literate"
PROD = {
    "LITERATE_ENV": "production",
    "DATABASE_URL": DB,
    "REDIS_URL": "redis://redis:6379/0",
    "DJANGO_SECRET_KEY": "k" * 10 + "9f3c1a7e2b8d4f6a0c5e9b1d7a3f8c2e6b4d0a9f1c7e3b5d",
    "DJANGO_ALLOWED_HOSTS": "app.example.org, staging.example.org",
}
ROOT = Path(__file__).resolve().parents[2]


def test_dev_defaults_turn_debug_on() -> None:
    config = load({"DATABASE_URL": DB})
    assert config.env == "dev" and config.debug is True
    assert config.secret_key == DEV_SECRET_KEY
    assert "localhost" in config.allowed_hosts


def test_production_reads_every_setting() -> None:
    config = load({**PROD, "LITERATE_FILES_DIR": "/data/files"})
    assert config.debug is False
    assert config.allowed_hosts == ("app.example.org", "staging.example.org")
    assert str(config.files_dir) == "/data/files"
    assert config.redis_url == "redis://redis:6379/0"


@pytest.mark.parametrize("env", ["staging", "production"])
def test_a_missing_secret_stops_the_start_outside_dev(env: str) -> None:
    environ = {**PROD, "LITERATE_ENV": env}
    del environ["DJANGO_SECRET_KEY"]
    with pytest.raises(ConfigError, match="DJANGO_SECRET_KEY is not set"):
        load(environ)


def test_the_dev_secret_is_refused_outside_dev() -> None:
    with pytest.raises(ConfigError, match="dev key"):
        load({**PROD, "DJANGO_SECRET_KEY": DEV_SECRET_KEY})


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"DATABASE_URL": ""}, "DATABASE_URL is not set"),
        ({"DATABASE_URL": "mysql://x/y"}, "DATABASE_URL must be a URL"),
        ({"REDIS_URL": ""}, "REDIS_URL is not set"),
        ({"REDIS_URL": "http://redis"}, "REDIS_URL must be a URL"),
        ({"DJANGO_ALLOWED_HOSTS": " , "}, "DJANGO_ALLOWED_HOSTS is not set"),
        ({"LITERATE_ENV": "prod"}, "LITERATE_ENV must be one of"),
    ],
)
def test_a_missing_or_malformed_setting_names_itself(change: dict[str, str], message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        load({**PROD, **change})


def _manage(environ: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    keep = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "SYSTEMROOT")}
    return subprocess.run(
        [sys.executable, str(ROOT / "manage.py"), *args],
        env={**keep, **environ},
        capture_output=True,
        text=True,
        check=False,
    )


def test_production_settings_refuse_to_start_without_the_secret() -> None:
    environ = dict(PROD)
    del environ["DJANGO_SECRET_KEY"]
    result = _manage(environ, "check")
    assert result.returncode != 0
    assert "The server cannot start: DJANGO_SECRET_KEY is not set" in result.stderr


def test_check_deploy_passes_with_production_settings() -> None:
    result = _manage(PROD, "check", "--deploy", "--fail-level", "WARNING")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "no issues" in result.stdout


def test_the_job_queue_defaults_to_celery_and_can_be_named() -> None:
    assert load({"DATABASE_URL": DB}).celery_queue == "celery"
    named = load({"DATABASE_URL": DB, "LITERATE_CELERY_QUEUE": " literate_e2e_1 "})
    assert named.celery_queue == "literate_e2e_1"


def test_csrf_trusted_origins_are_read_and_default_to_none() -> None:
    assert load(PROD).csrf_trusted_origins == ()
    config = load(
        {**PROD, "DJANGO_CSRF_TRUSTED_ORIGINS": " https://app.example.org, http://localhost:5173 "}
    )
    assert config.csrf_trusted_origins == ("https://app.example.org", "http://localhost:5173")


@pytest.mark.parametrize(
    "origin",
    [
        "app.example.org",  # no scheme
        "ftp://app.example.org",
        "https://app.example.org/",  # Django compares the Origin exactly: never matches
        "https://app.example.org/app",
        "https://",
    ],
)
def test_a_malformed_csrf_trusted_origin_stops_the_start(origin: str) -> None:
    with pytest.raises(ConfigError, match="DJANGO_CSRF_TRUSTED_ORIGINS must list origins"):
        load({**PROD, "DJANGO_CSRF_TRUSTED_ORIGINS": f"https://ok.example.org,{origin}"})


def test_the_log_in_limits_have_defaults_and_read_the_environment() -> None:
    default = load({"DATABASE_URL": DB})
    assert (default.login_max_failures, default.login_max_failures_per_address) == (5, 20)
    assert default.login_max_failures_per_username == 20
    assert (default.login_window_seconds, default.trusted_proxy) == (900, False)
    config = load(
        {
            "DATABASE_URL": DB,
            "LITERATE_LOGIN_MAX_FAILURES": "3",
            "LITERATE_LOGIN_MAX_FAILURES_PER_USERNAME": "9",
            "LITERATE_LOGIN_MAX_FAILURES_PER_ADDRESS": "50",
            "LITERATE_LOGIN_WINDOW_SECONDS": "60",
            "LITERATE_TRUSTED_PROXY": "1",
        }
    )
    assert (config.login_max_failures, config.login_max_failures_per_address) == (3, 50)
    assert config.login_max_failures_per_username == 9
    assert (config.login_window_seconds, config.trusted_proxy) == (60, True)


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        ("LITERATE_LOGIN_MAX_FAILURES", "0", "at least 1"),
        ("LITERATE_LOGIN_WINDOW_SECONDS", "15m", "whole number"),
        ("LITERATE_TRUSTED_PROXY", "caddy", "1 or 0"),
    ],
)
def test_a_malformed_log_in_limit_stops_the_start(name: str, value: str, message: str) -> None:
    with pytest.raises(ConfigError, match=f"{name} must be.*{message}"):
        load({"DATABASE_URL": DB, name: value})


def test_activity_days_default_to_a_year_and_must_be_positive() -> None:
    assert load({"DATABASE_URL": DB}).activity_days == 365
    assert load({"DATABASE_URL": DB, "LITERATE_ACTIVITY_DAYS": "30"}).activity_days == 30
    with pytest.raises(ConfigError, match="LITERATE_ACTIVITY_DAYS must be a whole number"):
        load({"DATABASE_URL": DB, "LITERATE_ACTIVITY_DAYS": "0"})


def test_the_server_never_logs_request_urls_at_info() -> None:
    """Review of #979, R1-1: the server's own logging config keeps the HTTP clients at WARNING."""
    from django.conf import settings

    assert {name: settings.LOGGING["loggers"][name]["level"] for name in ("httpx", "httpx2")} == {
        "httpx": "WARNING",
        "httpx2": "WARNING",
    }


SES = {
    "EMAIL_HOST": "email-smtp.us-east-1.amazonaws.com",
    "EMAIL_HOST_USER": "AKIAEXAMPLE",
    "EMAIL_HOST_PASSWORD": "smtp-password-not-for-logs",
    "DEFAULT_FROM_EMAIL": "Literate <literate@example.org>",
}


def test_feedback_email_reads_the_addresses_and_the_smtp_server() -> None:
    """#989: the recipients and the sender are separate settings; port 587 and TLS by default."""
    config = load({**PROD, **SES, "LITERATE_FEEDBACK_EMAIL": " admin@example.org, b@example.org "})
    assert config.feedback_email == ("admin@example.org", "b@example.org")
    assert config.email is not None
    assert (config.email.host, config.email.port, config.email.use_tls) == (
        "email-smtp.us-east-1.amazonaws.com",
        587,
        True,
    )
    assert config.email.default_from == "Literate <literate@example.org>"
    assert "smtp-password-not-for-logs" not in repr(config)  # never printed with the config
    plain = load({**PROD, **SES, "EMAIL_PORT": "2587", "EMAIL_USE_TLS": "0"})
    assert plain.email is not None and (plain.email.port, plain.email.use_tls) == (2587, False)
    assert plain.feedback_email == ()  # unset: no feedback email, as before


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"LITERATE_FEEDBACK_EMAIL": "admin"}, "must list email addresses"),
        ({"LITERATE_FEEDBACK_EMAIL": "a@example.org; b@example.org"}, "must list email addresses"),
        ({"LITERATE_FEEDBACK_EMAIL": "a@example.org", "EMAIL_HOST": ""}, "EMAIL_HOST and"),
        ({"LITERATE_FEEDBACK_EMAIL": "a@example.org", "DEFAULT_FROM_EMAIL": ""}, "EMAIL_HOST and"),
        ({"DEFAULT_FROM_EMAIL": "literate"}, "DEFAULT_FROM_EMAIL must be an email address"),
        ({"EMAIL_PORT": "smtp"}, "EMAIL_PORT must be a whole number"),
    ],
)
def test_bad_feedback_email_settings_stop_the_start(change: dict[str, str], says: str) -> None:
    with pytest.raises(ConfigError, match=says):
        load({**PROD, **SES, **change})


def test_dev_may_list_feedback_addresses_without_a_mail_server() -> None:
    config = load({"DATABASE_URL": DB, "LITERATE_FEEDBACK_EMAIL": "me@example.org"})
    assert config.feedback_email == ("me@example.org",) and config.email is None
