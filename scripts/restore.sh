#!/usr/bin/env bash
# Restore a Literate backup (db.dump + files.tar.gz) into a compose stack (H11-2).
#
# Checks SHA256SUMS and the database connection before it touches anything. Then it stops `web`
# and `worker`, replaces the database and the file volume, runs the migrations and starts them
# again. A production stack is only overwritten with --confirm-production: what counts is the
# stack the compose file describes (its project name or LITERATE_ENV), not only what --env says.
#
# Usage:
#   scripts/restore.sh --env staging|prod (--from DIR | --s3 s3://bucket/prefix/timestamp)
#                      [--compose FILE] [--env-file FILE] [--confirm-production]
#                      [--fail-queued-jobs]
#
#   --fail-queued-jobs   Mark the backup's queued jobs as failed instead of letting the worker run
#                        them (used when production is copied into staging). Only the jobs row
#                        changes: no job.failed event is written, and a checkpoint the job left
#                        drafting stays drafting until a person runs it again (#532)
#
# Environment variables:
#   S3_ENDPOINT_URL   Another S3 service's address (a local MinIO in a rehearsal)
set -euo pipefail
umask 077

usage() {
  sed -n '2,20p' "$0" | sed -E 's/^# ?//'
  exit "${1:-2}"
}

ENV_NAME=""
FROM_DIR=""
S3_URI=""
COMPOSE_FILE=""
ENV_FILE=""
CONFIRM_PROD=0
FAIL_QUEUED=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --env) ENV_NAME="${2:?missing value for --env}"; shift 2 ;;
    --from) FROM_DIR="${2:?missing value for --from}"; shift 2 ;;
    --s3) S3_URI="${2:?missing value for --s3}"; shift 2 ;;
    --compose) COMPOSE_FILE="${2:?missing value for --compose}"; shift 2 ;;
    --env-file) ENV_FILE="${2:?missing value for --env-file}"; shift 2 ;;
    --confirm-production) CONFIRM_PROD=1; shift ;;
    --fail-queued-jobs) FAIL_QUEUED=1; shift ;;
    -h|--help) usage 0 ;;
    *) echo "error: unknown option: $1" >&2; usage 2 ;;
  esac
done

[[ -n "$ENV_NAME" ]] || { echo "error: --env is required (prod or staging)" >&2; usage 2; }
if [[ ( -n "$FROM_DIR" && -n "$S3_URI" ) || ( -z "$FROM_DIR" && -z "$S3_URI" ) ]]; then
  echo "error: pass exactly one of --from DIR or --s3 s3://..." >&2
  usage 2
fi

PRODUCTION=0
if [[ "$ENV_NAME" == "prod" || "$ENV_NAME" == "production" ]]; then
  PRODUCTION=1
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
compose=(docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE")

# Is the stack about to be overwritten production? Ask Compose what the files describe, so that
# `--env staging --compose compose.prod.yaml` is caught too. If Compose cannot say, stop.
RESOLVED="$("${compose[@]}" config)" || {
  echo "error: docker compose could not read $COMPOSE_FILE with $ENV_FILE" >&2
  exit 1
}
if grep -Eq '^name: "?literate-prod"?$|LITERATE_ENV: "?production"?$' <<< "$RESOLVED"; then
  PRODUCTION=1
fi
if [[ "$PRODUCTION" -eq 1 && "$CONFIRM_PROD" -ne 1 ]]; then
  echo "error: refusing to overwrite production without --confirm-production" >&2
  exit 2
fi

WORKDIR=""
cleanup() {
  if [[ -n "$WORKDIR" && -d "$WORKDIR" ]]; then
    rm -rf "$WORKDIR"
  fi
}
trap cleanup EXIT
if [[ -n "$S3_URI" ]]; then
  command -v aws >/dev/null 2>&1 || { echo "error: the aws CLI is required for --s3" >&2; exit 1; }
  WORKDIR="$(mktemp -d)"
  endpoint=()
  if [[ -n "${S3_ENDPOINT_URL:-}" ]]; then
    endpoint=(--endpoint-url "$S3_ENDPOINT_URL")
  fi
  echo "Downloading the backup from ${S3_URI}..." >&2
  aws s3 cp --recursive "$S3_URI" "$WORKDIR" ${endpoint[@]+"${endpoint[@]}"} >/dev/null
  BACKUP_DIR="$WORKDIR"
else
  [[ -d "$FROM_DIR" ]] || { echo "error: backup directory not found: $FROM_DIR" >&2; exit 1; }
  BACKUP_DIR="$FROM_DIR"
fi

for f in db.dump files.tar.gz SHA256SUMS; do
  [[ -f "$BACKUP_DIR/$f" ]] || { echo "error: the backup has no $f" >&2; exit 1; }
done

echo "Verifying checksums..." >&2
(
  cd "$BACKUP_DIR"
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum -c SHA256SUMS >&2
  else
    shasum -a 256 -c SHA256SUMS >&2
  fi
) || { echo "error: the backup does not match its checksums; nothing was changed" >&2; exit 1; }

# The user and the database are the db container's own (POSTGRES_USER, POSTGRES_DB).
"${compose[@]}" exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -qAtc "select 1"' \
  >/dev/null || { echo "error: the database does not answer; nothing was changed" >&2; exit 1; }

echo "Stopping web and worker of ${COMPOSE_FILE}..." >&2
"${compose[@]}" stop web worker

unfinished() {
  echo "error: the restore did not finish. web and worker of ${COMPOSE_FILE} are STOPPED, and its" >&2
  echo "database or files may be empty or half restored. Fix the cause and run the restore again;" >&2
  echo "do not start web and worker by hand before it has finished." >&2
}
trap unfinished ERR

echo "Restoring the database..." >&2
# Empty the schema first: pg_restore --clean drops only what the dump names, so a table added by a
# newer migration would survive and the migrations that follow would fail on it.
"${compose[@]}" exec -T db sh -c \
  'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 -q -c "DROP SCHEMA public CASCADE" -c "CREATE SCHEMA public"'
"${compose[@]}" exec -T db sh -c \
  'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner --no-acl --single-transaction --exit-on-error' \
  < "$BACKUP_DIR/db.dump"

echo "Restoring the file volume (/var/lib/literate/files)..." >&2
"${compose[@]}" run --rm --no-deps -T web sh -c \
  'find /var/lib/literate/files -mindepth 1 -maxdepth 1 -exec rm -rf {} + && tar -C /var/lib/literate/files -xzf -' \
  < "$BACKUP_DIR/files.tar.gz"

echo "Running the migrations..." >&2
"${compose[@]}" run --rm migrate

if [[ "$FAIL_QUEUED" -eq 1 ]]; then
  # A worker sends its queued jobs again when it starts (literate_server.jobs.recover): here they
  # are another stack's jobs, which would run with this stack's API keys.
  echo "Marking the backup's queued jobs as failed..." >&2
  "${compose[@]}" exec -T db sh -c \
    'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 -q -c "UPDATE jobs SET state = '"'failed'"', error = '"'not run: this job was queued on the stack this data was copied from'"', ended = now() WHERE state = '"'queued'"'"'
fi

echo "Starting web and worker..." >&2
"${compose[@]}" up -d web worker

trap - ERR
echo "Restore complete for ${ENV_NAME}." >&2
