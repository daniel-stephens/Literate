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
