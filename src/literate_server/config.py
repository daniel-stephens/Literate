"""The server's settings, read only from the environment (SPEC §3.10).

``load`` is a pure function of the environment so the rules can be tested without starting Django:
a missing or malformed setting raises ``ConfigError`` with a plain message naming the variable.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from literate.runtime.select import server_models_enabled

ENVIRONMENTS = ("dev", "staging", "production")
# Used only when LITERATE_ENV=dev and DJANGO_SECRET_KEY is unset; never valid elsewhere.
DEV_SECRET_KEY = "dev-only-insecure-key-never-used-outside-dev"
DEV_ALLOWED_HOSTS = ("localhost", "127.0.0.1", "[::1]")
DEFAULT_FILES_DIR = "/var/lib/literate/files"
DEFAULT_WEB_DIR = Path(__file__).resolve().parents[2] / "web" / "dist"
"""The checkout's built web UI (``npm run build`` in ``web/``); the image sets
``LITERATE_WEB_DIR``."""


class ConfigError(Exception):
    """A required setting is missing or malformed; the message says which and how to fix it."""


@dataclass(frozen=True)
class ServerConfig:
    """Everything the Django settings module needs, validated."""

    env: str
    debug: bool
    secret_key: str
    database_url: str
    redis_url: str
    allowed_hosts: tuple[str, ...]
    files_dir: Path
    web_dir: Path
    celery_queue: str
    csrf_trusted_origins: tuple[str, ...] = ()
    login_max_failures: int = 5
    login_max_failures_per_username: int = 20
    login_max_failures_per_address: int = 20
    login_window_seconds: int = 900
    trusted_proxy: bool = False
    activity_days: int = 365
    feedback_email: tuple[str, ...] = ()
    """Who each feedback note is emailed to (``LITERATE_FEEDBACK_EMAIL``, #989); none: no email."""
    email: EmailConfig | None = None
    """The SMTP server the emails go through; ``None`` when ``EMAIL_HOST`` is unset."""


@dataclass(frozen=True)
class EmailConfig:
    """Django's SMTP settings (#989): ``EMAIL_HOST``, ``EMAIL_PORT`` (default 587),
    ``EMAIL_HOST_USER``, ``EMAIL_HOST_PASSWORD``, ``EMAIL_USE_TLS`` (default on) and
    ``DEFAULT_FROM_EMAIL``, the sender."""

    host: str
    port: int
    user: str
    password: str = field(repr=False)
    use_tls: bool
    default_from: str


ADDRESS = re.compile(r"[^@\s,<>]+@[^@\s,<>]+\.[^@\s,<>]+")
"""One plain email address (``name@host.tld``), no display name."""


def _addresses(environ: Mapping[str, str], name: str) -> tuple[str, ...]:
    found = tuple(a.strip() for a in environ.get(name, "").split(",") if a.strip())
    for address in found:
        if not ADDRESS.fullmatch(address):
            raise ConfigError(
                f"{name} must list email addresses such as admin@example.org, comma-separated,"
                f" not {address!r}"
            )
    return found


def _email(environ: Mapping[str, str], feedback: tuple[str, ...], dev: bool) -> EmailConfig | None:
    host = environ.get("EMAIL_HOST", "").strip()
    sender = environ.get("DEFAULT_FROM_EMAIL", "").strip()
    if feedback and not dev and not (host and sender):
        raise ConfigError(
            "LITERATE_FEEDBACK_EMAIL is set, so EMAIL_HOST and DEFAULT_FROM_EMAIL are needed to"
            " send the emails (see docs/DEPLOY.md)"
        )
    if not host:
        return None
    if sender and not ADDRESS.fullmatch(sender.rsplit("<", 1)[-1].rstrip(">").strip()):
        raise ConfigError(f"DEFAULT_FROM_EMAIL must be an email address, not {sender!r}")
    tls = environ.get("EMAIL_USE_TLS", "").strip()
    return EmailConfig(
        host=host,
        port=_positive(environ, "EMAIL_PORT", 587),
        user=environ.get("EMAIL_HOST_USER", "").strip(),
        password=environ.get("EMAIL_HOST_PASSWORD", ""),
        use_tls=True if not tls else _flag(environ, "EMAIL_USE_TLS"),
        default_from=sender,
    )


TRUE = ("1", "true", "yes", "on")
FALSE = ("", "0", "false", "no", "off")


def _positive(environ: Mapping[str, str], name: str, default: int) -> int:
    value = environ.get(name, "").strip()
    if not value:
        return default
    if not value.isdigit() or int(value) < 1:
        raise ConfigError(f"{name} must be a whole number of at least 1, not {value!r}")
    return int(value)


def _flag(environ: Mapping[str, str], name: str) -> bool:
    value = environ.get(name, "").strip().lower()
    if value not in TRUE + FALSE:
        raise ConfigError(f"{name} must be 1 or 0 (true or false), not {value!r}")
    return value in TRUE


def _required(environ: Mapping[str, str], name: str, why: str) -> str:
    value = environ.get(name, "").strip()
    if not value:
        raise ConfigError(f"{name} is not set: {why}")
    return value


def _url(value: str, name: str, schemes: tuple[str, ...]) -> str:
    parts = urlsplit(value)
    if parts.scheme not in schemes or not parts.hostname:
        raise ConfigError(
            f"{name} must be a URL starting with {' or '.join(s + '://' for s in schemes)}"
            " and naming a host"
        )
    return value


def load(environ: Mapping[str, str]) -> ServerConfig:
    """Read and validate the server's settings from ``environ``.

    ``DEBUG`` is on only in ``dev``; ``DJANGO_SECRET_KEY`` and ``DJANGO_ALLOWED_HOSTS`` are required
    outside ``dev``; ``DATABASE_URL`` is always required; ``REDIS_URL`` is validated when given and
    required outside ``dev`` (it is not used until H10-5). ``LITERATE_WEB_DIR`` is the built web UI
    the server serves (default :data:`DEFAULT_WEB_DIR`). ``LITERATE_CELERY_QUEUE`` names the queue
    the jobs are sent to and the worker takes them from (default ``celery``; the browser tests use
    one per run). ``DJANGO_CSRF_TRUSTED_ORIGINS`` lists the origins (``https://host``,
    comma-separated) a logged-in browser may send writes from besides the server's own address
    (H12-1); behind Caddy the server's own address already matches, so it is needed only when the
    browser's origin differs from the ``Host`` the server sees.

    Feedback email (#989): ``LITERATE_FEEDBACK_EMAIL`` lists who each feedback note is emailed to;
    outside ``dev`` it needs ``EMAIL_HOST`` and ``DEFAULT_FROM_EMAIL`` (:class:`EmailConfig`).

    Log-in limits (H12-4, :mod:`literate_server.ratelimit`): ``LITERATE_LOGIN_MAX_FAILURES``
    wrong passwords per username and client address (default 5),
    ``LITERATE_LOGIN_MAX_FAILURES_PER_USERNAME`` per username across every address (default 20)
    and ``LITERATE_LOGIN_MAX_FAILURES_PER_ADDRESS`` per client address (default 20) within
    ``LITERATE_LOGIN_WINDOW_SECONDS`` (default 900).
    ``LITERATE_TRUSTED_PROXY=1`` takes the client address from the first hop of
    ``X-Forwarded-For``; set it only when a proxy (Caddy) sets that header and nothing else can
    reach the server.

    ``LITERATE_ACTIVITY_DAYS`` (default 365) is how many days a row of who did what is kept
    (H12-4b, ``pruneactivity``).
    """
    env = environ.get("LITERATE_ENV", "dev").strip() or "dev"
    if env not in ENVIRONMENTS:
        raise ConfigError(f"LITERATE_ENV must be one of {', '.join(ENVIRONMENTS)}, not {env!r}")
    dev = env == "dev"

    database_url = _url(
        _required(environ, "DATABASE_URL", "set it to the Postgres database, postgres://…"),
        "DATABASE_URL",
        ("postgres", "postgresql"),
    )
    redis_url = environ.get("REDIS_URL", "").strip()
    if redis_url:
        _url(redis_url, "REDIS_URL", ("redis", "rediss"))
    elif not dev:
        raise ConfigError(f"REDIS_URL is not set: it is required when LITERATE_ENV={env}")

    if dev:
        secret_key = environ.get("DJANGO_SECRET_KEY", "").strip() or DEV_SECRET_KEY
    else:
        secret_key = _required(
            environ, "DJANGO_SECRET_KEY", f"it is required when LITERATE_ENV={env}"
        )
        if secret_key == DEV_SECRET_KEY:
            raise ConfigError(f"DJANGO_SECRET_KEY is the dev key: set a real one for {env}")

    hosts_raw = environ.get("DJANGO_ALLOWED_HOSTS", "").strip()
    hosts = tuple(h.strip() for h in hosts_raw.split(",") if h.strip())
    if not hosts:
        if not dev:
            raise ConfigError(
                f"DJANGO_ALLOWED_HOSTS is not set: list the server's host names, comma-separated,"
                f" when LITERATE_ENV={env}"
            )
        hosts = DEV_ALLOWED_HOSTS

    files_dir = Path(environ.get("LITERATE_FILES_DIR", "").strip() or DEFAULT_FILES_DIR)
    web_dir = Path(environ.get("LITERATE_WEB_DIR", "").strip() or DEFAULT_WEB_DIR)
    celery_queue = environ.get("LITERATE_CELERY_QUEUE", "").strip() or "celery"
    origins_raw = environ.get("DJANGO_CSRF_TRUSTED_ORIGINS", "")
    origins = tuple(o.strip() for o in origins_raw.split(",") if o.strip())
    for origin in origins:  # Django compares the Origin header exactly: scheme://host[:port]
        parts = urlsplit(origin)
        if (
            parts.scheme not in ("http", "https")
            or not parts.netloc
            or parts.path
            or parts.query
            or parts.fragment
            or "@" in parts.netloc
        ):
            raise ConfigError(
                "DJANGO_CSRF_TRUSTED_ORIGINS must list origins such as https://app.example.org"
                " (scheme://host[:port], no path or trailing slash), comma-separated,"
                f" not {origin!r}"
            )
    feedback_email = _addresses(environ, "LITERATE_FEEDBACK_EMAIL")
    email = _email(environ, feedback_email, dev)
    try:  # read again by each run (literate.runtime.select); a bad value stops the start here
        server_models_enabled(environ)
    except ValueError as exc:
        raise ConfigError(str(exc)) from None
    return ServerConfig(
        env=env,
        debug=dev,
        secret_key=secret_key,
        database_url=database_url,
        redis_url=redis_url,
        allowed_hosts=hosts,
        files_dir=files_dir,
        web_dir=web_dir,
        celery_queue=celery_queue,
        csrf_trusted_origins=origins,
        login_max_failures=_positive(environ, "LITERATE_LOGIN_MAX_FAILURES", 5),
        login_max_failures_per_username=_positive(
            environ, "LITERATE_LOGIN_MAX_FAILURES_PER_USERNAME", 20
        ),
        login_max_failures_per_address=_positive(
            environ, "LITERATE_LOGIN_MAX_FAILURES_PER_ADDRESS", 20
        ),
        login_window_seconds=_positive(environ, "LITERATE_LOGIN_WINDOW_SECONDS", 900),
        trusted_proxy=_flag(environ, "LITERATE_TRUSTED_PROXY"),
        activity_days=_positive(environ, "LITERATE_ACTIVITY_DAYS", 365),
        feedback_email=feedback_email,
        email=email,
    )
