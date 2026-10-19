"""Repository hygiene required by AGENTS.md §5 (issue #1, H0-1)."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_gitignore_covers_required_patterns() -> None:
    lines = {line.strip() for line in (ROOT / ".gitignore").read_text().splitlines()}
    for pattern in (".env", "projects/*/", "node_modules/", ".venv/", "__pycache__/", ".review/"):
        assert pattern in lines, pattern
    assert "!projects/.gitkeep" in lines


def test_no_env_file_is_tracked() -> None:
    import subprocess

    tracked = subprocess.run(
        ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.splitlines()
    assert not [path for path in tracked if Path(path).name.startswith(".env")]
