#!/usr/bin/env bash
# Back up a Literate compose stack's Postgres database and file volume (H11-2).
#
# Writes db.dump (pg_dump custom format), files.tar.gz, manifest.json and SHA256SUMS, then uploads
# those four files to s3://BUCKET/PREFIX/<UTC timestamp>/ or leaves them in --local-dir (for a dry
# run and for copy-prod-to-staging.sh). The stack keeps running.
#
# Usage:
#   scripts/backup.sh --env prod|staging [--compose FILE] [--env-file FILE]
#                     (--bucket BUCKET [--prefix PREFIX] | --local-dir DIR)
#
# Environment variables:
#   BACKUP_BUCKET     The bucket when neither --bucket nor --local-dir is given (for cron)
#   S3_ENDPOINT_URL   Another S3 service's address (a local MinIO in a rehearsal)
#   AWS_REGION        Read by the AWS CLI itself
set -euo pipefail
umask 077

usage() {
  sed -n '2,15p' "$0" | sed -E 's/^# ?//'
  exit "${1:-2}"
}

ENV_NAME=""
COMPOSE_FILE=""
ENV_FILE=""
BUCKET=""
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
if [[ -n "$BUCKET" && -n "$LOCAL_DIR" ]]; then
  echo "error: pass --bucket or --local-dir, not both" >&2
  exit 2
fi
# BACKUP_BUCKET is only a default: a backup asked into a local folder is never uploaded as well.
if [[ -z "$BUCKET" && -z "$LOCAL_DIR" ]]; then
  BUCKET="${BACKUP_BUCKET:-}"
fi
if [[ -z "$BUCKET" && -z "$LOCAL_DIR" ]]; then
  echo "error: set --bucket (or BACKUP_BUCKET) or --local-dir" >&2
  exit 2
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
if [[ -n "$BUCKET" ]] && ! command -v aws >/dev/null 2>&1; then
  echo "error: the aws CLI is required for an upload to S3" >&2
  exit 1
fi
[[ -f "$COMPOSE_FILE" ]] || { echo "error: compose file not found: $COMPOSE_FILE" >&2; exit 1; }
[[ -f "$ENV_FILE" ]] || { echo "error: env file not found: $ENV_FILE" >&2; exit 1; }

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
PREFIX="${PREFIX:-$ENV_NAME}"
FILES=(db.dump files.tar.gz manifest.json SHA256SUMS)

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

# The user and the database are the db container's own (POSTGRES_USER, POSTGRES_DB), so this
# script never reads the env file's values and cannot disagree with Compose about them.
echo "Dumping the database of ${COMPOSE_FILE}..." >&2
"${compose[@]}" exec -T db sh -c \
  'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc --no-owner --no-acl' > "$OUT_DIR/db.dump"
[[ -s "$OUT_DIR/db.dump" ]] || { echo "error: db.dump is empty" >&2; exit 1; }

# The server is still writing: tar exits 1 when a file changed or vanished while it was read. That
# archive is still good (a file caught mid-write is one the next backup has whole), so only a
# real failure (2 or more) stops the backup.
echo "Archiving the file volume (/var/lib/literate/files)..." >&2
"${compose[@]}" exec -T web sh -c \
  'tar -C /var/lib/literate/files -czf - .; rc=$?
   if [ "$rc" -eq 1 ]; then echo "warning: files changed while they were archived" >&2; exit 0; fi
   exit "$rc"' > "$OUT_DIR/files.tar.gz"
[[ -s "$OUT_DIR/files.tar.gz" ]] || { echo "error: files.tar.gz is empty" >&2; exit 1; }

DB_BYTES="$(wc -c < "$OUT_DIR/db.dump" | tr -d ' ')"
FILES_BYTES="$(wc -c < "$OUT_DIR/files.tar.gz" | tr -d ' ')"
cat > "$OUT_DIR/manifest.json" <<EOF
{
  "env": "${ENV_NAME}",
  "timestamp": "${STAMP}",
  "compose_file": "${COMPOSE_FILE}",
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
  endpoint=()
  if [[ -n "${S3_ENDPOINT_URL:-}" ]]; then
    endpoint=(--endpoint-url "$S3_ENDPOINT_URL")
  fi
  echo "Uploading the backup to ${DEST}..." >&2
  for f in "${FILES[@]}"; do  # these four files only, whatever else the folder holds
    aws s3 cp "$OUT_DIR/$f" "$DEST/$f" ${endpoint[@]+"${endpoint[@]}"} >/dev/null
  done
  echo "$DEST"
else
  echo "$OUT_DIR"
fi
