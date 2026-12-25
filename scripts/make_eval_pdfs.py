#!/usr/bin/env python3
"""Write the difficult-PDF eval's fixtures to a folder, to open and look at (SPEC §6, H13-13c).

The eval makes the same files in memory (``literate.eval_pdfs.FIXTURES``), so none is committed.
Usage: ``python scripts/make_eval_pdfs.py [folder]`` (default ``eval/pdfs``, which git ignores).
"""

from __future__ import annotations

import sys
from pathlib import Path

from literate.eval_pdfs import FIXTURES


def main(argv: list[str]) -> int:
    """Write every fixture and its truth (``<name>.txt``) to the folder ``argv[0]``."""
    folder = Path(argv[0] if argv else "eval/pdfs")
    folder.mkdir(parents=True, exist_ok=True)
    for fixture in FIXTURES:
        data = fixture.make()
        (folder / fixture.name).write_bytes(data)
        (folder / fixture.name).with_suffix(".txt").write_text("\n".join(fixture.truth) + "\n")
        print(f"{folder / fixture.name}: {fixture.kind}, {len(data)} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
