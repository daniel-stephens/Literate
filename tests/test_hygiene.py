"""Repository hygiene required by AGENTS.md §5 (issue #1, H0-1)."""

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_gitignore_covers_required_patterns() -> None:
    lines = {line.strip() for line in (ROOT / ".gitignore").read_text().splitlines()}
    required = (
        ".env",
        "projects/*/",
        "node_modules/",
        ".venv/",
        "__pycache__/",
        ".mypy_cache/",
        ".ruff_cache/",
        ".pytest_cache/",
        ".review/",
    )
    for pattern in required:
        assert pattern in lines, pattern
    assert "!projects/.gitkeep" in lines


def test_no_env_file_is_tracked() -> None:
    """Only `.env.example` (a key-less template) may ever be committed."""
    tracked = subprocess.run(
        ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.splitlines()
    env_files = [p for p in tracked if Path(p).name.startswith(".env")]
    assert not [p for p in env_files if Path(p).name != ".env.example"], env_files
