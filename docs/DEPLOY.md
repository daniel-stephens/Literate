# Deploying Literate on AWS (H11)

Manual deployment guide for running **production** and **staging** on one EC2 instance using Docker
Compose and Caddy (SPEC §3.10). Nothing deploys automatically; the operator runs these commands by
hand.

The `web` service serves both `/api/*` and the built web UI on port `8000` (H10-6). API keys come
from each stack's `.env.*` file, which Compose passes into `web` and `worker`; `.env.example` in the
repository lists the keys.

## Architecture

Three separate Docker Compose projects run on one host, connected by a single external network
(`literate-proxy`):

- **`literate-caddy`** (`deploy/caddy/compose.yaml`, `deploy/caddy/Caddyfile`) — the **only**
  service publishing ports (`80`, `443`, `443/udp`). Terminates TLS with Let's Encrypt, streams
  `/api/projects/*/events` SSE responses without buffering, and routes:
  - `app.<domain>` → `literate-prod-web:8000`
  - `staging.<domain>` → `literate-staging-web:8000`
- **`literate-prod`** (`compose.prod.yaml`) — Postgres 17, Redis 7, `migrate`, `web`, `worker`,
  with its own database, Redis, file volume, secrets, and API keys.
- **`literate-staging`** (`compose.staging.yaml`) — same topology with its own isolated volumes,
  secrets, and CPU/memory resource limits so staging never starves production.

All services log to stdout/stderr with Docker's `json-file` driver rotated at `10m × 5`.

## 1. AWS setup

### EC2 instance
- **OS:** Ubuntu 24.04 LTS (64-bit x86_64 or arm64).
- **Size:** start with `t3.large` (2 vCPU, 8 GiB RAM) or `m6i.large` (2 vCPU, 8 GiB RAM) to run
  production, staging, Postgres, Redis, and Caddy comfortably on one host. Scale up if concurrent
  Celery workers or large PDF libraries pressure memory.
- **Storage:** encrypted EBS `gp3` root volume, **100 GiB** minimum (plan for Postgres plus
  uploaded PDFs and page text in Docker volumes).
- **IAM instance profile:** grant least-privilege access to the backup S3 bucket only:
  ```json
  {
    "Version": "2012-10-17",
    "Statement": [
      {
        "Effect": "Allow",
        "Action": ["s3:PutObject", "s3:GetObject", "s3:ListBucket"],
        "Resource": [
          "arn:aws:s3:::<your-backup-bucket>",
          "arn:aws:s3:::<your-backup-bucket>/*"
        ]
      }
    ]
  }
  ```

### Security group
| Direction | Protocol | Port | Source | Purpose |
|---|---|---|---|---|
| Inbound | TCP | 80 | `0.0.0.0/0`, `::/0` | HTTP → HTTPS redirect & ACME challenge |
| Inbound | TCP | 443 | `0.0.0.0/0`, `::/0` | HTTPS (Caddy) |
| Inbound | UDP | 443 | `0.0.0.0/0`, `::/0` | HTTP/3 (optional) |
| Inbound | TCP | 22 | Your IP `/32` only | SSH administration |
| Outbound | All | All | `0.0.0.0/0`, `::/0` | Container pulls, S3, Let's Encrypt, LLM APIs |

Never open Postgres (`5432`), Redis (`6379`), or Uvicorn (`8000`) in the security group.

### DNS
Create `A` (and `AAAA` if using IPv6) records pointing to the EC2 Elastic IP:
- `app.<domain>`
- `staging.<domain>`

### S3 bucket
Create a private, versioned S3 bucket with default encryption **SSE-S3** and block all public
access. (With SSE-KMS and your own key, the instance role also needs `kms:GenerateDataKey` and
`kms:Decrypt` on that key, which the policy above does not grant.)

Add a lifecycle rule with **both** of these, or old backups are kept and billed for ever: in a
versioned bucket, expiring an object only hides it behind a delete marker.
- expire current versions (for example after 30 days under `prod/`, 7 days under `staging/`)
- permanently delete noncurrent versions (for example 7 days after they become noncurrent), and
  remove expired delete markers

## 2. Host preparation

```bash
# Install Docker Engine + Compose plugin (Ubuntu)
curl -fsSL https://get.docker.com | sh
sudo usermod -aG docker "$USER"
# Log out and back in so the docker group applies.

# Install AWS CLI v2 (needed for scripts/backup.sh and scripts/restore.sh). Ubuntu 24.04 has no
# `awscli` apt package; the snap is AWS's own build.
sudo snap install aws-cli --classic

# Clone the repository into /opt/literate, owned by the deploy user. The repository is private:
# authenticate with a read-only deploy key or a fine-grained token.
sudo install -d -o "$USER" -g "$USER" /opt/literate
git clone https://github.com/daniel-stephens/Literate.git /opt/literate
cd /opt/literate

# Create the shared external network once
docker network create literate-proxy
```

## 3. Environment files

Keep all `.env*` files git-ignored and readable only by the deploy user (`chmod 600`). Do **not**
reuse passwords or `DJANGO_SECRET_KEY` between staging and production.

Generate strong values:
```bash
# Run separately for prod and staging:
openssl rand -hex 32          # POSTGRES_PASSWORD: hex only. It goes into DATABASE_URL as it is,
                              # so a password with / # ? % @ or : would break the connection.
openssl rand -base64 48       # DJANGO_SECRET_KEY
```

### `.env.prod`
```bash
LITERATE_IMAGE=literate:prod
LITERATE_ENV_FILE=.env.prod
LITERATE_WEB_WORKERS=2
LITERATE_WORKER_CONCURRENCY=2
# Only lets Scoping's Explore pilot counts reach the databases (Gather no longer searches, #973)
LITERATE_SEARCH=on

POSTGRES_DB=literate
POSTGRES_USER=literate
POSTGRES_PASSWORD=<prod-db-password>

DJANGO_SECRET_KEY=<prod-secret-key>
DJANGO_ALLOWED_HOSTS=app.<domain>

# Encrypts the API keys people save with their own model connections (see "Model connections")
# Runs use each review's own model connection only; the server bills no one (see "Bring your own model")
LITERATE_SERVER_MODELS=off
LITERATE_KEY_SECRET=<prod-key-secret>
# LITERATE_MODEL_HOSTS=<optional: your own model servers inside the network, e.g. gpu.lab.internal>

# Email each feedback note to the admin (see "Feedback email"); leave unset for no email
# LITERATE_FEEDBACK_EMAIL=<admin@your.org, comma-separated>
# EMAIL_HOST=email-smtp.us-east-1.amazonaws.com
# EMAIL_HOST_USER=<SES SMTP user name>
# EMAIL_HOST_PASSWORD=<SES SMTP password>
# DEFAULT_FROM_EMAIL=Literate <literate@your.org>

# API keys passed into both web and worker via env_file
# OPENAI_API_KEY=<only with LITERATE_SERVER_MODELS=on: the server's own runs bill this key>
# ANTHROPIC_API_KEY=<optional>
# OPENALEX_EMAIL=<optional>
# SEMANTIC_SCHOLAR_API_KEY=<optional>
# PUBMED_API_KEY=<optional>
# IEEE_API_KEY=<optional>
# SCOPUS_API_KEY=<optional>
```

### `.env.staging`
```bash
LITERATE_IMAGE=literate:staging
LITERATE_ENV_FILE=.env.staging
LITERATE_WEB_WORKERS=2
LITERATE_WORKER_CONCURRENCY=2
# Only lets Scoping's Explore pilot counts reach the databases (Gather no longer searches, #973)
LITERATE_SEARCH=on

POSTGRES_DB=literate
POSTGRES_USER=literate
POSTGRES_PASSWORD=<staging-db-password>

DJANGO_SECRET_KEY=<staging-secret-key>
DJANGO_ALLOWED_HOSTS=staging.<domain>

# API keys passed into both web and worker via env_file
OPENAI_API_KEY=<key>
```

`LITERATE_SEARCH=on` now only lets Scoping's Explore run a one-query pilot count on the
databases: Gather's search and citation-searching steps were taken out on 2026-12-28 (#973), and
researchers import the export of each search they run themselves (query help drafts the queries).
The pilots send a query, and no paper, to OpenAlex, arXiv, PubMed, Semantic Scholar or Crossref
(the optional keys and `OPENALEX_EMAIL` above raise their rate limits); the "Where your papers go"
page lists them. The connectors and this switch go in #974. Change it in the `.env` file and
restart the web and worker services together.

### `deploy/caddy/.env`
```bash
LITERATE_DOMAIN=<domain>
ACME_EMAIL=<you@example.org>
```

Lock down permissions:
```bash
chmod 600 .env.prod .env.staging deploy/caddy/.env
```

### Log-in limits

Wrong passwords are counted three ways (`literate_server.ratelimit`, in the `login_failures`
table, so both web processes share the count): per username from one client address (5), per
username from all addresses together (20) and per client address whatever the username (20). Over
any of them, `POST /api/auth/login` answers 429 with `Retry-After` and "Too many failed log-ins:
try again in N minutes", even for the right password, until the oldest counted failure is out of
the window. A refused attempt is not counted, and a successful log-in clears the username's
failures at that address, so no account stays locked once the guessing stops. Someone guessing a
username from one address is refused there after 5 tries and does not lock the person out
elsewhere; guesses from many addresses refuse the username everywhere once they reach 20 in the
window. These defaults are a balance between the two and can be tightened: lower
`LITERATE_LOGIN_MAX_FAILURES_PER_USERNAME` to make guessing from many addresses harder, at the
price of making it easier to keep a known username refused. To let a person in sooner, an admin
deletes that username's rows in the admin page
(see "The admin page" below): **Login failures**, search the name in lower case, tick its
`user:<name>` rows (the total) and its `pair:<name>@<address>` rows (its count at each address),
action "Delete selected". Searching `user:<name>` alone is not enough: someone who mistyped five
times is refused by the `pair:` rows. Without a browser, the same from the shell:
`docker compose -f compose.prod.yaml --env-file .env.prod exec db psql -U literate -c "DELETE FROM login_failures WHERE key = 'user:<name in lower case>' OR starts_with(key, 'pair:<name in lower case>@')"`.
The admin page's own log-in form is under the same limits and counts in the same rows.
Everyone behind one network address (an office NAT) shares the per-address count: if that refuses
people too often, raise `LITERATE_LOGIN_MAX_FAILURES_PER_ADDRESS`. Set these in the `.env` file only to change the defaults:

| Variable | Default | Meaning |
|---|---|---|
| `LITERATE_LOGIN_MAX_FAILURES` | 5 | wrong passwords per username from one client address within the window |
| `LITERATE_LOGIN_MAX_FAILURES_PER_USERNAME` | 20 | wrong passwords per username from all addresses together |
| `LITERATE_LOGIN_MAX_FAILURES_PER_ADDRESS` | 20 | wrong passwords per client address, any username |
| `LITERATE_LOGIN_WINDOW_SECONDS` | 900 | the window, in seconds |
| `LITERATE_TRUSTED_PROXY` | 0 | 1: the client address is the first hop of `X-Forwarded-For` |

The compose files set `LITERATE_TRUSTED_PROXY=1`: Caddy is the only way in (the web service publishes
no port) and replaces any `X-Forwarded-For` a client sends. Never set it on a server a client can
reach directly, or a client could pick its own address. Without it the address is the connection's.

### Feedback email

Each note sent with the Feedback button is kept in the database, and the admin page lists it.
With `LITERATE_FEEDBACK_EMAIL` set, the worker also emails each note to those addresses (#989).
The email gives the sender's username, the project and page, the time, the note and a link to its
admin page. Reply-To is the sender's own email when their account has one. A failed send is tried
again 1, 2, 4 and 8 minutes later, then given up with a line in the worker's log. A note is never
lost or refused because its email failed. The log names the note by number and the error by its
type, never the addresses, the note or the password.

| Variable | Default | Meaning |
|---|---|---|
| `LITERATE_FEEDBACK_EMAIL` | unset | who receives the notes, comma-separated; unset, no email is sent |
| `EMAIL_HOST` | unset | the SMTP server; for Amazon SES in us-east-1, `email-smtp.us-east-1.amazonaws.com` |
| `EMAIL_PORT` | `587` | its port |
| `EMAIL_USE_TLS` | `1` | STARTTLS on that port |
| `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD` | unset | the SMTP credentials (SES: an SMTP user made in the SES console, not an IAM access key pair) |
| `DEFAULT_FROM_EMAIL` | unset | the sender, an address SES has verified, such as `Literate <literate@your.org>`; separate from the recipients |

With `LITERATE_FEEDBACK_EMAIL` set, the web and worker refuse to start without `EMAIL_HOST` and
`DEFAULT_FROM_EMAIL`. While the SES account is in its sandbox, every recipient must be verified in
SES too. Both services read the same `.env` file, so set the variables once and restart:
`docker compose -f compose.prod.yaml --env-file .env.prod up -d --wait`. The data-use page tells
researchers that feedback may be emailed to the admin.

### Where your papers go

The page "Where your papers go" (`/data-use`, linked from the header and the log-in page; its
content needs a login) tells researchers where their papers and questions are sent. The server
builds it from its own settings at each request: the model providers it can run with and their
hosts (`OPENAI_BASE_URL` and `ANTHROPIC_BASE_URL` change them), what each stage sends, the
databases searches go to (only with `LITERATE_SEARCH=on`), where files are kept, and two settings
that exist only for this page. Before researchers get access, confirm your organisation's rules on
sending unpublished material to a model provider and put them in `LITERATE_DATA_POLICY`
(SPEC §7 release gates):

| Variable | Default | Meaning |
|---|---|---|
| `LITERATE_DATA_POLICY` | unset | the organisation's rules, shown as is: the text itself on one line, or the absolute path of a UTF-8 file inside the container (mount it with a volume). Unset, the page says the policy has not been written yet |
| `BACKUP_BUCKET` | unset | the S3 bucket of the backups (section 5), named on the page; unset, the page says no bucket is named |

Scanned papers are read by text recognition (OCR) with Tesseract, which is in the image with its
English data; it runs in the worker, and no page leaves the server for it. For papers in other
languages, build an image that adds the `tesseract-ocr-<lang>` packages and set
`LITERATE_OCR_LANGS` in the `.env` file (for example `eng+deu`; default `eng`).

### Model connections

People can save their own model connections (H13-6a): an OpenAI or Anthropic account with their
own API key, or an OpenAI-compatible server (Ollama, vLLM, a gateway) at an address they give. A
project's owner can make the project run on one of theirs. The keys are encrypted in the database
with Fernet, using a secret that only the environment holds:

| Variable | Default | Meaning |
|---|---|---|
| `LITERATE_KEY_SECRET` | unset | a Fernet key, made with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`; a different one for staging and production. Unset, saving a key is refused (a keyless local server can still be saved). The web and the worker both need it |
| `LITERATE_MODEL_HOSTS` | unset | host names of the organisation's own model servers inside the server's network (comma-separated, e.g. `gpu.lab.internal,host.docker.internal`). A connection's address that resolves to a loopback or private address is refused unless its host is listed; link-local addresses (the cloud metadata service, 169.254.169.254) are always refused. A listed server with no prices counts as free. The same rule applies to a project's own `local` model address and to the model-connection check on the settings page |

Keep the secret with the other secrets of `.env.prod`, and in your password manager: it is not in
the backups. **If it is lost or changed, every saved key becomes unreadable**: a run on such a
connection is refused with a message asking for the key again, and each person enters their key
again (their connections, models and prices are kept). To rotate it, put the new key first and the
old one after it, separated by a comma (`LITERATE_KEY_SECRET=<new>,<old>`), restart the web and the
worker: keys saved from then on use the new one, and old keys still read. Remove the old one only
once everyone has entered their keys again.

### Bring your own model (`LITERATE_SERVER_MODELS`)

With `LITERATE_SERVER_MODELS=off`, the server runs no model of its own and never bills its operator
(#990). Every agent run (scoping, chat, query help, screening, full text, review, appraisal,
synthesis and the rest) uses the model connection the review's owner chose, on that owner's key.

- The settings page offers none of the server's runtimes (OpenAI, Anthropic, local, the CLI ones).
- The check of the server's own models is refused.
- A review with no connection cannot start a run. The answer is 409: "add your own model under
  Model connections and choose it for this review".
- Ingesting PDFs and text recognition (OCR) call no model and work as before.

Whatever the mode, a connection never falls back to a server key or to the server's own local model
address: `LITERATE_LOCAL_API_KEY` is never sent to a person's connection.

| Variable | Default | Meaning |
|---|---|---|
| `LITERATE_SERVER_MODELS` | `on` | `off`: runs use the review's model connection only. `on`: the server's own runtimes are offered too, with `OPENAI_API_KEY` and the like (dev, CI and the browser tests) |

**The AWS server runs with it off.** Put `LITERATE_SERVER_MODELS=off` in `.env.prod` (and in
`.env.staging` to rehearse) and leave `OPENAI_API_KEY` out. Everyone then adds their own model under
Model connections, which needs `LITERATE_KEY_SECRET` (above). A value other than on or off stops the
web and the worker at start-up.

### Upload limits

Every route that takes a file or a large body checks its type and its size, and refuses with 422
and a message naming the limit (`tests/server/test_upload_limits.py`). Caddy also refuses any body
over 55 MB (`deploy/caddy/Caddyfile`).

| Method | Route | Type check | Size limit |
|---|---|---|---|
| PUT | `/api/projects/{slug}/files/{name}` | the body starts with `%PDF` | 50 MB (`MAX_UPLOAD_BYTES`), read from the stream |
| PUT | `/api/projects/{slug}/attachments/{name}` | `.pdf`, `.docx`, `.txt` or `.md`, and readable as that type | 20 MB (`MAX_ATTACHMENT_BYTES`), read from the stream |
| POST | `/api/projects/{slug}/imports` | RIS, MEDLINE (.nbib), BibTeX or CSV, by extension or content; valid base64 | 20 MB decoded (`MAX_EXPORT_BYTES`) |
| ANY | every other JSON body | valid JSON of the route's schema | `DATA_UPLOAD_MAX_MEMORY_SIZE` (about 28 MB, sized for an import) |

## 4. Build and first start

```bash
# Build one image tag from the release commit (or pull from your registry)
docker build -t literate:prod .
docker tag literate:prod literate:staging

# Start production (runs `migrate` automatically before web and worker start);
# --wait returns when db, redis and web are healthy. The worker has no health check: see below
docker compose -f compose.prod.yaml --env-file .env.prod up -d --wait

# Start staging
docker compose -f compose.staging.yaml --env-file .env.staging up -d --wait

# Start Caddy (provisions TLS certificates automatically)
docker compose -f deploy/caddy/compose.yaml --env-file deploy/caddy/.env up -d
```

Verify everything is healthy:
```bash
docker compose -f compose.prod.yaml --env-file .env.prod ps
docker compose -f compose.staging.yaml --env-file .env.staging ps
docker compose -f deploy/caddy/compose.yaml --env-file deploy/caddy/.env ps

curl -sf https://app.<domain>/api/health && echo " production answers"
curl -sf https://staging.<domain>/api/health && echo " staging answers"
```
`curl -sf` prints nothing when the server answers with an error: no "answers" line means it failed.
`--wait` and `/api/health` say nothing about the worker, which runs the agents' jobs. Check it
separately: it must show as `Up` for longer than a few seconds (not `Restarting`), and its log must
end with `celery@… ready.`:
```bash
docker compose -f compose.prod.yaml --env-file .env.prod ps worker
docker compose -f compose.prod.yaml --env-file .env.prod logs --tail=20 worker
```
The first request to each host can take a few seconds while Caddy gets its certificate.

### Create the first admin user

Every API route needs a login (H12-1, #520), so nobody can use the site until an account exists.
Create the first account on each stack, production and staging separately (each has its own database):
```bash
docker compose -f compose.prod.yaml --env-file .env.prod exec web \
  python -m literate_server createsuperuser
docker compose -f compose.staging.yaml --env-file .env.staging exec web \
  python -m literate_server createsuperuser
```
The command asks for the name and password; nothing is written to a file or the shell history.
Add the other people with `python -m literate_server adduser <name>` in the same way (it asks for
the password; `--admin` makes an admin).
A person sees only the projects they are a member of (H12-2); whoever creates a project owns it,
and admins see every project. To give someone a role in a project, or give an owner to a project
made before members existed (only admins see those), run in the same way:
```bash
docker compose -f compose.prod.yaml --env-file .env.prod exec web \
  python -m literate_server addmember <project-slug> <username> owner
```
The role is `owner`, `reviewer` (may change the project but not delete it or manage its members) or
`read-only`; running it again with another role changes the role.
A project's owner can do the same in the web UI: the Members button above a review lists its
people, adds anyone with an account, changes roles and removes people.
Copying production into staging (section 6) replaces staging's accounts with production's.

### Import a review kept in a folder

A review made with the command line or the old local server lives in a folder,
`projects/<slug>/`. `importproject` (#980) copies it into the server's database, with its PDFs on
the files volume, and makes a user its owner. It keeps the stage and the approvals, and every
decision, answer, chat message and event with its original time and author. Nothing in the folder
is changed.

1. Copy the folder to the server, for example
   `rsync -a projects/<slug> ubuntu@<host>:~/import/`.
2. On the server, copy it into the running web container and import it. The container does not
   see the host's folders. Make the target folder first, or the copy lands its contents in
   `/tmp/import` itself. The copy arrives owned by root, with the folder store's private file modes,
   so hand it to the container's user (`literate`) before importing.
   ```bash
   prod="docker compose -f compose.prod.yaml --env-file .env.prod"
   $prod exec -T web mkdir -p /tmp/import
   $prod cp ~/import/<slug> web:/tmp/import/
   $prod exec -T -u root web chown -R literate /tmp/import
   $prod exec -T web python -m literate_server importproject /tmp/import/<slug> --owner <username>
   $prod exec -T -u root web rm -rf /tmp/import
   ```
   It prints the stage and what was copied (papers, files, document versions, log records).
   `--owner` needs an existing account (`adduser` first). Without it, only admins see the project
   until `addmember` gives it an owner.

The import is all or nothing. If anything fails, it leaves no project and no files, and says why.
A slug already on the server is refused: `--slug <new-slug>` imports it under another name. The
calibration and spot-check samples are drawn by slug, so under a new name they can pick other
papers, and the command says so. Projects with withdrawn attachments are refused, naming them.
The import is recorded in "Who did what" (`activity`).

### The admin page

`https://<your host>/admin/` (H12-5a) is Django's admin site, for admins only: an active account
made with `createsuperuser` or `adduser --admin` (any other account is sent back to its log-in
form). It lists and manages:

- **Users**: add an account (names kept for the agents, such as `agent`, `system` or `…-agent`, are
  refused), set a password ("Reset password" on the user's page), deactivate one (untick
  "Active"; prefer this to deleting, which also deletes the person's memberships). An account that
  is the only active owner of a project can be neither deleted nor deactivated: the page names
  the projects, and you make someone else an owner there first (under Members).
- **Members**: who is on which project in which role; filter by project and role, add, change a
  role, remove. A project's last active owner can be neither demoted nor removed.
- **Activity**: the who-did-what record below, searchable by username and filterable by kind and
  date; read-only, even for admins.
- **Login failures**: the counted wrong passwords; delete a name's `user:<name>` and
  `pair:<name>@<address>` rows to unlock that account (see "Log-in limits" above).
- **Feedback**: the comments people send with the Feedback button in the web UI's header (H12-5b),
  newest first, with who sent it, its kind (problem, idea, other), the project and page they were
  on, and the start of the text; filter by status, kind and project, search the text and username.
  Open one to read it all and set its status (`new`, `read`, `done`); nothing else can be changed,
  and feedback cannot be added here. A person may send 20 an hour. An account that has sent
  feedback cannot be deleted (deactivate it instead, or delete its feedback first).

Every add, change and delete made there is itself recorded in the activity record (kind `admin`,
the model and object, never the values or a password). The page's styles are served by the server
itself (`/static/`); nothing needs collecting or configuring. In development (`make web`) the Vite
server passes `/admin` and `/static` on to Django, as it does `/api`.

### Who did what

The server records who did what in its `activity` table (H12-4b): every write under `/api`, each
log-in (success, failure, refusal; the admin page's too) and log-out, each `adduser` and
`addmember`, and each change made in the admin page, with the time,
the username, the client address, the project, the method and route and the status. Never a
request body, a password, an API key or a paper's text. Read it in the admin page (above), or with
```bash
docker compose -f compose.prod.yaml --env-file .env.prod exec web \
  python -m literate_server activity --user dana --since 2026-12-01 --limit 50
```
(`--project <slug>` filters by project; newest first, 100 rows unless `--limit`). For the
`adduser` and `addmember` rows the username is the account the command acted on, not who ran it: the
commands run in a shell on the server, with no log-in. Rows older than
`LITERATE_ACTIVITY_DAYS` days (default 365; set it in the `.env` file to change it) are deleted by
`python -m literate_server pruneactivity`: add it to the cron table of section 5, for example
`30 2 * * * cd /opt/literate && docker compose -f compose.prod.yaml --env-file .env.prod exec -T web python -m literate_server pruneactivity >> /var/log/literate-prune-prod.log 2>&1`.

## 5. Backups to S3

`scripts/backup.sh` dumps the stack's database (`pg_dump -Fc`), archives its file volume
(`/var/lib/literate/files`), writes `manifest.json` and `SHA256SUMS`, and uploads those four files
to `s3://<bucket>/<env>/<YYYYMMDDTHHMMSSZ>/`. The stack keeps running. The script prints where the
backup went.

Run a backup by hand and look at it:
```bash
scripts/backup.sh --env prod --bucket <your-backup-bucket>
aws s3 ls --recursive s3://<your-backup-bucket>/prod/ | tail -4
```

Install a nightly cron job (`crontab -e`, times in UTC). The `PATH` line is required: cron runs
jobs with `PATH=/usr/bin:/bin`, where neither the snap's `aws` (`/snap/bin`) nor a `docker` installed
under `/usr/local/bin` is found, and the backup would fail every night although it works by hand.
```cron
PATH=/usr/local/bin:/usr/bin:/bin:/snap/bin
15 3 * * * cd /opt/literate && scripts/backup.sh --env prod --bucket <your-backup-bucket> >> /var/log/literate-backup-prod.log 2>&1
45 3 * * * cd /opt/literate && scripts/backup.sh --env staging --bucket <your-backup-bucket> >> /var/log/literate-backup-staging.log 2>&1
```
Each stack has its own log, so a failed production backup is not hidden by staging's success half
an hour later. Both files must be writable by the deploy user (`sudo touch` them, then `chown`).
In each log, a good night ends with the line the script prints last,
`s3://<bucket>/<env>/<timestamp>`. Anything else as the last line for that night (an "error:" line, or a message from `docker`, `pg_dump` or
`aws`) means there is no backup. A line "warning: files changed while they were archived" is normal
on a busy server.

**The morning after installing the cron job, confirm that the scheduled run reached the bucket**
(`aws s3 ls s3://<your-backup-bucket>/prod/` shows a folder with last night's time), not only that
the backup works when you run it by hand. Nothing alerts you when a backup fails: read the log, or
the bucket's listing, once a week until alerting exists.

`--local-dir DIR` keeps the backup in a folder instead of uploading it. `BACKUP_BUCKET` in the
environment is used only when neither `--bucket` nor `--local-dir` is given.

## 6. Restore and copy production → staging

### Restore a backup from S3
`scripts/restore.sh` downloads the backup and checks it against `SHA256SUMS`, checks that the
database answers, and only then stops `web` and `worker`, replaces the database and the file
volume, runs the migrations and starts `web` and `worker` again. Everything in the stack since the
backup is lost.

```bash
# Staging
scripts/restore.sh --env staging \
  --s3 s3://<your-backup-bucket>/staging/<timestamp>

# Production: take a fresh backup of what is there first, then restore with the flag
scripts/backup.sh --env prod --bucket <your-backup-bucket>
scripts/restore.sh --env prod \
  --s3 s3://<your-backup-bucket>/prod/<timestamp> \
  --confirm-production
```

- `--confirm-production` is needed whenever the stack being overwritten is production, whatever
  `--env` says: the script asks Compose what the compose file and env file describe.
- If the restore stops with "the restore did not finish", `web` and `worker` are stopped and the
  database or the files may be empty. Fix what the error names and run the same restore again. Do
  not start `web` and `worker` by hand in between.
- Rehearse a restore into staging after the first backup, and again every few months: a backup
  that has never been restored is not yet a backup.

### Copy production into staging
`scripts/copy-prod-to-staging.sh` dumps production while it keeps running and restores the dump into
staging. Staging keeps its own `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`, Redis and API keys.
```bash
scripts/copy-prod-to-staging.sh --yes-overwrite-staging
```
- Staging's data is replaced, including its accounts.
- A job that was queued in production at that moment is ended as failed in staging
  (`python -m literate_server failqueuedjobs`, run by the restore), so it does not run there on
  staging's API keys. The checkpoint it was drafting shows as failed with the reason "not run:
  this job was queued on the stack this data was copied from": run it again in staging if you
  need it.
- The script refuses a staging target that is in fact a production stack.

## 7. Updating and rolling back

### Update (test on staging first)
Step 1: build the release and put it on staging.
```bash
cd /opt/literate
git rev-parse HEAD            # write this down: it is the commit to go back to
git fetch origin && git checkout <release-tag-or-sha>

# Keep the previous image tags for a fast roll back
docker tag literate:prod literate:prod-prev
docker tag literate:staging literate:staging-prev

docker build -t literate:staging .
docker compose -f compose.staging.yaml --env-file .env.staging up -d --wait
curl -sf https://staging.<domain>/api/health && echo " staging answers"
docker compose -f compose.staging.yaml --env-file .env.staging ps worker
docker compose -f compose.staging.yaml --env-file .env.staging logs --tail=20 worker
```
**Stop here if `up` failed, "staging answers" was not printed, or the worker is `Restarting` or its
log does not end with `celery@… ready.`**, and look at the logs (section 8).
Otherwise open `https://staging.<domain>` and try the release.

Step 2: back up production, then promote the image that staging ran.
```bash
scripts/backup.sh --env prod --bucket <your-backup-bucket>
docker tag literate:staging literate:prod
docker compose -f compose.prod.yaml --env-file .env.prod up -d --wait
curl -sf https://app.<domain>/api/health && echo " production answers"
```

### Roll back
Go back to the commit you wrote down as well as the image, so the compose files and scripts match
the image that runs:
```bash
cd /opt/literate
git checkout <the-commit-you-wrote-down>
docker tag literate:prod-prev literate:prod
docker compose -f compose.prod.yaml --env-file .env.prod up -d --wait
```
If the release included a database migration the old code cannot run with, also restore the backup
taken in step 2 with `scripts/restore.sh --env prod --s3 ... --confirm-production`.

## 8. Logs

```bash
docker compose -f compose.prod.yaml --env-file .env.prod logs -f --tail=100 web worker
docker compose -f deploy/caddy/compose.yaml --env-file deploy/caddy/.env logs -f --tail=100 caddy
```

## 9. Local rehearsal (without AWS)

The kit can be rehearsed on a laptop with Docker, with the production compose file under a
throwaway project name: a backup to a local folder and a restore from it. `COMPOSE_PROJECT_NAME`
overrides the `name:` in the compose file, so the rehearsal's containers and volumes are its own.
Do not run it on the server itself.

```bash
docker build -t literate:rehearsal .
docker network create literate-proxy

cat > /tmp/literate-rehearsal.env <<'EOF'
LITERATE_IMAGE=literate:rehearsal
LITERATE_ENV_FILE=/tmp/literate-rehearsal.env
POSTGRES_PASSWORD=rehearsal-only
DJANGO_SECRET_KEY=rehearsal-only-not-a-real-key
DJANGO_ALLOWED_HOSTS=app.localhost
EOF
export COMPOSE_PROJECT_NAME=literate-rehearsal

docker compose -f compose.prod.yaml --env-file /tmp/literate-rehearsal.env up -d --wait
scripts/backup.sh --env prod --env-file /tmp/literate-rehearsal.env --local-dir /tmp/literate-backup
```
The first restore below is refused, because the stack is production; the second goes through:
```bash
scripts/restore.sh --env prod --env-file /tmp/literate-rehearsal.env --from /tmp/literate-backup
scripts/restore.sh --env prod --env-file /tmp/literate-rehearsal.env --from /tmp/literate-backup \
  --confirm-production

# Clean up
docker compose -f compose.prod.yaml --env-file /tmp/literate-rehearsal.env down -v
docker network rm literate-proxy
unset COMPOSE_PROJECT_NAME
rm -rf /tmp/literate-rehearsal.env /tmp/literate-backup
```

To rehearse the S3 path, run a MinIO container, set `S3_ENDPOINT_URL` to its address and pass
`--bucket` and `--s3` instead of `--local-dir` and `--from`. To see the web UI through Caddy, start
`deploy/caddy/compose.yaml` with `LITERATE_DOMAIN=localhost` and `ACME_EMAIL` set to any address
(it refuses to start without both): Caddy makes its own certificate for
`app.localhost` (the browser will warn about it).

`pytest tests/test_deploy_kit.py tests/test_deploy_scripts.py` checks, without Docker, the rules
the compose files must keep and what the scripts do and refuse.
