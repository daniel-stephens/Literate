"""`docs/DEPLOY.md` covers every step an operator needs and matches the kit (issue #535, H11-3).

The guide is prose, so these check what can go stale: the steps it must have, the files and
script options its commands name, and that the env files it shows satisfy the server's settings.
"""

import re
from pathlib import Path

from literate_server.config import load

ROOT = Path(__file__).resolve().parents[1]
GUIDE = (ROOT / "docs/DEPLOY.md").read_text()
COMMANDS = "\n".join(re.findall(r"```(?:bash|cron)\n(.*?)```", GUIDE, re.DOTALL))


def test_the_guide_covers_every_operator_step() -> None:
    # SPEC §7 H11-3: EC2 size, security group, Docker, the .env files, first start, migrations,
    # the first admin user, backup, update and roll back, rehearsed locally
    for step in (
        "### EC2 instance",
        "### Security group",
        "Install Docker Engine",
        "## 3. Environment files",
        "## 4. Build and first start",
        "runs `migrate` automatically",
        "### Create the first admin user",
        "## 5. Backups to S3",
        "### Restore a backup from S3",
        "### Copy production into staging",
        "### Update (test on staging first)",
        "### Roll back",
        "## 9. Local rehearsal",
    ):
        assert step in GUIDE, step


def test_the_admin_user_step_says_logins_are_in() -> None:
    step = GUIDE[GUIDE.index("### Create the first admin user") : GUIDE.index("## 5.")]
    assert "Coming with #520" not in step and "every api route needs a login" in step.lower()
    assert "createsuperuser" in step and "adduser" in step


def test_the_commands_name_files_and_options_that_exist() -> None:
    for path in set(
        re.findall(r"(?:compose\.\w+\.yaml|deploy/caddy/[\w.]+|scripts/[\w-]+\.sh)", GUIDE)
    ):
        if path != "deploy/caddy/.env":  # the operator writes that one
            assert (ROOT / path).is_file(), path
    for script in ("backup.sh", "restore.sh", "copy-prod-to-staging.sh"):
        known = set(
            re.findall(r"^\s+(--[a-z0-9-]+)\)", (ROOT / "scripts" / script).read_text(), re.M)
        )
        for line in COMMANDS.replace("\\\n", " ").splitlines():
            if f"scripts/{script}" in line:
                used = set(
                    re.findall(r"(?<=\s)--[a-z0-9-]+", line.split(f"scripts/{script}", 1)[1])
                )
                assert used <= known, (script, used - known)
    # no shell variable holds a command's options: zsh would pass it as one argument
    assert "$R" not in COMMANDS and not re.search(r"scripts/[\w-]+\.sh \$", COMMANDS)
    # and no command line carries a trailing comment, which an interactive zsh passes on
    for line in COMMANDS.splitlines():
        if line.startswith("scripts/"):
            assert " #" not in line, line


def test_the_cron_jobs_can_find_docker_and_the_aws_cli() -> None:
    cron = re.search(r"```cron\n(.*?)```", GUIDE, re.DOTALL)
    assert cron
    first, *jobs = cron[1].splitlines()
    assert first.startswith("PATH=") and "/snap/bin" in first.split(":")
    assert "/usr/local/bin" in first and len(jobs) == 2
    logs = [job.split(">> ")[1].split()[0] for job in jobs]
    assert len(set(logs)) == 2  # one log a stack: staging's success does not hide a failed prod
    assert "confirm that the scheduled run reached the bucket" in GUIDE


def test_an_update_stops_between_staging_and_production() -> None:
    update = GUIDE[GUIDE.index("### Update") : GUIDE.index("### Roll back")]
    blocks = re.findall(r"```bash\n(.*?)```", update, re.DOTALL)
    assert len(blocks) == 2  # pasting the first cannot promote to production
    assert "compose.prod.yaml" not in blocks[0] and "literate:prod\n" not in blocks[0]
    assert "Stop here" in update
    assert all("up -d --wait" in block for block in blocks)
    assert "logs --tail=20 worker" in blocks[0]  # --wait does not prove the worker is well
    rollback = GUIDE[GUIDE.index("### Roll back") : GUIDE.index("## 8.")]
    assert "git checkout" in rollback and "literate:prod-prev" in rollback


def test_every_compose_command_passes_the_env_file() -> None:
    # Compose fills POSTGRES_PASSWORD in from --env-file; without it the command stops
    lines = [
        line for line in COMMANDS.replace("\\\n", " ").splitlines() if "docker compose" in line
    ]
    assert len(lines) >= 10
    for line in lines:
        assert "--env-file" in line, line


def test_the_env_files_shown_satisfy_the_servers_settings() -> None:
    for name, env in ((".env.prod", "production"), (".env.staging", "staging")):
        block = re.search(rf"### `{re.escape(name)}`\n```bash\n(.*?)```", GUIDE, re.DOTALL)
        assert block, name
        shown = dict(
            line.split("=", 1) for line in block[1].splitlines() if "=" in line and line[0] != "#"
        )
        assert shown["LITERATE_ENV_FILE"] == name
        # no database setting since the connectors were taken out (#974)
        assert not [key for key in shown if key.endswith("_SEARCH") or key == "IEEE_API_KEY"]
        # what compose adds to the file's values (compose.<env>.yaml), then the server's own check
        environ = {**shown, "LITERATE_ENV": env, "REDIS_URL": "redis://redis:6379/0"}
        environ["DATABASE_URL"] = "postgres://literate:x@db:5432/literate"
        assert load(environ).env == env
        # placeholders only: nothing that looks like a real secret is written in the guide
        for key in ("POSTGRES_PASSWORD", "DJANGO_SECRET_KEY"):
            assert re.fullmatch(r"<[a-z-]+>", shown[key]), key
        if name == ".env.prod":  # the server bills no one: own models only, no server key (#990)
            assert shown["LITERATE_SERVER_MODELS"] == "off" and "OPENAI_API_KEY" not in shown
        else:
            assert re.fullmatch(r"<[a-z-]+>", shown["OPENAI_API_KEY"]), name


def test_the_password_advice_is_url_safe() -> None:
    assert "openssl rand -hex 32" in GUIDE and "DATABASE_URL" in GUIDE
