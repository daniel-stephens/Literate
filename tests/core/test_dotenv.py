"""Reading a ``.env`` file into the environment (H8-13, #430)."""

from __future__ import annotations

from pathlib import Path

from literate.core.dotenv import load_env_file, parse_env


def test_parse_env_reads_plain_lines() -> None:
    text = """
# a comment
OPENAI_API_KEY=sk-test
export LITERATE_BUDGET_USD = "5"
QUOTED='a b'
not a line
1BAD=x
EMPTY=
"""
    assert parse_env(text) == {
        "OPENAI_API_KEY": "sk-test",
        "LITERATE_BUDGET_USD": "5",
        "QUOTED": "a b",
        "EMPTY": "",
    }


def test_load_env_file_keeps_what_is_set(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("A=from-file\nB=from-file\nC=from-file\n")
    environ = {"A": "from-shell", "C": " "}
    assert load_env_file(env, environ) == ["B", "C"]
    assert environ == {"A": "from-shell", "B": "from-file", "C": "from-file"}


def test_load_env_file_missing_is_nothing(tmp_path: Path) -> None:
    environ: dict[str, str] = {}
    assert load_env_file(tmp_path / ".env", environ) == []
    assert environ == {}
