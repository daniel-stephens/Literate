"""The project brief text helpers (issue H1-1)."""

from datetime import UTC, datetime

import pytest

from literate.core.brief import (
    EMPTY_LOG,
    HEADINGS,
    BriefUpdate,
    append_stage_section,
    initial_brief,
    replace_section,
    section,
)
from literate.core.models import ProjectMeta
from literate.core.review_types import BUNDLES

WHEN = datetime(2026, 10, 19, 6, 0, 0, tzinfo=UTC)
META = ProjectMeta(
    slug="demo", name="Demo review", review_type="scoping", settings_bundle="scoping", created=WHEN
)


def test_initial_brief() -> None:
    text = initial_brief(META, BUNDLES["scoping"])
    assert text.startswith("# Brief: Demo review\n")
    for heading in HEADINGS:
        assert f"\n## {heading}\n" in text
    project = section(text, "Project")
    assert project is not None
    assert "- Name: Demo review" in project and "- Review type: scoping" in project
    assert "1 reviewer;" in project and "human checks: unsure_and_includes" in project
    assert "checklist: PRISMA-ScR" in project and "calibration: 20 papers" in project
    assert "required fields: title, year, source" in project
    assert "- Created: 2026-10-19T06:00:00Z" in project
    assert section(text, "Review question") == "_Not set yet: the scoping stage drafts it._"
    assert section(text, "Decisions so far") == "_None yet._"
    assert section(text, "Stage log") == EMPTY_LOG
    assert section(text, "Nope") is None
    # deterministic and ends with one newline
    assert text == initial_brief(META, BUNDLES["scoping"]) and text.endswith("\n")
    systematic = initial_brief(META, BUNDLES["systematic"])
    assert "2 reviewers;" in systematic and "quality scoring: yes" in systematic


def test_append_stage_section() -> None:
    text = initial_brief(META, BUNDLES["scoping"])
    update = BriefUpdate(
        checkpoint="project",
        by="alex",
        summary="  settings   confirmed ",
        protocol_version=0,
        time=WHEN,
    )
    once = append_stage_section(text, update)
    assert once == append_stage_section(text, update)  # deterministic
    assert section(once, "Stage log") == (
        "- 2026-10-19T06:00:00Z — project approved by alex (protocol v0): settings confirmed"
    )
    # everything outside the stage log is byte for byte unchanged
    head = text[: text.index("## Stage log")]
    assert once.startswith(head)
    second = BriefUpdate(checkpoint="scoping", by="dana", protocol_version=1, time=WHEN)
    twice = append_stage_section(once, second)
    log = section(twice, "Stage log")
    assert log is not None and log.splitlines() == [
        "- 2026-10-19T06:00:00Z — project approved by alex (protocol v0): settings confirmed",
        "- 2026-10-19T06:00:00Z — scoping approved by dana (protocol v1): approved",
    ]
    assert twice.startswith(head) and twice.endswith("\n")
    with pytest.raises(ValueError, match="no section"):
        append_stage_section("# Brief\n\n## Project\nx\n", update)
    with pytest.raises(ValueError):
        BriefUpdate(checkpoint="", by="alex")


def test_replace_section() -> None:
    text = initial_brief(META, BUNDLES["scoping"])
    new = replace_section(text, "Review question", "How are LLMs evaluated?\n\nSecond paragraph.")
    assert section(new, "Review question") == "How are LLMs evaluated?\n\nSecond paragraph."
    assert section(new, "Project") == section(text, "Project")
    assert section(new, "Stage log") == EMPTY_LOG
    assert new.count("## ") == len(HEADINGS)
    # the last section can be replaced too, and the text still ends with a newline
    last = replace_section(text, "Stage log", "- one")
    assert section(last, "Stage log") == "- one"
    assert last.endswith("- one\n") and not last.endswith("\n\n")
    with pytest.raises(ValueError, match="no section"):
        replace_section(text, "Nope", "x")
    # a heading inside a body line does not count as a section
    tricky = replace_section(text, "Decisions so far", "text mentioning ## Stage log inline")
    assert section(tricky, "Stage log") == EMPTY_LOG
    # a body line that is itself a "## " heading would add a section, so it is refused
    with pytest.raises(ValueError, match="heading line"):
        replace_section(text, "Review question", "What?\n## Stage log\n- forged")
    with pytest.raises(ValueError, match="heading line"):
        replace_section(text, "Review question", "## Stage log")


def test_name_cannot_forge_a_section() -> None:
    meta = META.model_copy(update={"name": "Evil\n## Stage log\n- forged"})
    text = initial_brief(meta, BUNDLES["scoping"])
    assert text.count("\n## ") == len(HEADINGS)
    assert text.startswith("# Brief: Evil ## Stage log - forged\n")
    assert section(text, "Stage log") == EMPTY_LOG
