"""The backup, restore and copy-production-to-staging scripts (issue #526, H11-2).

The real scripts run here against stand-ins for `docker` and `aws` put first on `PATH`: the
`docker` one records each call and answers the few the scripts read from; the `aws` one copies
between local folders, with a folder standing in for the bucket. Nothing starts Docker or reaches
a network.
"""

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ("backup.sh", "restore.sh", "copy-prod-to-staging.sh")

FAKE_DOCKER = """#!/usr/bin/env bash
# Records each call. `config` answers with the stack FAKE_STACKS names for the env file; a call
# matching FAKE_FAIL fails.
echo "$*" | tr '\\n' ' ' >> "$FAKE_LOG"; echo >> "$FAKE_LOG"  # one line a call
if [[ -n "${FAKE_FAIL:-}" && "$*" == *"$FAKE_FAIL"* ]]; then echo "docker: it broke" >&2; exit 1; fi
case "$*" in
  *" config")
    name=literate-staging; env=staging
    if [[ "$*" == *"$FAKE_PROD_ENV_FILE "* ]]; then name=literate-prod; env=production; fi
    printf 'name: %s\\nservices:\\n  web:\\n    environment:\\n' "$name"
    printf '      LITERATE_ENV: %s\\n' "$env" ;;
  *pg_dump*) printf 'a database dump' ;;
  *"tar -C /var/lib/literate/files -czf"*) printf 'an archive of the files' ;;
  *) cat > /dev/null ;;
esac
"""
FAKE_AWS = """#!/usr/bin/env bash
# `aws s3 cp [--recursive] SRC DEST [--endpoint-url URL]`, with s3://… kept under $FAKE_S3.
echo "$*" >> "$FAKE_LOG"
[[ "$1 $2" == "s3 cp" ]] || { echo "aws: unexpected $*" >&2; exit 2; }
shift 2
recursive=0
if [[ "$1" == "--recursive" ]]; then recursive=1; shift; fi
src="${1/#s3:\\/\\//$FAKE_S3/}"; dest="${2/#s3:\\/\\//$FAKE_S3/}"
if [[ "$recursive" -eq 1 ]]; then
  mkdir -p "$dest"
  if [[ -d "$src" ]]; then cp -R "$src"/. "$dest"/; fi  # like S3, an empty prefix copies nothing
else
  mkdir -p "$(dirname "$dest")" && cp "$src" "$dest"
fi
"""


class Stack:
    """A folder with a compose file, env files, the stand-ins and the log of their calls."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.bucket = root / "s3"
        self.log = root / "calls.log"
        self.compose = str(root / "compose.yaml")
        self.staging_env = str(root / "env.staging")
        self.prod_env = str(root / "env.prod")
        bin_dir = root / "bin"
        bin_dir.mkdir()
        for name, body in (("docker", FAKE_DOCKER), ("aws", FAKE_AWS)):
            (bin_dir / name).write_text(body)
            (bin_dir / name).chmod(0o755)
        Path(self.compose).write_text("services: {}\n")
        Path(self.staging_env).write_text("POSTGRES_PASSWORD=never-read\n")
        Path(self.prod_env).write_text("POSTGRES_PASSWORD=never-read-either\n")
        self.log.write_text("")
        self.environ = {
            **{
                k: v for k, v in os.environ.items() if k not in ("BACKUP_BUCKET", "S3_ENDPOINT_URL")
            },
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "FAKE_LOG": str(self.log),
            "FAKE_S3": str(self.bucket),
            "FAKE_PROD_ENV_FILE": self.prod_env,
        }

    def run(self, script: str, *args: str, **environ: str) -> subprocess.CompletedProcess[str]:
        """Run one of the scripts with the stand-ins on PATH."""
        return subprocess.run(
            ["bash", str(ROOT / "scripts" / script), *args],
            capture_output=True,
            text=True,
            cwd=ROOT,
            env={**self.environ, **environ},
            timeout=30,
            check=False,
        )

    def on(self, env: str) -> tuple[str, ...]:
        """The arguments naming the staging or the production stack."""
        env_file = self.prod_env if env == "prod" else self.staging_env
        return ("--env", env, "--compose", self.compose, "--env-file", env_file)

    def calls(self, clear: bool = False) -> list[str]:
        """The stand-ins' calls so far, without the read-only `config` questions."""
        lines = [line.rstrip() for line in self.log.read_text().splitlines()]
        calls = [line for line in lines if not line.endswith(" config")]
        if clear:
            self.log.write_text("")
        return calls

    def changes(self) -> list[str]:
        """The docker calls that change a stack: everything but `exec … select 1` and `config`."""
        return [c for c in self.calls() if "compose" in c and "select 1" not in c]

    def backup(self, target: Path, env: str = "staging") -> None:
        done = self.run("backup.sh", *self.on(env), "--local-dir", str(target))
        assert done.returncode == 0, done.stderr
        self.calls(clear=True)


@pytest.fixture
def stack(tmp_path: Path) -> Stack:
    return Stack(tmp_path)


RESTORE_STEPS = [
    "stop web worker",
    "exec -T db sh -c psql … DROP SCHEMA public CASCADE",
    "exec -T db sh -c pg_restore",
    "run --rm --no-deps -T web",
    "run --rm migrate",
    "up -d web worker",
]


def _steps(calls: list[str]) -> list[str]:
    """Each compose call reduced to what it does, for comparing the order."""
    marks = {
        "DROP SCHEMA": "exec -T db sh -c psql … DROP SCHEMA public CASCADE",
        "failqueuedjobs": "run --rm --no-deps -T web … failqueuedjobs",
        "pg_restore": "exec -T db sh -c pg_restore",
        "run --rm --no-deps -T web": "run --rm --no-deps -T web",
    }
    steps = []
    for call in calls:
        action = call.split(" --env-file ", 1)[1].split(" ", 1)[1]
        steps.append(next((step for mark, step in marks.items() if mark in action), action))
    return steps


@pytest.mark.parametrize("script", SCRIPTS)
def test_a_script_is_valid_bash_and_executable_and_explains_itself(script: str) -> None:
    path = ROOT / "scripts" / script
    assert path.stat().st_mode & 0o111
    checked = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True, check=False)
    assert checked.returncode == 0, checked.stderr
    usage = subprocess.run(
        ["bash", str(path), "--help"], capture_output=True, text=True, check=False
    )
    assert usage.returncode == 0 and "Usage:" in usage.stdout
    assert not usage.stdout.rstrip().endswith(":")  # no heading left with nothing under it
    for option in re.findall(r"^\s+(--[a-z-]+)\)", path.read_text(), re.MULTILINE):
        assert option in usage.stdout, option


def test_backup_writes_the_dump_the_files_and_their_checksums(stack: Stack, tmp_path: Path) -> None:
    target = tmp_path / "backup"
    done = stack.run("backup.sh", *stack.on("staging"), "--local-dir", str(target))
    assert done.returncode == 0, done.stderr
    assert (target / "db.dump").read_text() == "a database dump"
    assert (target / "files.tar.gz").read_text() == "an archive of the files"
    manifest = json.loads((target / "manifest.json").read_text())
    assert manifest["env"] == "staging" and manifest["db_bytes"] == len("a database dump")
    sums = (target / "SHA256SUMS").read_text()
    assert hashlib.sha256(b"a database dump").hexdigest() in sums
    assert [line.split()[-1] for line in sums.splitlines()] == [
        "db.dump",
        "files.tar.gz",
        "manifest.json",
    ]
    dump, archive = stack.calls()
    assert f"-f {stack.compose} --env-file {stack.staging_env} exec -T db sh -c pg_dump" in dump
    # the user and the database are the db container's own; the env file's values are not read
    assert '-U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' in dump
    assert "exec -T web sh -c tar -C /var/lib/literate/files -czf - ." in archive
    assert "never-read" not in stack.log.read_text()


def test_backup_survives_files_changing_under_tar_but_not_a_failed_tar() -> None:
    script = (ROOT / "scripts/backup.sh").read_text()
    inner = script[script.index("'tar -C") + 1 : script.index('exit "$rc"\'') + len('exit "$rc"')]

    def tar_exits(code: int) -> subprocess.CompletedProcess[str]:
        fake = f"tar() {{ return {code}; }}\n"
        return subprocess.run(
            ["sh", "-c", fake + inner], capture_output=True, text=True, check=False
        )

    assert tar_exits(0).returncode == 0 and tar_exits(0).stderr == ""
    changed = tar_exits(1)  # GNU tar: a file changed or vanished while it was read
    assert changed.returncode == 0 and "files changed while they were archived" in changed.stderr
    assert tar_exits(2).returncode == 2


def test_backup_uploads_only_its_four_files_under_the_environment_and_a_timestamp(
    stack: Stack,
) -> None:
    done = stack.run(
        "backup.sh", *stack.on("staging"), "--bucket", "a-bucket", S3_ENDPOINT_URL="http://minio"
    )
    assert done.returncode == 0, done.stderr
    dest = done.stdout.strip()  # the script prints where the backup went
    assert re.fullmatch(r"s3://a-bucket/staging/\d{8}T\d{6}Z", dest)
    uploads = stack.calls()[2:]
    assert [u.split()[3].rsplit("/", 1)[1] for u in uploads] == [
        "db.dump",
        "files.tar.gz",
        "manifest.json",
        "SHA256SUMS",
    ]
    assert all(u.endswith("--endpoint-url http://minio") for u in uploads)
    stored = stack.bucket / dest.removeprefix("s3://")
    assert sorted(p.name for p in stored.iterdir()) == [
        "SHA256SUMS",
        "db.dump",
        "files.tar.gz",
        "manifest.json",
    ]


def test_backup_bucket_from_the_environment_is_only_a_default(stack: Stack, tmp_path: Path) -> None:
    local = stack.run(
        "backup.sh",
        *stack.on("staging"),
        *("--local-dir", str(tmp_path / "backup")),
        BACKUP_BUCKET="cron-bucket",
    )
    assert local.returncode == 0, local.stderr
    assert not any(call.startswith("s3 ") for call in stack.calls())  # kept local: no upload
    by_default = stack.run("backup.sh", *stack.on("staging"), BACKUP_BUCKET="cron-bucket")
    assert by_default.stdout.startswith("s3://cron-bucket/staging/")
    both = stack.run("backup.sh", *stack.on("staging"), "--bucket", "b", "--local-dir", "d")
    assert both.returncode == 2 and "not both" in both.stderr
    neither = stack.run("backup.sh", *stack.on("staging"))
    assert neither.returncode == 2
    assert "--bucket" in neither.stderr and "--local-dir" in neither.stderr


def test_restore_puts_back_the_database_then_the_files_then_migrates(
    stack: Stack, tmp_path: Path
) -> None:
    stack.backup(tmp_path / "backup")
    done = stack.run("restore.sh", *stack.on("staging"), "--from", str(tmp_path / "backup"))
    assert done.returncode == 0, done.stderr
    calls = stack.calls()
    assert "select 1" in calls[0]  # the database answers before anything is stopped
    assert _steps(calls[1:]) == RESTORE_STEPS
    restore = calls[3]
    assert "--single-transaction" in restore and "--clean" not in restore
    assert '-U "$POSTGRES_USER" -d "$POSTGRES_DB"' in restore
    assert "failqueuedjobs" not in stack.log.read_text()  # a plain restore keeps the queued jobs


def test_backup_to_the_bucket_then_restore_from_it(stack: Stack) -> None:
    backed_up = stack.run("backup.sh", *stack.on("staging"), "--bucket", "a-bucket")
    dest = backed_up.stdout.strip()
    stack.calls(clear=True)
    done = stack.run(
        "restore.sh", *stack.on("staging"), "--s3", dest, S3_ENDPOINT_URL="http://minio"
    )
    assert done.returncode == 0, done.stderr
    calls = stack.calls()
    assert re.fullmatch(rf"s3 cp --recursive {dest} \S+ --endpoint-url http://minio", calls[0])
    assert _steps(calls[2:]) == RESTORE_STEPS
    plain = stack.run("restore.sh", *stack.on("staging"), "--s3", dest)
    assert plain.returncode == 0 and "--endpoint-url" not in stack.calls()[len(calls)]


def test_restore_from_the_bucket_refuses_a_damaged_or_missing_backup(stack: Stack) -> None:
    dest = stack.run("backup.sh", *stack.on("staging"), "--bucket", "a-bucket").stdout.strip()
    stack.calls(clear=True)
    missing = stack.run("restore.sh", *stack.on("staging"), "--s3", "s3://a-bucket/staging/none")
    assert missing.returncode == 1 and "the backup has no db.dump" in missing.stderr
    (stack.bucket / dest.removeprefix("s3://") / "files.tar.gz").write_text("damaged in the bucket")
    damaged = stack.run("restore.sh", *stack.on("staging"), "--s3", dest)
    assert damaged.returncode == 1
    assert "does not match its checksums; nothing was changed" in damaged.stderr
    assert stack.changes() == []


def test_restore_touches_nothing_when_a_checksum_does_not_match(
    stack: Stack, tmp_path: Path
) -> None:
    stack.backup(tmp_path / "backup")
    (tmp_path / "backup" / "db.dump").write_text("a damaged dump")
    done = stack.run("restore.sh", *stack.on("staging"), "--from", str(tmp_path / "backup"))
    assert done.returncode == 1
    assert stack.calls() == []  # not asked, not stopped, not restored


def test_restore_stops_nothing_when_the_database_does_not_answer(
    stack: Stack, tmp_path: Path
) -> None:
    stack.backup(tmp_path / "backup")
    done = stack.run(
        "restore.sh", *stack.on("staging"), "--from", str(tmp_path / "backup"), FAKE_FAIL="select 1"
    )
    assert done.returncode == 1 and "nothing was changed" in done.stderr
    assert stack.changes() == []


def test_a_restore_that_fails_midway_says_what_state_the_stack_is_in(
    stack: Stack, tmp_path: Path
) -> None:
    stack.backup(tmp_path / "backup")
    done = stack.run(
        "restore.sh",
        *stack.on("staging"),
        "--from",
        str(tmp_path / "backup"),
        FAKE_FAIL="pg_restore",
    )
    assert done.returncode == 1
    assert "web and worker of" in done.stderr and "are STOPPED" in done.stderr
    assert "run the restore again" in done.stderr
    assert _steps(stack.calls()[1:]) == RESTORE_STEPS[:3]  # nothing after the failed step
    assert "Restore complete" not in done.stderr


def test_production_is_never_overwritten_without_the_flag(stack: Stack, tmp_path: Path) -> None:
    stack.backup(tmp_path / "backup")
    source = ("--from", str(tmp_path / "backup"))
    # by its label, and before the backup is even looked at
    labelled = stack.run("restore.sh", "--env", "prod", "--from", "/nonexistent")
    assert labelled.returncode == 2
    assert "refusing to overwrite production without --confirm-production" in labelled.stderr
    # by what the files describe, whatever --env says
    prod_files = ("--compose", stack.compose, "--env-file", stack.prod_env)
    mislabelled = stack.run("restore.sh", "--env", "staging", *prod_files, *source)
    assert mislabelled.returncode == 2
    assert "refusing to overwrite production" in mislabelled.stderr
    # and when Compose cannot say what the files describe
    unknown = stack.run("restore.sh", *stack.on("staging"), *source, FAKE_FAIL=" config")
    assert unknown.returncode == 1 and "could not read" in unknown.stderr
    assert stack.calls() == []
    allowed = stack.run("restore.sh", *stack.on("prod"), "--confirm-production", *source)
    assert allowed.returncode == 0, allowed.stderr
    assert _steps(stack.calls()[1:]) == RESTORE_STEPS


def test_copy_reads_production_and_writes_only_to_staging(stack: Stack) -> None:
    refused = stack.run("copy-prod-to-staging.sh")
    assert refused.returncode == 2 and "--yes-overwrite-staging" in refused.stderr
    assert stack.calls() == []
    args = ("--prod-compose", stack.compose, "--prod-env", stack.prod_env)
    staging = ("--staging-compose", stack.compose, "--staging-env", stack.staging_env)
    done = stack.run(
        "copy-prod-to-staging.sh", "--yes-overwrite-staging", *args, *staging, BACKUP_BUCKET="cron"
    )
    assert done.returncode == 0, done.stderr
    calls = stack.calls()
    on_prod = [call for call in calls if f"--env-file {stack.prod_env} " in call]
    assert len(on_prod) == 2 and all(" exec -T " in call for call in on_prod)  # two reads
    assert "pg_dump" in on_prod[0] and "tar -C /var/lib/literate/files -czf" in on_prod[1]
    assert calls[:2] == on_prod  # everything after is on staging
    assert not any(call.startswith("s3 ") for call in calls)  # the dump is not uploaded anywhere
    # production's queued jobs are failed before staging's worker starts
    assert _steps(calls[3:]) == [
        *RESTORE_STEPS[:5],
        "run --rm --no-deps -T web … failqueuedjobs",
        RESTORE_STEPS[5],
    ]
    # through the server's own command, not SQL on the rows (#532)
    assert calls[-2].endswith("run --rm --no-deps -T web python -m literate_server failqueuedjobs")
    assert "UPDATE jobs" not in stack.log.read_text()


def test_copy_refuses_a_staging_target_that_is_production(stack: Stack) -> None:
    done = stack.run(
        "copy-prod-to-staging.sh",
        "--yes-overwrite-staging",
        *("--prod-compose", stack.compose, "--prod-env", stack.prod_env),
        *("--staging-compose", stack.compose, "--staging-env", stack.prod_env),
    )
    assert done.returncode == 2 and "is a production stack" in done.stderr
    assert stack.calls() == []  # production was not even dumped
