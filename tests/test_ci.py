"""CI must run the same gate as a local `make check` (issue #1, H0-1)."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def test_ci_runs_make_check() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    # PyYAML parses the bare key `on` as boolean True.
    triggers = workflow.get("on") or workflow.get(True)
    assert "main" in triggers["push"]["branches"]
    assert "pull_request" in triggers
    steps = workflow["jobs"]["check"]["steps"]
    runs = [step.get("run", "") for step in steps]
    assert any(run.strip() == "make setup" for run in runs)
    assert any(run.strip() == "make check" for run in runs)


def test_ci_has_node_for_the_web_ui() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    steps = workflow["jobs"]["check"]["steps"]
    node = [s for s in steps if str(s.get("uses", "")).startswith("actions/setup-node")]
    assert node and int(str(node[0]["with"]["node-version"])) >= 24  # web/package.json engines
    names = [str(s.get("uses", "")) + str(s.get("run", "")) for s in steps]
    assert names.index(str(node[0]["uses"])) < names.index("make setup")


def test_ci_gives_the_server_tests_a_postgres() -> None:
    """The server's tests need Postgres (H10-1): CI runs a service and sets DATABASE_URL."""
    job = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]["check"]
    service = job["services"]["postgres"]
    assert str(service["image"]).startswith("postgres:")
    assert "pg_isready" in service["options"]
    url = job["env"]["DATABASE_URL"]
    env = service["env"]
    assert url == (
        f"postgres://{env['POSTGRES_USER']}:{env['POSTGRES_PASSWORD']}"
        f"@localhost:5432/{env['POSTGRES_DB']}"
    )
    runs = [str(step.get("run", "")) for step in job["steps"]]
    assert any(run.startswith("docker build") for run in runs)


def test_ci_runs_the_browser_tests_in_their_own_job() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    runs = [step.get("run", "").strip() for step in workflow["jobs"]["e2e"]["steps"]]
    assert "make setup" in runs and "make e2e" in runs  # H9-3
    assert runs.index("make setup") < runs.index("make e2e")
    assert all("e2e" not in step.get("run", "") for step in workflow["jobs"]["check"]["steps"])


def test_ci_gives_the_browser_tests_postgres_and_redis() -> None:
    """The browser tests run against the Django server (H10-6a): a database and a broker."""
    job = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]["e2e"]
    assert str(job["services"]["postgres"]["image"]).startswith("postgres:")
    assert str(job["services"]["redis"]["image"]).startswith("redis:")
    assert job["env"]["DATABASE_URL"].startswith("postgres://")
    assert job["env"]["REDIS_URL"].startswith("redis://")


def test_ci_runs_the_load_tests_at_full_size_in_their_own_job() -> None:
    """H10-7: the 2,000-paper size runs in CI's ``load`` job, with a Postgres, beside ``check``."""
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    job = workflow["jobs"]["load"]
    runs = [step.get("run", "").strip() for step in job["steps"]]
    assert "make load" in runs and runs.index("make setup") < runs.index("make load")
    assert str(job["services"]["postgres"]["image"]).startswith("postgres:")
    assert job["env"]["DATABASE_URL"].startswith("postgres://")
    assert "needs" not in job  # it does not wait for, or hold up, the other jobs
    assert all(
        "make load" not in step.get("run", "") for step in workflow["jobs"]["check"]["steps"]
    )
