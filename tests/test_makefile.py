"""The Makefile is the PR gate; these tests pin what `make check` runs (issue #1, H0-1)."""

import re
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MAKEFILE = (ROOT / "Makefile").read_text()


def _recipe(target: str) -> str:
    """Return the recipe lines of a Makefile target."""
    match = re.search(rf"^{target}:[^\n]*\n((?:\t[^\n]*\n)*)", MAKEFILE, re.MULTILINE)
    assert match, f"target {target!r} not found"
    return match.group(1)


def _prerequisites(target: str) -> list[str]:
    match = re.search(rf"^{target}:([^\n]*)", MAKEFILE, re.MULTILINE)
    assert match, f"target {target!r} not found"
    return match.group(1).split()


def test_check_target_runs_all_four_tools_and_the_web_ui() -> None:
    order = _prerequisites("check")
    assert order == ["format", "lint", "type", "test", "web-check"]
    assert "ruff format --check" in _recipe("format")
    assert "ruff check" in _recipe("lint")
    assert "mypy src" in _recipe("type")
    assert "pytest" in _recipe("test")


def test_check_does_not_run_eval() -> None:
    assert "eval" not in _prerequisites("check")
    for target in ("format", "lint", "type", "test", "web-check"):
        assert "eval" not in _recipe(target)


def test_e2e_is_its_own_target_outside_check() -> None:
    # H9-3: the browser tests need a browser and two servers; `make check` never runs them
    assert "e2e" not in _prerequisites("check")
    for target in ("format", "lint", "type", "test", "web-check"):
        assert "playwright" not in _recipe(target)
    assert "npx playwright test" in _recipe("e2e")
    config = (ROOT / "web" / "playwright.config.ts").read_text()
    # H10-6a: the Django server, started by scripts/e2e_server.py on the fake runtime
    assert "scripts/e2e_server.py" in config and "literate serve" not in config
    launcher = (ROOT / "scripts" / "e2e_server.py").read_text()
    assert 'LITERATE_RUNTIME="fake"' in launcher and "LITERATE_FAKE_SCRIPT" in launcher
    assert "CREATE DATABASE" in launcher  # a new database, never the developer's reviews
    assert "mkdtempSync" in config  # a temporary files folder
    assert "process.env.LITERATE_API" in config  # the one setting that says where the API is


def test_web_runs_the_django_server_and_server_reads_env() -> None:
    # H10-6a: `make web` is the Django server, its worker and Vite; keys come from .env
    assert "$(MAKE) --no-print-directory server" in _recipe("web")
    assert "literate serve" not in _recipe("web")
    assert ". ./.env" in _recipe("server")


def test_web_check_runs_lint_build_and_tests() -> None:
    # AGENTS.md §3: for the web UI, `npm run lint && npm run build && npm test`
    assert "npm run lint && npm run build && npm test" in _recipe("web-check")
    assert "npm ci" in _recipe("web-setup")
    assert "web-setup" in _recipe("setup")


def test_required_targets_exist() -> None:
    for target in ("setup", "check", "test", "eval", "web"):
        assert re.search(rf"^{target}:", MAKEFILE, re.MULTILINE), target


def test_type_check_is_strict_and_tests_live_in_tests() -> None:
    config = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert config["tool"]["mypy"]["strict"] is True
    assert config["tool"]["pytest"]["ini_options"]["testpaths"] == ["tests"]


def test_eval_loads_env_and_runs_the_harness_with_the_labels() -> None:
    recipe = _recipe("eval")
    assert ". ./.env" in recipe and "LITERATE_AUTO_APPROVE=1" in recipe
    assert "-m literate eval" in recipe and '"$(EVAL_LABELS)"' in recipe
    assert re.search(r"^EVAL_LABELS \?= eval/labels/filter.yaml$", MAKEFILE, re.MULTILINE)
    assert '--protocol "$(EVAL_PROTOCOL)"' in recipe
    assert re.search(r"^EVAL_PROTOCOL \?= eval/protocol.yaml$", MAKEFILE, re.MULTILINE)
    assert re.search(
        r"^EVAL_PAPERS \?= \.\./LiteratureAgent/media/documents$", MAKEFILE, re.MULTILINE
    )


def test_the_provisional_labels_cover_every_benchmark_paper() -> None:
    import yaml

    data = yaml.safe_load((ROOT / "eval" / "labels" / "filter.yaml").read_text())
    assert data["provisional"] is True
    files = [label["file"] for label in data["labels"]]
    assert len(files) == len(set(files)) == 9
    assert all(label["decision"] in ("include", "exclude", "unsure") for label in data["labels"])
    assert all(label["reason"].strip() for label in data["labels"])


def test_test_target_starts_postgres_only_without_a_database_url() -> None:
    """H10-1: `make test` uses DATABASE_URL when set, else starts compose.dev.yaml's db service."""
    assert "$(WITH_DB)" in _recipe("test") and "pytest" in _recipe("test")
    assert "$(WITH_DB)" in _recipe("server")
    # the event stream needs ASGI: uvicorn, as in the compose files, not runserver (WSGI) (#487)
    assert "uvicorn literate_server.asgi:application" in _recipe("server")
    assert "runserver" not in _recipe("server")
    with_db = re.search(r"^WITH_DB = (.*)$", MAKEFILE, re.MULTILINE)
    assert with_db and '[ -z "$$DATABASE_URL" ]' in with_db.group(1)
    assert "scripts/dev-db.sh" in with_db.group(1) and "|| exit 1" in with_db.group(1)
    script = (ROOT / "scripts" / "dev-db.sh").read_text()
    assert "docker compose -f compose.dev.yaml" in script and "up -d --wait" in script
    assert "start Docker" in script


def _dev_db(tmp_path: Path, docker: str | None) -> subprocess.CompletedProcess[str]:
    """Run ``scripts/dev-db.sh`` with ``docker`` (a shell script body) as the only docker on the
    path, or with none. The path holds nothing but the stand-in and the two tools the script
    calls, so the machine's own docker is never run."""
    tools = tmp_path / "bin"
    tools.mkdir()
    if docker is not None:
        fake = tools / "docker"
        fake.write_text("#!/bin/sh\n" + docker)
        fake.chmod(0o755)
    for tool in ("dirname", "sed"):  # all the script needs besides docker and the shell
        found = shutil.which(tool)
        assert found is not None
        (tools / tool).symlink_to(found)
    env = {"PATH": str(tools)}  # nothing else: a real docker on the machine is never found
    script = str(ROOT / "scripts" / "dev-db.sh")
    return subprocess.run(["/bin/sh", script], capture_output=True, text=True, env=env, check=False)


def test_dev_db_prints_the_url_of_the_port_docker_published(tmp_path: Path) -> None:
    # #471: the script's own branches, with a stand-in for docker
    answers = (
        'case "$*" in info) exit 0;; *" port db 5432") echo 0.0.0.0:54329;; *) exit 0;; esac\n'
    )
    ran = _dev_db(tmp_path, answers)
    assert ran.returncode == 0
    assert ran.stdout.strip() == "postgres://literate:literate@127.0.0.1:54329/literate"


@pytest.mark.parametrize(
    ("docker", "message"),
    [
        (None, "start Docker"),  # not installed
        ("exit 1\n", "start Docker"),  # installed, the daemon is not running
        ('case "$*" in *" port db 5432") echo "";; *) exit 0;; esac\n', "publishes no port"),
    ],
)
def test_dev_db_fails_with_the_reason_and_prints_no_url(
    tmp_path: Path, docker: str | None, message: str
) -> None:
    ran = _dev_db(tmp_path, docker)
    assert ran.returncode == 1 and ran.stdout == "" and message in ran.stderr


def test_docker_web_and_worker_get_the_keys_from_an_optional_env_file() -> None:
    # H10-6a: keys reach the runtimes in Docker from a git-ignored .env, which may be absent
    import yaml

    compose = yaml.safe_load((ROOT / "compose.dev.yaml").read_text())
    for service in ("web", "worker"):
        env_file = compose["services"][service]["env_file"]
        assert env_file == [{"path": ".env", "required": False}], service
    example = (ROOT / ".env.example").read_text()
    lines = example.splitlines()
    # every key commented out (#521 R1-4): a blank KEY= sourced as shell would empty an exported key
    assert not [line for line in lines if line and not line.startswith("#")]
    settings = [line[2:] for line in lines if re.fullmatch(r"# [A-Z_]+=", line)]
    names = {line.split("=")[0] for line in settings}
    assert {"OPENAI_API_KEY", "ANTHROPIC_API_KEY"} <= names
    # the connectors were taken out (#974): no database key is offered any more
    assert not names & {"IEEE_API_KEY", "SCOPUS_API_KEY", "OPENALEX_EMAIL", "PUBMED_API_KEY"}
    assert "LITERATE_WEB_DIR=/app/web/dist" in (ROOT / "Dockerfile").read_text()


def test_server_keeps_its_files_in_the_checkout_unless_told_otherwise() -> None:
    # #521 R1-1: the image's /var/lib/literate/files is not writable on a laptop
    recipe = _recipe("server")
    assert recipe.index(". ./.env") < recipe.index("LITERATE_FILES_DIR")  # .env may set it
    assert 'if [ -z "$$LITERATE_FILES_DIR" ]' in recipe
    assert recipe.index("export LITERATE_FILES_DIR") < recipe.index("celery")  # the worker too
    assert "SERVER_FILES := $(CURDIR)/.run/server-files" in MAKEFILE  # absolute, git-ignored
    assert ".run/" in (ROOT / ".gitignore").read_text().splitlines()


def test_eval_parity_runs_both_stores_with_env_a_database_and_local_files() -> None:
    # H10-8: live, so outside `check`; the keys from .env, Postgres as `test`, files as `server`
    assert "eval-parity" not in _prerequisites("check")
    recipe = _recipe("eval-parity")
    assert ". ./.env" in recipe and "LITERATE_AUTO_APPROVE=1" in recipe
    assert "$(WITH_DB)" in recipe and "migrate --noinput" in recipe
    assert recipe.index("migrate") < recipe.index("-m literate_server evalparity")
    assert 'LITERATE_FILES_DIR="$(SERVER_FILES)"' in recipe
    for option in ('--papers "$(EVAL_PAPERS)"', '--labels "$(EVAL_LABELS)"'):
        assert option in recipe
    assert '--protocol "$(EVAL_PROTOCOL)"' in recipe and '--slug "$(PARITY_SLUG)"' in recipe


def test_load_runs_the_load_tests_at_full_size_outside_check() -> None:
    # H10-7: `check` runs tests/server/test_load.py on 100 papers; `load` on 2,000, with Postgres
    assert "load" not in _prerequisites("check")
    recipe = _recipe("load")
    assert "LITERATE_LOAD_PAPERS=2000" in recipe and "tests/server/test_load.py" in recipe
    assert "$(WITH_DB)" in recipe
    assert "LITERATE_LOAD_PAPERS" not in _recipe("test")
