"""Every file the Downloads panel can list says what it holds (H5-19, #452).

The web UI's descriptions live in ``web/src/features/synthesis/ReportsPanel.tsx`` (``ABOUT``); the file names come from
the export module. Reading the TypeScript source here makes a new export file without a description
fail a test, which a list copied into the web tests would not.
"""

import re
from pathlib import Path

from literate.api.reports import REPORT_FILE
from literate.export.report import CHECKLIST_2020_FILES, EXPORT_FILES

PANEL = (
    Path(__file__).resolve().parents[2]
    / "web"
    / "src"
    / "features"
    / "synthesis"
    / "ReportsPanel.tsx"
)


def described() -> set[str]:
    """The file names with an entry in the panel's ``ABOUT`` map."""
    source = PANEL.read_text(encoding="utf-8")
    block = re.search(r"const ABOUT: Record<string, string> = \{(.*?)\n\};", source, re.S)
    assert block, "ABOUT map not found in ReportsPanel.tsx"
    return set(re.findall(r'^\s*"([^"]+)":', block.group(1), re.M))


def test_every_listed_file_has_a_description() -> None:
    listed = {*EXPORT_FILES, *CHECKLIST_2020_FILES, REPORT_FILE}
    assert listed - described() == set()


def test_no_description_for_a_file_that_is_never_listed() -> None:
    listed = {*EXPORT_FILES, *CHECKLIST_2020_FILES, REPORT_FILE}
    assert described() - listed == set()
