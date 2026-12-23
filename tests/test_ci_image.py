"""CI tests the built image (H11-4, #561): compose.ci.yaml, scripts/image-check.sh, the make
targets and the CI jobs. These read the files as text; nothing here starts Docker."""

import os
import re
from pathlib import Path
from typing import Any

import yaml

from tests.test_makefile import _prerequisites, _recipe

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = (ROOT / "scripts" / "image-check.sh").read_text()
STACK = {"db", "redis", "migrate", "e2e-user", "web", "worker"}


def _compose() -> dict[str, Any]:
    loaded = yaml.safe_load((ROOT / "compose.ci.yaml").read_text())
    assert isinstance(loaded, dict)
    return loaded


def _jobs() -> dict[str, Any]:
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    jobs: dict[str, Any] = workflow["jobs"]
    return jobs


def _runs(job: dict[str, Any]) -> list[str]:
    return [str(step.get("run", "")).strip() for step in job["steps"]]


def test_the_stack_is_only_the_built_image_with_no_code_mounted_over_it() -> None:
    services = _compose()["services"]
    assert set(services) == STACK | {"tests"}
    for name in ("migrate", "e2e-user", "web", "worker", "tests"):
        service = services[name]
        assert service["image"] == "${LITERATE_IMAGE:-literate:ci}", name
        assert "build" not in service and "env_file" not in service, name  # no .env, no keys
    for name in ("migrate", "e2e-user", "web", "worker"):
        # the fake runtime's script and the file volume: nothing of src/ or web/dist
        assert services[name]["volumes"] == [
            "./web/e2e/script.json:/e2e/script.json:ro",
            "files:/var/lib/literate/files",
        ], name
        assert "PYTHONPATH" not in services[name]["environment"], name
    assert "command" not in services["web"]  # the image's own command, as deployed
    for name in STACK - {"db", "redis"}:
        assert "user" not in services[name], name  # the image's own user, not root


def test_the_stack_runs_on_the_fake_runtime_and_publishes_only_the_web_port_locally() -> None:
    services = _compose()["services"]
    for name in ("migrate", "e2e-user", "web", "worker"):
        env = services[name]["environment"]
        assert env["LITERATE_RUNTIME"] == "fake" and env["LITERATE_SEARCH"] == "off", name
        assert env["LITERATE_FAKE_SCRIPT"] == "/e2e/script.json", name
        assert not [key for key in env if key.endswith("_API_KEY")], name
    published = {name: service["ports"] for name, service in services.items() if "ports" in service}
    assert published == {"web": ["127.0.0.1:${LITERATE_CI_PORT:-18766}:8000"]}
    assert "tmpfs" in services["db"] and "volumes" not in services["db"]  # nothing is kept
    # the web server starts once the journeys' account exists, and says when it answers
    assert services["web"]["depends_on"]["e2e-user"] == {
        "condition": "service_completed_successfully"
    }
    assert "/api/health" in " ".join(services["web"]["healthcheck"]["test"])
    assert "adduser" in services["e2e-user"]["command"]


def test_the_tests_service_runs_the_script_on_a_read_only_checkout() -> None:
    tests = _compose()["services"]["tests"]
    assert tests["profiles"] == ["check"]  # `up` of the stack never starts it
    assert tests["volumes"] == [".:/work:ro"] and tests["working_dir"] == "/work"
    assert tests["command"] == "sh scripts/image-check.sh"
    assert tests["init"] is True  # orphaned test processes are reaped, as on a normal machine
    assert "PYTHONPYCACHEPREFIX=/tmp/pycache" in SCRIPT  # the host's __pycache__ is not used
    assert tests["environment"]["DATABASE_URL"].endswith("@db:5432/literate")
    assert tests["depends_on"] == {"db": {"condition": "service_healthy"}}
    assert os.access(ROOT / "scripts" / "image-check.sh", os.X_OK)


def test_image_check_tests_the_installed_package_with_the_pinned_dev_tools() -> None:
    assert SCRIPT.startswith("#!/bin/sh\n") and "set -eu" in SCRIPT
    # the dev tools come from pyproject.toml's dev extra, never a list of its own
    assert '["project"]["optional-dependencies"]["dev"]' in SCRIPT
    assert "pip install -q -r /tmp/dev-requirements.txt" in SCRIPT
    # root only adds the tools; the checks run as the image's user, so a test that needs a folder
    # it may not write (tests/server/test_files_dir.py) is not skipped as it is for root
    as_root = SCRIPT[SCRIPT.index('if [ "$(id -u)" = 0 ]; then') : SCRIPT.index("\nfi\n")]
    assert "pip install" in as_root and "pytest" not in as_root and "ruff" not in as_root
    assert as_root.rstrip().endswith('exec runuser -u literate -- sh "$0" "$@"')
    assert _compose()["services"]["tests"]["user"] == "root"
    assert "pip install ." not in SCRIPT and "pip install -e" not in SCRIPT
    # it stops when the package would come from the checkout, before any check runs
    guard = SCRIPT.index("*/work/*) echo")
    assert "exit 1" in SCRIPT[guard : guard + 200]
    checks = ["ruff format --check src tests", "ruff check src tests", "mypy src\n", "pytest -o"]
    places = [SCRIPT.index(check) for check in checks]
    assert guard < places[0] and places == sorted(places)
    assert "pytest -o pythonpath= " in SCRIPT  # src/ is not put before the image's package


def test_image_check_leaves_out_only_the_two_checkout_tests_and_they_exist() -> None:
    left_out = re.findall(r"--deselect (\S+)", SCRIPT)
    assert left_out == [
        "tests/server/test_web.py::test_the_web_dir_defaults_to_the_checkouts_build",
        "tests/test_hygiene.py::test_no_env_file_is_tracked",
    ]
    for item in left_out:  # a renamed test would be run again, and fail in the image
        path, name = item.split("::")
        assert f"def {name}(" in (ROOT / path).read_text(), item
    assert "-k " not in SCRIPT and "--ignore" not in SCRIPT


def test_the_make_targets_build_check_and_walk_the_image_outside_check() -> None:
    for target in ("image", "image-check", "image-e2e"):
        assert target not in _prerequisites("check"), target
    assert _recipe("image").strip() == "docker build -t $(IMAGE) ."
    check = _recipe("image-check")
    assert "$(CI_CHECK) run --rm tests" in check and "exit $$code" in check
    assert "$(CI_CHECK) down --volumes" in check  # the database it started is removed either way
    e2e = _recipe("image-e2e")
    assert "$(CI_E2E) up --detach --wait db redis web worker" in e2e
    assert "LITERATE_UI=http://localhost:$(CI_PORT) npx playwright test" in e2e
    # a stack kept from a failed run is removed before the next one starts
    assert e2e.index("down --volumes") < e2e.index("up --detach") < e2e.index("playwright test")
    assert e2e.index("playwright test") < e2e.rindex("down --volumes")
    assert "LITERATE_CI_KEEP" in e2e and "exit $$code" in e2e


def test_worktrees_do_not_share_an_image_or_a_stack() -> None:
    makefile = (ROOT / "Makefile").read_text()
    # the tag and both compose projects carry the checkout's folder name, in lower case
    assert (
        "CI_NAME := $(shell basename \"$(CURDIR)\" | tr 'A-Z' 'a-z' | tr -c 'a-z0-9\\n' '-')"
        in makefile
    )
    assert "IMAGE ?= literate:ci-$(CI_NAME)" in makefile
    assert (
        "CI_COMPOSE = LITERATE_IMAGE=$(IMAGE) LITERATE_CI_PORT=$(CI_PORT) docker compose"
        in makefile
    )
    # the checks and the journeys are two projects: removing one's leftovers never stops the other
    assert "CI_CHECK = $(CI_COMPOSE) -p literate-ci-$(CI_NAME)-check --profile check" in makefile
    assert "CI_E2E = $(CI_COMPOSE) -p literate-ci-$(CI_NAME)-e2e" in makefile
    readme = (ROOT / "README.md").read_text()
    for word in ("make image-e2e", "LITERATE_UI", "LITERATE_CI_KEEP", "CI_PORT"):
        assert word in readme, word
    assert "is the one setting that says where the API is" not in readme


def test_the_journeys_walk_a_server_that_serves_its_own_ui_and_start_nothing() -> None:
    config = (ROOT / "web" / "playwright.config.ts").read_text()
    assert "const served = process.env.LITERATE_UI;" in config
    assert "const UI = served ??" in config  # the pages come from that server
    assert "webServer: served ? [] : external ? [ui] : [api, ui]" in config
    # the journeys let the page reach localhost only, so the make target says localhost
    assert 'url.hostname !== "localhost"' in (ROOT / "web" / "e2e" / "steps.ts").read_text()


def test_ci_builds_the_image_and_tests_it_in_two_jobs_and_deploys_nothing() -> None:
    jobs = _jobs()
    assert _runs(jobs["image-check"]) == ["", "make image", "make image-check"]
    e2e = _runs(jobs["image-e2e"])
    assert e2e.index("make image") < e2e.index("make image-e2e")
    assert any("playwright install --with-deps chromium" in run for run in e2e)
    for name in ("image-check", "image-e2e"):
        assert "needs" not in jobs[name], name  # beside the other jobs, holding none up
        assert jobs[name]["timeout-minutes"] <= 30, name
    # the image is built where it is tested, not at the end of `check`
    assert not [run for run in _runs(jobs["check"]) if "docker" in run]
    everything = (ROOT / ".github/workflows/ci.yml").read_text()
    for word in ("docker push", "docker login", "ssh ", "aws ", "deploy:"):
        assert word not in everything, word
    workflow = yaml.safe_load(everything)
    assert workflow["permissions"] == {"contents": "read"}


def test_tesseract_is_in_the_image_and_its_real_test_cannot_be_skipped() -> None:
    """OCR for scanned papers (H13-11c, #578): the image installs the program, CI's check job
    installs it too, and both make the test on the real program run instead of skipping."""
    dockerfile = (ROOT / "Dockerfile").read_text()
    final = dockerfile.rsplit("\nFROM ", 1)[1]  # the stage that is shipped
    assert re.search(r"apt-get install -y --no-install-recommends tesseract-ocr\b", final)
    assert "rm -rf /var/lib/apt/lists/*" in final
    assert final.index("tesseract-ocr") < final.index("USER literate")
    assert "export LITERATE_REQUIRE_OCR=1" in SCRIPT
    assert SCRIPT.index("LITERATE_REQUIRE_OCR") < SCRIPT.index("pytest -o")
    check = _jobs()["check"]
    runs = _runs(check)
    install = next(i for i, run in enumerate(runs) if "apt-get install" in run)
    assert "tesseract-ocr" in runs[install] and install < runs.index("make check")
    step = next(step for step in check["steps"] if step.get("run") == "make check")
    assert step["env"]["LITERATE_REQUIRE_OCR"] == "1"
    test = (ROOT / "tests/ingest/test_ocr.py").read_text()
    assert "not os.environ.get(REQUIRE_ENV)" in test
