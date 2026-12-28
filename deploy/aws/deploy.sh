#!/usr/bin/env bash
# Ship this checkout to the single AWS server made by deploy/aws/terraform (docs/DEPLOY.md, "Single
# server on AWS by IP") and start it. Run from the repository root, after `terraform apply`.
#
#   deploy/aws/deploy.sh --key ~/.ssh/literate_aws --env-from .env
#
# It builds the image for arm64 here, copies it over SSH (no registry), copies the compose and Caddy
# files, writes /opt/literate/.env.prod on the server the first time only (fresh database password,
# Django secret and key secret made on the server; OPENAI_API_KEY read from --env-from and sent over
# SSH, never printed), then starts Caddy and the stack. A later run ships a new image and restarts;
# the server's .env.prod, database and files are kept.
set -euo pipefail

key="" env_from=""
while [ $# -gt 0 ]; do
  case "$1" in
    --key) key="$2"; shift 2 ;;
    --env-from) env_from="$2"; shift 2 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
[ -n "$key" ] && [ -n "$env_from" ] || { echo "usage: $0 --key KEY --env-from ENVFILE" >&2; exit 2; }

tf="deploy/aws/terraform"
ip=$(terraform -chdir="$tf" output -raw ip)
host=$(terraform -chdir="$tf" output -raw host)
bucket=$(terraform -chdir="$tf" output -raw backup_bucket)
ssh_opts=(-i "$key" -o StrictHostKeyChecking=accept-new -o ConnectTimeout=10)
remote() { ssh "${ssh_opts[@]}" "ubuntu@$ip" "$@"; }

echo "Waiting for $ip to finish its first boot…" >&2
for _ in $(seq 1 60); do
  remote test -f /var/lib/cloud/instance/literate-ready 2>/dev/null && break
  sleep 10
done
remote test -f /var/lib/cloud/instance/literate-ready || { echo "the server is not ready" >&2; exit 1; }

echo "Building literate:prod for arm64…" >&2
docker build --platform linux/arm64 -t literate:prod .
echo "Copying the image to the server…" >&2
docker save literate:prod | gzip -1 | remote 'gunzip | docker load'

scp "${ssh_opts[@]}" compose.prod.yaml deploy/aws/Caddyfile deploy/aws/compose.caddy.yaml \
  scripts/backup.sh scripts/restore.sh "ubuntu@$ip:/opt/literate/"

if ! remote test -f /opt/literate/.env.prod; then
  echo "Writing .env.prod on the server (first deploy)…" >&2
  openai=$(grep -E '^OPENAI_API_KEY=' "$env_from" | tail -1 | cut -d= -f2-)
  [ -n "$openai" ] || { echo "OPENAI_API_KEY is not in $env_from" >&2; exit 1; }
  # The key goes first on stdin, the script after it: one stream, so neither is lost.
  { printf '%s\n' "$openai"; cat <<'REMOTE'
set -euo pipefail
umask 077
key_secret=$(python3 -c 'import base64,os;print(base64.urlsafe_b64encode(os.urandom(32)).decode())')
cat > /opt/literate/.env.prod <<ENV
LITERATE_IMAGE=literate:prod
LITERATE_ENV_FILE=.env.prod
LITERATE_WEB_WORKERS=2
LITERATE_WORKER_CONCURRENCY=2
POSTGRES_DB=literate
POSTGRES_USER=literate
POSTGRES_PASSWORD=$(openssl rand -hex 32)
DJANGO_SECRET_KEY=$(openssl rand -base64 48 | tr -d '\n')
DJANGO_ALLOWED_HOSTS=$HOST
LITERATE_KEY_SECRET=$key_secret
OPENAI_API_KEY=$openai
ENV
REMOTE
  } | remote "HOST='$host' bash -c 'read -r openai; export openai; exec bash -s'"
  unset openai
fi

remote "umask 077; printf 'LITERATE_HOST=%s\nLITERATE_IP=%s\n' '$host' '$ip' > /opt/literate/caddy.env
        printf 'BACKUP_BUCKET=%s\n' '$bucket' > /opt/literate/backup.env"

echo "Starting Caddy and the stack…" >&2
remote 'cd /opt/literate && chmod +x backup.sh restore.sh \
  && docker compose -f compose.caddy.yaml --env-file caddy.env up -d \
  && docker compose -f compose.prod.yaml --env-file .env.prod up -d --remove-orphans'

echo "Deployed: https://$host (http://$ip sends you there)" >&2
