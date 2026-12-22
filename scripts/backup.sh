#!/usr/bin/env bash
# Back up a Literate compose stack's Postgres database and file volume (H11-2).
#
# Writes db.dump (pg_dump custom format), files.tar.gz, SHA256SUMS and manifest.json, then either
# uploads them to S3 or leaves them in --local-dir (for dry runs and copy-prod-to-staging.sh).
#
# Usage:
#   scripts/backup.sh --env prod [--compose compose.prod.yaml] [--env-file .env.prod]
#                     [--bucket BUCKET [--prefix PREFIX]] [--local-dir DIR]
#
# Optional environment variables:
#   S3_ENDPOINT_URL   Custom S3 endpoint (e.g. local MinIO for restore tests)
#   AWS_REGION        AWS region passed to the AWS CLI when set
set -euo pipefail
umask 077

usage() {
  sed -n '2,13p' "$0" | sed -E 's/^# ?//'
  exit "${1:-2}"
}

ENV_NAME=""
COMPOSE_FILE=""
ENV_FILE=""
BUCKET="${BACKUP_BUCKET:-}"
PREFIX=""
LOCAL_DIR=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --env) ENV_NAME="${2:?missing value for --env}"; shift 2 ;;
    --compose) COMPOSE_FILE="${2:?missing value for --compose}"; shift 2 ;;
    --env-file) ENV_FILE="${2:?missing value for --env-file}"; shift 2 ;;
    --bucket) BUCKET="${2:?missing value for --bucket}"; shift 2 ;;
    --prefix) PREFIX="${2:?missing value for --prefix}"; shift 2 ;;
    --local-dir) LOCAL_DIR="${2:?missing value for --local-dir}"; shift 2 ;;
    -h|--help) usage 0 ;;
    *) echo "error: unknown option: $1" >&2; usage 2 ;;
  esac
done

[[ -n "$ENV_NAME" ]] || { echo "error: --env is required (prod or staging)" >&2; usage 2; }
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
if [[ -z "$BUCKET" && -z "$LOCAL_DIR" ]]; then
  echo "error: set --bucket (or BACKUP_BUCKET) or --local-dir" >&2
  exit 2
fi
if [[ -n "$BUCKET" ]] && ! command -v aws >/dev/null 2>&1; then
  echo "error: aws CLI is required for S3 uploads" >&2
  exit 1
fi
[[ -f "$COMPOSE_FILE" ]] || { echo "error: compose file not found: $COMPOSE_FILE" >&2; exit 1; }
[[ -f "$ENV_FILE" ]] || { echo "error: env file not found: $ENV_FILE" >&2; exit 1; }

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
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
PREFIX="${PREFIX:-$ENV_NAME}"

WORKDIR=""
cleanup() {
  if [[ -n "$WORKDIR" && -d "$WORKDIR" ]]; then
    rm -rf "$WORKDIR"
  fi
}
if [[ -n "$LOCAL_DIR" ]]; then
  mkdir -p "$LOCAL_DIR"
  OUT_DIR="$LOCAL_DIR"
else
  WORKDIR="$(mktemp -d)"
  trap cleanup EXIT
  OUT_DIR="$WORKDIR"
fi

compose=(docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE")

echo "Dumping Postgres (${PG_DB}) from ${COMPOSE_FILE}..." >&2
"${compose[@]}" exec -T db pg_dump -U "$PG_USER" -d "$PG_DB" -Fc --no-owner --no-acl > "$OUT_DIR/db.dump"
[[ -s "$OUT_DIR/db.dump" ]] || { echo "error: db.dump is empty" >&2; exit 1; }

echo "Archiving file volume (/var/lib/literate/files)..." >&2
"${compose[@]}" exec -T web tar -C /var/lib/literate/files -czf - . > "$OUT_DIR/files.tar.gz"
[[ -s "$OUT_DIR/files.tar.gz" ]] || { echo "error: files.tar.gz is empty" >&2; exit 1; }

IMAGE_REF="$(read_env LITERATE_IMAGE "literate:${ENV_NAME}")"
DB_BYTES="$(wc -c < "$OUT_DIR/db.dump" | tr -d ' ')"
FILES_BYTES="$(wc -c < "$OUT_DIR/files.tar.gz" | tr -d ' ')"
cat > "$OUT_DIR/manifest.json" <<EOF
{
  "env": "${ENV_NAME}",
  "timestamp": "${STAMP}",
  "compose_file": "${COMPOSE_FILE}",
  "database": "${PG_DB}",
  "image": "${IMAGE_REF}",
  "db_bytes": ${DB_BYTES},
  "files_bytes": ${FILES_BYTES}
}
EOF

(
  cd "$OUT_DIR"
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum db.dump files.tar.gz manifest.json > SHA256SUMS
  else
    shasum -a 256 db.dump files.tar.gz manifest.json > SHA256SUMS
  fi
)

if [[ -n "$BUCKET" ]]; then
  DEST="s3://${BUCKET}/${PREFIX}/${STAMP}"
  aws_args=(s3 cp --recursive "$OUT_DIR" "$DEST")
  if [[ -n "${S3_ENDPOINT_URL:-}" ]]; then
    aws_args+=(--endpoint-url "$S3_ENDPOINT_URL")
  fi
  echo "Uploading backup to ${DEST}..." >&2
  aws "${aws_args[@]}" >/dev/null
  echo "$DEST"
else
  echo "$OUT_DIR"
fi
