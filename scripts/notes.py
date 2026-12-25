#!/usr/bin/env python3
"""Note files: a PR's changelog entry and decision rows, kept out of the shared documents.

A PR adds ``changes/<issue>.md`` (one changelog entry, starting with ``- ``) and, when it records a
decision, ``decisions/<issue>.md`` (rows of the ``docs/DECISIONS.md`` table: date, decision, reason,
by). Parallel PRs then never edit the same lines (AGENTS.md §2).

    scripts/notes.py check      fail on a malformed note file
    scripts/notes.py collect    move every note into CHANGELOG.md and docs/DECISIONS.md

The Lead runs ``collect`` in the progress PR.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

UNRELEASED = "## Unreleased\n"
KEEP = "README.md"
COLUMNS = 4


class NoteError(Exception):
    """A note file that cannot be collected."""


def _notes(folder: Path, newest_first: bool = True) -> list[Path]:
    """The note files of ``folder`` by issue number: highest first (as ``CHANGELOG.md`` reads,
    newest first), or lowest first when ``newest_first`` is false (as ``docs/DECISIONS.md``
    reads, oldest first). A file without a number sorts after the numbered ones."""
    files = [p for p in folder.glob("*.md") if p.name != KEEP] if folder.is_dir() else []

    def key(path: Path) -> tuple[int, int, str]:
        digits = re.match(r"\d+", path.stem)
        if digits is None:
            return (1, 0, path.name)
        number = int(digits.group())
        return (0, -number if newest_first else number, path.name)

    return sorted(files, key=key)


def cells(row: str) -> list[str]:
    """The cells of a Markdown table row; ``\\|`` inside a cell does not split it."""
    inner = row.strip()
    if not (inner.startswith("|") and inner.endswith("|")) or len(inner) < 2:
        raise NoteError(f"not a table row: {row.strip()[:60]!r}")
    return [c.strip() for c in re.split(r"(?<!\\)\|", inner[1:-1])]


def read_change(path: Path) -> str:
    """The changelog entry in ``path``: non-empty and starting with ``- ``."""
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        raise NoteError(f"{path}: empty")
    if not text.startswith("- "):
        raise NoteError(f"{path}: a changelog entry starts with '- '")
    return text


def read_decisions(path: Path) -> list[str]:
    """The decision rows in ``path``: each with a date, a decision, a reason and who decided."""
    rows = [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not rows:
        raise NoteError(f"{path}: empty")
    for row in rows:
        parts = cells(row)
        if len(parts) != COLUMNS:
            raise NoteError(f"{path}: a decision row has {COLUMNS} columns, this has {len(parts)}")
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", parts[0]):
            raise NoteError(f"{path}: the first column is a date (YYYY-MM-DD), not {parts[0]!r}")
        if not all(parts):
            raise NoteError(f"{path}: a decision row has an empty column")
    return rows


def check(root: Path) -> int:
    """Validate every note file under ``root``; returns how many there are."""
    changes, decisions = _notes(root / "changes"), _notes(root / "decisions")
    for path in changes:
        read_change(path)
    for path in decisions:
        read_decisions(path)
    return len(changes) + len(decisions)


def collect(root: Path) -> int:
    """Move every note into ``CHANGELOG.md`` and ``docs/DECISIONS.md`` and delete the note files.

    Nothing is written unless every note is well formed. Returns how many notes were moved."""
    changes = _notes(root / "changes")
    decisions = _notes(root / "decisions", newest_first=False)  # the log reads oldest first (#638)
    entries = [read_change(p) for p in changes]
    rows = [row for p in decisions for row in read_decisions(p)]
    if entries:
        changelog = root / "CHANGELOG.md"
        text = changelog.read_text(encoding="utf-8")
        if text.count(UNRELEASED) != 1:
            raise NoteError(f"{changelog}: expected one '## Unreleased' heading")
        changelog.write_text(
            text.replace(UNRELEASED, UNRELEASED + "\n".join(entries) + "\n"), encoding="utf-8"
        )
    if rows:
        log = root / "docs" / "DECISIONS.md"
        text = log.read_text(encoding="utf-8").rstrip("\n")
        log.write_text(text + "\n" + "\n".join(rows) + "\n", encoding="utf-8")
    for path in (*changes, *decisions):
        path.unlink()
    return len(changes) + len(decisions)


def main(argv: list[str]) -> int:
    """Run ``check`` or ``collect`` on the repository this script lives in."""
    root = Path(__file__).resolve().parents[1]
    if len(argv) != 1 or argv[0] not in ("check", "collect"):
        sys.stderr.write("usage: scripts/notes.py check|collect\n")
        return 2
    try:
        n = check(root) if argv[0] == "check" else collect(root)
    except NoteError as exc:
        sys.stderr.write(f"notes: {exc}\n")
        return 1
    print(f"{n} note file(s) {'ok' if argv[0] == 'check' else 'collected'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
