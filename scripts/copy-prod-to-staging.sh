#!/usr/bin/env bash
# Copy production's Postgres database and file volume into staging (H11-2).
#
# Production is only read (two `exec` calls) and stays up. Staging keeps its own
# DJANGO_SECRET_KEY, DJANGO_ALLOWED_HOSTS, Redis and API keys. Jobs that were queued in production
# when it was dumped are marked failed in staging, so staging's worker does not run them with
# staging's keys; jobs that were running are failed by the worker when it starts (H10-5b).
# The script refuses a staging target that is in fact a production stack.
#
# Usage:
#   scripts/copy-prod-to-staging.sh --yes-overwrite-staging
#                                   [--prod-compose compose.prod.yaml] [--prod-env .env.prod]
#                                   [--staging-compose compose.staging.yaml] [--staging-env .env.staging]
set -euo pipefail
umask 077

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROD_COMPOSE="compose.prod.yaml"
PROD_ENV=".env.prod"
STAGING_COMPOSE="compose.staging.yaml"
STAGING_ENV=".env.staging"
CONFIRMED=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --yes-overwrite-staging) CONFIRMED=1; shift ;;
    --prod-compose) PROD_COMPOSE="${2:?missing value for --prod-compose}"; shift 2 ;;
    --prod-env) PROD_ENV="${2:?missing value for --prod-env}"; shift 2 ;;
    --staging-compose) STAGING_COMPOSE="${2:?missing value for --staging-compose}"; shift 2 ;;
    --staging-env) STAGING_ENV="${2:?missing value for --staging-env}"; shift 2 ;;
    -h|--help) sed -n '2,13p' "$0" | sed -E 's/^# ?//'; exit 0 ;;
    *) echo "error: unknown option: $1" >&2; exit 2 ;;
  esac
done

if [[ "$CONFIRMED" -ne 1 ]]; then
  echo "error: pass --yes-overwrite-staging to replace staging data with a copy of production" >&2
  exit 2
fi

# restore.sh would refuse too, but only after production has been dumped: say so at once.
TARGET="$(docker compose -f "$STAGING_COMPOSE" --env-file "$STAGING_ENV" config)" || {
  echo "error: docker compose could not read $STAGING_COMPOSE with $STAGING_ENV" >&2
  exit 1
}
if grep -Eq '^name: "?literate-prod"?$|LITERATE_ENV: "?production"?$' <<< "$TARGET"; then
  echo "error: $STAGING_COMPOSE with $STAGING_ENV is a production stack; this script only writes to staging" >&2
  exit 2
fi

WORKDIR="$(mktemp -d)"
trap 'rm -rf "$WORKDIR"' EXIT

"${SCRIPT_DIR}/backup.sh" \
  --env prod \
  --compose "$PROD_COMPOSE" \
  --env-file "$PROD_ENV" \
  --local-dir "$WORKDIR" >/dev/null

"${SCRIPT_DIR}/restore.sh" \
  --env staging \
  --compose "$STAGING_COMPOSE" \
  --env-file "$STAGING_ENV" \
  --fail-queued-jobs \
  --from "$WORKDIR"

echo "Staging now holds a copy of production's database and files (keeping staging's secrets and Redis)." >&2
