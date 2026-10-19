"""Runtime selection by name and environment (issue #10, H0-5)."""

import sys
from pathlib import Path

import pytest

from literate.core.store import ProjectStore
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime
from literate.runtime.select import (
    DEFAULT_RUNTIME,
    RUNTIME_ENV,
    make_runtime,
    runtime_name_from_env,
)


@pytest.fixture
def tracker(tmp_path: Path) -> CostTracker:
    return CostTracker(ProjectStore.create(tmp_path, "demo", "Demo", "scoping"), budget_usd=1.0)


def test_runtime_name_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(RUNTIME_ENV, raising=False)
    assert runtime_name_from_env() == DEFAULT_RUNTIME == "openai"
    monkeypatch.setenv(RUNTIME_ENV, " fake ")
    assert runtime_name_from_env() == "fake"
    monkeypatch.setenv(RUNTIME_ENV, "")
    assert runtime_name_from_env() == "openai"
    monkeypatch.setenv(RUNTIME_ENV, "anthropic")
    assert runtime_name_from_env() == "anthropic"
    monkeypatch.setenv(RUNTIME_ENV, "gemini")
    with pytest.raises(ValueError, match="gemini"):
        runtime_name_from_env()


def test_make_runtime(tracker: CostTracker, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = make_runtime("fake", tracker, script=[])
    assert isinstance(fake, FakeRuntime)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-real")
    real = make_runtime("openai", tracker, model="gpt-4o-mini")
    assert real.name == "openai"
    anthropic = make_runtime("anthropic", tracker, api_key="sk-ant-test-not-real")
    assert anthropic.name == "anthropic"
    with pytest.raises(ValueError, match="unknown runtime"):
        make_runtime("gemini", tracker)


def test_fake_selection_does_not_import_the_sdk(tracker: CostTracker) -> None:
    """A subprocess so that other tests' imports of openai do not mask the check."""
    import subprocess

    code = (
        "import sys\n"
        "from literate.core.store import ProjectStore\n"
        "from literate.runtime.cost import CostTracker\n"
        "from literate.runtime.select import make_runtime\n"
        "import tempfile, pathlib\n"
        "root = pathlib.Path(tempfile.mkdtemp())\n"
        "t = CostTracker(ProjectStore.create(root, 'p', 'p', 'scoping'), budget_usd=1)\n"
        "make_runtime('fake', t, script=[])\n"
        "print('openai' in sys.modules, 'anthropic' in sys.modules)\n"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False False"
