#!/bin/sh
# Start the `redis` service of compose.dev.yaml, wait until it is healthy, and print its REDIS_URL.
# `make server` uses it when REDIS_URL is not set: the server sends its jobs to a Celery worker
# through Redis (SPEC §3.10). Messages go to stderr.
set -eu
cd "$(dirname "$0")/.."
compose="docker compose -f compose.dev.yaml"
if ! command -v docker >/dev/null 2>&1 || ! docker info >/dev/null 2>&1; then
  echo "The server's jobs need Redis: start Docker, or set REDIS_URL to a Redis server." >&2
  exit 1
fi
$compose up -d --wait --quiet-pull redis >&2
port=$($compose port redis 6379 | sed 's/.*://')
if [ -z "$port" ]; then
  echo "The redis service of compose.dev.yaml is running but publishes no port." >&2
  exit 1
fi
echo "redis://127.0.0.1:$port/0"
