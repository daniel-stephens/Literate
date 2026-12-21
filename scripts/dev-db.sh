#!/bin/sh
# Start the `db` service of compose.dev.yaml, wait until it is healthy, and print its DATABASE_URL.
# `make test` uses it when DATABASE_URL is not set (AGENTS.md §3). Messages go to stderr.
set -eu
cd "$(dirname "$0")/.."
compose="docker compose -f compose.dev.yaml"
if ! command -v docker >/dev/null 2>&1 || ! docker info >/dev/null 2>&1; then
  echo "The server's tests need Postgres: start Docker (make check then starts the db service of" >&2
  echo "compose.dev.yaml itself), or set DATABASE_URL to a Postgres database you can create databases in." >&2
  exit 1
fi
$compose up -d --wait --quiet-pull db >&2
port=$($compose port db 5432 | sed 's/.*://')
if [ -z "$port" ]; then
  echo "The db service of compose.dev.yaml is running but publishes no port." >&2
  exit 1
fi
echo "postgres://literate:literate@127.0.0.1:$port/literate"
