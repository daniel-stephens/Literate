"""The backup and restore scripts (H11-2).

Nothing here starts Docker: the scripts are checked for syntax and for refusing what they must
refuse before they touch anything. `docs/DEPLOY.md` says how to rehearse them on a real stack.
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


def _run(script: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(ROOT / "scripts" / script), *args],
        capture_output=True,
        text=True,
        cwd=ROOT,
        timeout=30,
        check=False,
    )


@pytest.mark.parametrize("script", SCRIPTS)
def test_a_script_is_valid_bash_and_executable(script: str) -> None:
    path = ROOT / "scripts" / script
    assert path.stat().st_mode & 0o111
    checked = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True, check=False)
    assert checked.returncode == 0, checked.stderr


def test_restore_refuses_production_without_the_flag() -> None:
    result = _run("restore.sh", "--env", "prod", "--from", "/nonexistent")
    assert result.returncode == 2
    assert "refusing to overwrite production without --confirm-production" in result.stderr


def test_copy_refuses_to_overwrite_staging_without_the_flag() -> None:
    result = _run("copy-prod-to-staging.sh")
    assert result.returncode == 2
    assert "--yes-overwrite-staging" in result.stderr


def test_backup_needs_somewhere_to_put_the_backup() -> None:
    result = _run("backup.sh", "--env", "staging")
    assert result.returncode == 2
    assert "--bucket" in result.stderr and "--local-dir" in result.stderr


FAKE_DOCKER = """#!/usr/bin/env bash
# Stands in for `docker`: records each call, and answers the two that the backup reads from.
echo "$*" >> "$FAKE_LOG"
case "$*" in
  *pg_dump*) printf 'a database dump' ;;
  *"tar -C /var/lib/literate/files -czf"*) printf 'an archive of the files' ;;
  *) cat > /dev/null ;;
esac
"""
FAKE_AWS = """#!/usr/bin/env bash
echo "$*" >> "$FAKE_LOG"
"""


@pytest.fixture
def stack(tmp_path: Path) -> dict[str, str]:
    """A compose file, an env file and fake `docker` and `aws` commands that only record calls."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("docker", FAKE_DOCKER), ("aws", FAKE_AWS)):
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    (tmp_path / "compose.yaml").write_text("services: {}\n")
    (tmp_path / "env").write_text(
        "POSTGRES_USER=lit\nPOSTGRES_DB=litdb\nPOSTGRES_PASSWORD=never-read\n"
    )
    (tmp_path / "calls.log").write_text("")
    return {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "FAKE_LOG": str(tmp_path / "calls.log"),
        "compose": str(tmp_path / "compose.yaml"),
        "env_file": str(tmp_path / "env"),
        "log": str(tmp_path / "calls.log"),
    }


def _script(stack: dict[str, str], script: str, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PATH": stack["PATH"], "FAKE_LOG": stack["FAKE_LOG"]}
    env.pop("BACKUP_BUCKET", None)
    env.pop("S3_ENDPOINT_URL", None)
    return subprocess.run(
        ["bash", str(ROOT / "scripts" / script), *args],
        capture_output=True,
        text=True,
        cwd=ROOT,
        env=env,
        timeout=30,
        check=False,
    )


def _calls(stack: dict[str, str]) -> list[str]:
    return Path(stack["log"]).read_text().splitlines()


def _backup(stack: dict[str, str], target: Path) -> None:
    done = _script(
        stack,
        "backup.sh",
        *("--env", "staging", "--compose", stack["compose"], "--env-file", stack["env_file"]),
        *("--local-dir", str(target)),
    )
    assert done.returncode == 0, done.stderr


def test_backup_writes_the_dump_the_files_and_their_checksums(
    stack: dict[str, str], tmp_path: Path
) -> None:
    target = tmp_path / "backup"
    _backup(stack, target)
    assert (target / "db.dump").read_text() == "a database dump"
    assert (target / "files.tar.gz").read_text() == "an archive of the files"
    manifest = json.loads((target / "manifest.json").read_text())
    assert manifest["env"] == "staging" and manifest["database"] == "litdb"
    assert manifest["db_bytes"] == len("a database dump")
    sums = (target / "SHA256SUMS").read_text()
    assert hashlib.sha256(b"a database dump").hexdigest() in sums
    assert [line.split()[-1] for line in sums.splitlines()] == [
        "db.dump",
        "files.tar.gz",
        "manifest.json",
    ]
    dump, archive = _calls(stack)
    assert f"-f {stack['compose']} --env-file {stack['env_file']} exec -T db pg_dump" in dump
    assert "-U lit -d litdb -Fc" in dump  # the user and database come from the env file
    assert "exec -T web tar" in archive
    assert "never-read" not in Path(stack["log"]).read_text()  # the password is never passed on


def test_backup_uploads_under_the_environment_and_a_timestamp(stack: dict[str, str]) -> None:
    done = _script(
        stack,
        "backup.sh",
        *("--env", "staging", "--compose", stack["compose"], "--env-file", stack["env_file"]),
        *("--bucket", "a-bucket"),
    )
    assert done.returncode == 0, done.stderr
    upload = _calls(stack)[-1]
    assert re.fullmatch(r"s3 cp --recursive \S+ s3://a-bucket/staging/\d{8}T\d{6}Z", upload)
    assert done.stdout.strip() == upload.split()[-1]  # the script prints where the backup went


def test_restore_puts_back_the_database_then_the_files_then_migrates(
    stack: dict[str, str], tmp_path: Path
) -> None:
    target = tmp_path / "backup"
    _backup(stack, target)
    Path(stack["log"]).write_text("")
    done = _script(
        stack,
        "restore.sh",
        *("--env", "staging", "--compose", stack["compose"], "--env-file", stack["env_file"]),
        *("--from", str(target)),
    )
    assert done.returncode == 0, done.stderr
    calls = [call.split(stack["env_file"] + " ", 1)[1] for call in _calls(stack)]
    assert [" ".join(call.split()[:4]) for call in calls] == [
        "stop web worker",
        "exec -T db psql",
        "exec -T db pg_restore",
        "run --rm --no-deps -T",
        "run --rm migrate",
        "up -d web worker",
    ]
    assert "DROP SCHEMA public CASCADE" in calls[1] and "-U lit -d litdb" in calls[1]
    assert "--single-transaction" in calls[2] and "--clean" not in calls[2]


def test_restore_touches_nothing_when_a_checksum_does_not_match(
    stack: dict[str, str], tmp_path: Path
) -> None:
    target = tmp_path / "backup"
    _backup(stack, target)
    (target / "db.dump").write_text("a damaged dump")
    Path(stack["log"]).write_text("")
    done = _script(
        stack,
        "restore.sh",
        *("--env", "staging", "--compose", stack["compose"], "--env-file", stack["env_file"]),
        *("--from", str(target)),
    )
    assert done.returncode != 0
    assert _calls(stack) == []  # not stopped, not restored


def test_restore_of_production_needs_the_flag_even_with_a_good_backup(
    stack: dict[str, str], tmp_path: Path
) -> None:
    target = tmp_path / "backup"
    _backup(stack, target)
    Path(stack["log"]).write_text("")
    args = ("--compose", stack["compose"], "--env-file", stack["env_file"], "--from", str(target))
    refused = _script(stack, "restore.sh", "--env", "prod", *args)
    assert refused.returncode == 2 and _calls(stack) == []
    allowed = _script(stack, "restore.sh", "--env", "prod", "--confirm-production", *args)
    assert allowed.returncode == 0, allowed.stderr
    assert len(_calls(stack)) == 6


def test_copy_backs_up_production_and_restores_only_into_staging(
    stack: dict[str, str], tmp_path: Path
) -> None:
    prod_env = tmp_path / "env.prod"
    prod_env.write_text("POSTGRES_USER=lit\nPOSTGRES_DB=litdb\n")
    done = _script(
        stack,
        "copy-prod-to-staging.sh",
        "--yes-overwrite-staging",
        *("--prod-compose", stack["compose"], "--prod-env", str(prod_env)),
        *("--staging-compose", stack["compose"], "--staging-env", stack["env_file"]),
    )
    assert done.returncode == 0, done.stderr
    calls = _calls(stack)
    on_prod = [call for call in calls if f"--env-file {prod_env} " in call]
    assert len(on_prod) == 2 and all(" exec -T " in call for call in on_prod)  # two reads
    assert "pg_dump" in on_prod[0] and "tar -C /var/lib/literate/files -czf" in on_prod[1]
    assert len(calls) == 8 and calls[:2] == on_prod  # everything after is on staging
