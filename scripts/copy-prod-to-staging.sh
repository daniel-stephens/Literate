#!/usr/bin/env bash
# Copy production's Postgres database and file volume into staging (H11-2).
#
# Production is read-only during the dump (web and worker stay up). Staging keeps its own
# DJANGO_SECRET_KEY, DJANGO_ALLOWED_HOSTS, Redis instance and API keys.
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
    -h|--help) sed -n '2,10p' "$0" | sed -E 's/^# ?//'; exit 0 ;;
    *) echo "error: unknown option: $1" >&2; exit 2 ;;
  esac
done

if [[ "$CONFIRMED" -ne 1 ]]; then
  echo "error: pass --yes-overwrite-staging to replace staging data with a copy of production" >&2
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
  --from "$WORKDIR"

echo "Staging now holds a copy of production's database and files (keeping staging's secrets and Redis)." >&2
