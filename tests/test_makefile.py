"""The Makefile is the PR gate; these tests pin what `make check` runs (issue #1, H0-1)."""

import re
import tomllib
from pathlib import Path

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
    assert 'LITERATE_RUNTIME: "fake"' in config and "LITERATE_FAKE_SCRIPT" in config
    assert "mkdtempSync" in config  # a temporary projects folder, never the developer's reviews
    assert "process.env.LITERATE_API" in config  # the one setting that says where the API is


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
