"""Django settings, read only from the environment through ``config.load`` (SPEC §3.10).

A missing or malformed setting stops the start with a plain message naming the variable.
"""

from __future__ import annotations

import os
from typing import Any

import dj_database_url
from django.core.exceptions import ImproperlyConfigured

from literate.api.gather import MAX_EXPORT_BASE64
from literate_server.config import ConfigError, load

try:
    CONFIG = load(os.environ)
except ConfigError as exc:
    raise ImproperlyConfigured(f"The server cannot start: {exc}") from None

LITERATE_ENV = CONFIG.env
DEBUG = CONFIG.debug
SECRET_KEY = CONFIG.secret_key
ALLOWED_HOSTS = list(CONFIG.allowed_hosts)
REDIS_URL = CONFIG.redis_url
LITERATE_FILES_DIR = CONFIG.files_dir
LITERATE_WEB_DIR = CONFIG.web_dir  # the built web UI, served beside /api (literate_server.web)
LITERATE_FEEDBACK_EMAIL = CONFIG.feedback_email  # who feedback notes are emailed to (#989)
if CONFIG.email is not None:  # Django's SMTP backend; Amazon SES SMTP on the server
    EMAIL_HOST = CONFIG.email.host
    EMAIL_PORT = CONFIG.email.port
    EMAIL_HOST_USER = CONFIG.email.user
    EMAIL_HOST_PASSWORD = CONFIG.email.password
    EMAIL_USE_TLS = CONFIG.email.use_tls
    if CONFIG.email.default_from:
        DEFAULT_FROM_EMAIL = CONFIG.email.default_from
EMAIL_TIMEOUT = 30  # seconds: a stuck SMTP server must not hold a worker for long

INSTALLED_APPS = [
    "django.contrib.admin.apps.SimpleAdminConfig",  # /admin (H12-5a, literate_server.admin)
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "literate_server.store",
    "literate_server.accounts",  # `adduser` (H12-1), log-in failures (H12-4a)
    "literate_server.activity",  # who did what (H12-4b)
    "literate_server.feedback",  # the Feedback button (H12-5b)
    "literate_server.connections",  # a person's own model connections (H13-6a)
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",  # the admin's CSS and scripts under /static
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "literate_server.activity.record.RecordWrites",  # every write under /api (H12-4b)
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "literate_server.middleware.JsonErrors",  # 404 and 405 under /api as {"detail"}
]

# The admin page (H12-5a): Django's templates, and its static files served by WhiteNoise straight
# from the installed apps (no collectstatic step, DEBUG on or off). The web UI's own files are
# served by literate_server.web; /static is kept out of its catch-all (urls.py).
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ]
        },
    }
]
STATIC_URL = "/static/"
WHITENOISE_USE_FINDERS = True
WHITENOISE_AUTOREFRESH = False

# The largest JSON body a route takes is an import: its export as base64 (MAX_EXPORT_BASE64, about
# 27 MB for a 20 MB file) plus 1 MiB for the other fields. Django's default (2.5 MB) would refuse an
# export of about 1.9 MB; over this limit the API answers 422 (literate_server.api). Raw uploads
# (PDFs, attachments) are read from the stream under their own caps and never reach this limit.
DATA_UPLOAD_MAX_MEMORY_SIZE = MAX_EXPORT_BASE64 + 1024 * 1024

# Logins (H12-1, literate_server.auth): Django's users and database sessions. The session cookie is
# HttpOnly and SameSite=Lax (Django's defaults, stated here), Secure outside dev (below). The CSRF
# cookie is readable by the web UI, which sends it back as X-CSRFToken on every write. The server's
# own address is always a trusted origin; DJANGO_CSRF_TRUSTED_ORIGINS adds others.
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_AGE = 14 * 24 * 3600  # two weeks, renewed by logging in again
CSRF_COOKIE_SAMESITE = "Lax"
CSRF_TRUSTED_ORIGINS = list(CONFIG.csrf_trusted_origins)
# Log-in limits (H12-4a, literate_server.ratelimit): failures per username and client address,
# per username across addresses and per client address, within a window, counted in Postgres so
# every web process sees them.
LITERATE_LOGIN_MAX_FAILURES = CONFIG.login_max_failures
LITERATE_LOGIN_MAX_FAILURES_PER_USERNAME = CONFIG.login_max_failures_per_username
LITERATE_LOGIN_MAX_FAILURES_PER_ADDRESS = CONFIG.login_max_failures_per_address
LITERATE_LOGIN_WINDOW_SECONDS = CONFIG.login_window_seconds
LITERATE_TRUSTED_PROXY = CONFIG.trusted_proxy
# Who did what (H12-4b, literate_server.activity): rows older than this many days are deleted by
# `python -m literate_server pruneactivity`.
LITERATE_ACTIVITY_DAYS = CONFIG.activity_days
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 12},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

ROOT_URLCONF = "literate_server.urls"
ASGI_APPLICATION = "literate_server.asgi.application"
WSGI_APPLICATION = "literate_server.wsgi.application"

_database: dict[str, Any] = dict(dj_database_url.parse(CONFIG.database_url, conn_max_age=0))
_database.setdefault("OPTIONS", {})["connect_timeout"] = 5
DATABASES = {"default": _database}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Celery (literate_server.celery): jobs are sent to the worker through Redis. Without REDIS_URL (a
# laptop without the compose stack, or the tests, which run an in-process worker) the broker is in
# memory and only a worker in the same process sees the jobs. A job's state is in Postgres (`jobs`),
# so nothing is stored in a result backend. One job at a time per worker process, taken when it
# starts (a job cut off by a stopped worker is failed when the worker starts again,
# literate_server.jobs.recover).
CELERY_BROKER_URL = REDIS_URL or "memory://"
CELERY_TASK_IGNORE_RESULT = True
CELERY_TASK_DEFAULT_QUEUE = CONFIG.celery_queue  # the worker takes jobs from the same queue
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
CELERY_WORKER_HIJACK_ROOT_LOGGER = False
# a pool process looks for lost jobs as it starts (literate_server.jobs.reap_lost): give it longer
# than the database's connect timeout before Celery kills it (default 4 s)
CELERY_WORKER_PROC_ALIVE_TIMEOUT = 15

USE_TZ = True
TIME_ZONE = "UTC"
LANGUAGE_CODE = "en"

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"stderr": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["stderr"], "level": "INFO"},
    # request URLs may hold a model address's token: never at INFO (literate.QUIET_LOGGERS)
    "loggers": {name: {"level": "WARNING"} for name in ("httpx", "httpx2")},
}

if not DEBUG:
    # Caddy terminates HTTPS in front of the server (SPEC §3.10) and sets X-Forwarded-Proto.
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_SSL_REDIRECT = True
    SECURE_REDIRECT_EXEMPT = [r"^api/health$"]  # the container's own health probe speaks HTTP
    SECURE_HSTS_SECONDS = 31_536_000
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
