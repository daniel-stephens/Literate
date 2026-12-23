"""Run the Django server for the browser tests (`make e2e`, web/playwright.config.ts).

Starts what production runs, on the fake runtime playing ``web/e2e/script.json``:

- a new Postgres database for this run (on ``DATABASE_URL``'s server, else the ``db`` service of
  compose.dev.yaml through ``scripts/dev-db.sh``), migrated, so runs never see each other's reviews;
- a Celery worker on Redis (``REDIS_URL``, else ``scripts/dev-redis.sh``), on a queue of this run
  (``LITERATE_CELERY_QUEUE``), so it never takes another server's jobs (and empties none);
- the ASGI server (uvicorn, two processes) on ``--port``, serving ``/api``;
- a user the journeys log in as (``LITERATE_E2E_USER``, ``LITERATE_E2E_PASSWORD``: H12-1), made with
  ``adduser`` (defaults :data:`E2E_USER` and :data:`E2E_PASSWORD`, test-only, never a real account),
  and a second person with the same password (``LITERATE_E2E_SECOND_USER``, default
  :data:`E2E_SECOND_USER`), who settles the systematic journey's disagreements (H12-3).

No LLM key and no database key reaches the server, and searching is off. On SIGTERM or SIGINT
(Playwright's ``gracefulShutdown``) it stops both processes and drops the database, unless
``LITERATE_E2E_KEEP_DB=1`` keeps it for reading after a failed run. Messages go to stderr.

    .venv/bin/python scripts/e2e_server.py --port 18765 --files /tmp/literate-e2e-x/files
"""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path
from types import FrameType
from urllib.parse import urlsplit, urlunsplit

import psycopg

ROOT = Path(__file__).resolve().parents[1]
BIN = Path(sys.executable).parent
E2E_USER = "dana"
E2E_SECOND_USER = "lee"
E2E_PASSWORD = "e2e-journeys-only-password"
"""The browser tests' account (web/playwright.config.ts passes the same)."""
KEYS = ("OPENALEX_EMAIL",)
"""Settings that are keys without the ``_API_KEY`` ending."""


def say(message: str) -> None:
    """A line on stderr, which Playwright shows with the server's output."""
    sys.stderr.write(f"e2e-server: {message}\n")
    sys.stderr.flush()


def service_url(variable: str, script: str) -> str:
    """``variable`` from the environment, else what ``scripts/<script>`` prints (it starts the
    compose.dev.yaml service)."""
    if os.environ.get(variable, "").strip():
        return os.environ[variable].strip()
    found = subprocess.run([str(ROOT / "scripts" / script)], check=True, capture_output=True)
    return found.stdout.decode().strip()


def with_path(url: str, path: str) -> str:
    """``url`` with its path (the database name) replaced by ``path``."""
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, "/" + path, parts.query, parts.fragment))


def server_env(database_url: str, redis_url: str, files: Path, queue: str) -> dict[str, str]:
    """The servers' environment: the caller's, without keys, on the fake runtime."""
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.endswith("_API_KEY") and name not in KEYS
    }
    env.update(
        LITERATE_ENV="dev",
        DJANGO_SETTINGS_MODULE="literate_server.settings",
        DATABASE_URL=database_url,
        REDIS_URL=redis_url,
        LITERATE_CELERY_QUEUE=queue,
        LITERATE_FILES_DIR=str(files),
        LITERATE_RUNTIME="fake",
        LITERATE_FAKE_SCRIPT=str(ROOT / "web" / "e2e" / "script.json"),
        LITERATE_SEARCH="off",
        LITERATE_AUTO_APPROVE="",
    )
    return env


def main() -> int:
    """Start the servers and wait until told to stop; the exit code of a server that stops first."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--files", type=Path, required=True, help="the file volume of this run")
    args = parser.parse_args()

    admin_url = service_url("DATABASE_URL", "dev-db.sh")
    redis_url = service_url("REDIS_URL", "dev-redis.sh")
    name = f"literate_e2e_{uuid.uuid4().hex[:12]}"  # the database and the queue of this run
    env = server_env(with_path(admin_url, name), redis_url, args.files, name)
    args.files.mkdir(parents=True, exist_ok=True)

    children: list[subprocess.Popen[bytes]] = []
    created = False

    def interrupted(signum: int, frame: FrameType | None) -> None:
        raise SystemExit(0)  # the finally below stops the servers and drops the database

    def stop() -> None:
        for signum in (signal.SIGTERM, signal.SIGINT):  # a second signal must not cut this short
            signal.signal(signum, signal.SIG_IGN)
        for child in children:
            if child.poll() is None:
                child.terminate()
        for child in children:
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
        children.clear()
        if not created:
            return
        if os.environ.get("LITERATE_E2E_KEEP_DB") == "1":
            say(f"kept database {name}")
        else:
            with psycopg.connect(admin_url, autocommit=True) as conn:
                conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
            say(f"dropped database {name}")

    signal.signal(signal.SIGTERM, interrupted)  # before the database exists, so it is never left
    signal.signal(signal.SIGINT, interrupted)
    code = 1
    try:
        with psycopg.connect(admin_url, autocommit=True) as conn:
            created = True  # DROP … IF EXISTS is harmless if CREATE did not finish
            conn.execute(f'CREATE DATABASE "{name}"')
        say(f"database {name}")
        python = str(BIN / "python")
        subprocess.run([python, "-m", "literate_server", "migrate", "-v", "0"], env=env, check=True)
        user = os.environ.get("LITERATE_E2E_USER") or E2E_USER
        password = os.environ.get("LITERATE_E2E_PASSWORD") or E2E_PASSWORD
        second = os.environ.get("LITERATE_E2E_SECOND_USER") or E2E_SECOND_USER
        for account in (user, second):
            subprocess.run(
                [python, "-m", "literate_server", "adduser", account, "--password-stdin"],
                env=env,
                input=f"{password}\n".encode(),
                check=True,
                stdout=subprocess.DEVNULL,
            )
        celery = [str(BIN / "celery"), "-A", "literate_server.celery"]
        children.append(
            subprocess.Popen([*celery, "worker", "--loglevel=WARNING", "--concurrency=2"], env=env)
        )
        children.append(
            subprocess.Popen(
                [
                    str(BIN / "uvicorn"),
                    "literate_server.asgi:application",
                    "--host=127.0.0.1",
                    f"--port={args.port}",
                    "--workers=2",
                    "--log-level=warning",
                ],
                env=env,
            )
        )
        while all(child.poll() is None for child in children):
            time.sleep(0.5)
        stopped = next(child for child in children if child.poll() is not None)
        code = stopped.returncode or 1
        say(f"{Path(str(stopped.args[0])).name} stopped with exit code {stopped.returncode}")
    finally:
        stop()
    return code


if __name__ == "__main__":
    sys.exit(main())
