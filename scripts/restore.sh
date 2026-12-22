#!/usr/bin/env bash
# Restore a Literate backup (db.dump + files.tar.gz) into a compose stack (H11-2).
#
# Verifies SHA256SUMS before touching the target database or file volume. Stops `web` and `worker`
# during restore, runs migrations, and restarts them afterward. Refuses to overwrite production
# without --confirm-production.
#
# Usage:
#   scripts/restore.sh --env staging|prod (--from DIR | --s3 s3://bucket/prefix/timestamp)
#                      [--compose FILE] [--env-file FILE] [--confirm-production]
#
# Optional environment variables:
#   S3_ENDPOINT_URL   Custom S3 endpoint (e.g. local MinIO for restore tests)
set -euo pipefail
umask 077

usage() {
  sed -n '2,12p' "$0" | sed -E 's/^# ?//'
  exit "${1:-2}"
}

ENV_NAME=""
FROM_DIR=""
S3_URI=""
COMPOSE_FILE=""
ENV_FILE=""
CONFIRM_PROD=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --env) ENV_NAME="${2:?missing value for --env}"; shift 2 ;;
    --from) FROM_DIR="${2:?missing value for --from}"; shift 2 ;;
    --s3) S3_URI="${2:?missing value for --s3}"; shift 2 ;;
    --compose) COMPOSE_FILE="${2:?missing value for --compose}"; shift 2 ;;
    --env-file) ENV_FILE="${2:?missing value for --env-file}"; shift 2 ;;
    --confirm-production) CONFIRM_PROD=1; shift ;;
    -h|--help) usage 0 ;;
    *) echo "error: unknown option: $1" >&2; usage 2 ;;
  esac
done

[[ -n "$ENV_NAME" ]] || { echo "error: --env is required (prod or staging)" >&2; usage 2; }
if [[ ( -n "$FROM_DIR" && -n "$S3_URI" ) || ( -z "$FROM_DIR" && -z "$S3_URI" ) ]]; then
  echo "error: pass exactly one of --from DIR or --s3 s3://..." >&2
  usage 2
fi
if [[ "$ENV_NAME" == "prod" || "$ENV_NAME" == "production" ]]; then
  if [[ "$CONFIRM_PROD" -ne 1 ]]; then
    echo "error: refusing to overwrite production without --confirm-production" >&2
    exit 2
  fi
fi

if [[ -z "$COMPOSE_FILE" ]]; then
  case "$ENV_NAME" in
    prod|production) COMPOSE_FILE="compose.prod.yaml" ;;
    staging) COMPOSE_FILE="compose.staging.yaml" ;;
    *) echo "error: --compose is required for --env $ENV_NAME" >&2; exit 2 ;;
  esac
fi
if [[ -z "$ENV_FILE" ]]; then
  case "$ENV_NAME" in
    prod|production) ENV_FILE=".env.prod" ;;
    staging) ENV_FILE=".env.staging" ;;
    *) ENV_FILE=".env.$ENV_NAME" ;;
  esac
fi
[[ -f "$COMPOSE_FILE" ]] || { echo "error: compose file not found: $COMPOSE_FILE" >&2; exit 1; }
[[ -f "$ENV_FILE" ]] || { echo "error: env file not found: $ENV_FILE" >&2; exit 1; }

WORKDIR=""
cleanup() {
  if [[ -n "$WORKDIR" && -d "$WORKDIR" ]]; then
    rm -rf "$WORKDIR"
  fi
}
if [[ -n "$S3_URI" ]]; then
  command -v aws >/dev/null 2>&1 || { echo "error: aws CLI is required for --s3 restores" >&2; exit 1; }
  WORKDIR="$(mktemp -d)"
  trap cleanup EXIT
  aws_args=(s3 cp --recursive "$S3_URI" "$WORKDIR")
  if [[ -n "${S3_ENDPOINT_URL:-}" ]]; then
    aws_args+=(--endpoint-url "$S3_ENDPOINT_URL")
  fi
  echo "Downloading backup from ${S3_URI}..." >&2
  aws "${aws_args[@]}" >/dev/null
  BACKUP_DIR="$WORKDIR"
else
  [[ -d "$FROM_DIR" ]] || { echo "error: backup directory not found: $FROM_DIR" >&2; exit 1; }
  BACKUP_DIR="$FROM_DIR"
fi

for f in db.dump files.tar.gz SHA256SUMS; do
  [[ -f "$BACKUP_DIR/$f" ]] || { echo "error: missing $f in $BACKUP_DIR" >&2; exit 1; }
done

echo "Verifying checksums..." >&2
(
  cd "$BACKUP_DIR"
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum -c SHA256SUMS
  else
    shasum -a 256 -c SHA256SUMS
  fi
)

read_env() {
  local key="$1" default="${2:-}" line
  line=$(grep -E "^${key}=" "$ENV_FILE" | tail -n 1 || true)
  if [[ -n "$line" ]]; then
    printf '%s' "${line#*=}"
  else
    printf '%s' "$default"
  fi
}

PG_USER="$(read_env POSTGRES_USER literate)"
PG_DB="$(read_env POSTGRES_DB literate)"
compose=(docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE")

echo "Stopping web and worker in ${COMPOSE_FILE}..." >&2
"${compose[@]}" stop web worker

echo "Restoring Postgres (${PG_DB})..." >&2
# Empty the schema first: pg_restore --clean drops only what the dump names, so a table added by a
# newer migration would survive and the migrations that follow would fail on it.
"${compose[@]}" exec -T db psql -U "$PG_USER" -d "$PG_DB" -v ON_ERROR_STOP=1 -q \
  -c 'DROP SCHEMA public CASCADE' -c 'CREATE SCHEMA public'
"${compose[@]}" exec -T db pg_restore -U "$PG_USER" -d "$PG_DB" \
  --no-owner --no-acl --single-transaction --exit-on-error < "$BACKUP_DIR/db.dump"

echo "Restoring file volume (/var/lib/literate/files)..." >&2
"${compose[@]}" run --rm --no-deps -T web sh -c \
  'find /var/lib/literate/files -mindepth 1 -maxdepth 1 -exec rm -rf {} + && tar -C /var/lib/literate/files -xzf -' \
  < "$BACKUP_DIR/files.tar.gz"

echo "Running migrations..." >&2
"${compose[@]}" run --rm migrate

echo "Starting web and worker..." >&2
"${compose[@]}" up -d web worker

echo "Restore complete for ${ENV_NAME}." >&2
