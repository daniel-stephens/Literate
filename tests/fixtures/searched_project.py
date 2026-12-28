"""A project stored before the search steps were taken out (#973), for the tests of its readers.

``tests/fixtures/searched/`` is the folder of a project made with the code of commit
``853a07b4`` (before #973): a protocol adopted, three seed papers (one uploaded), a query plan
v1 drafted by the query agent on the fake runtime (with two perspectives it named as missing),
approved by ``rosa``, its searches run on the recorded OpenAlex and arXiv answers, the results
approved by ``dana``, citation searching (snowball v1) run and approved, so the project is at
``filter``. Nothing in it names the machine it was made on.

:func:`load_searched` writes it into a new project through the :class:`Store` interface, so it
loads into whichever store ``ProjectFlow.create`` uses (the folder store, or Postgres in the API
tests): the stage machine replays its events as it does for any old project.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

from literate.core import flow as flow_module
from literate.core.flow import ProjectFlow
from literate.core.models import PaperRecord, SearchRun
from literate.core.store import LOGS, VERSIONED

SEARCHED = Path(__file__).parent / "searched"
"""The stored project's folder."""

SLUG = "demo"
"""The slug it was stored under (the copy can take another)."""


CUTS: dict[str, tuple[int, int, str]] = {
    "gather.search": (19, 4, "openalex-W2257979135"),
    "gather.snowball": (25, 5, "openalex-W2257979135"),
}
"""Where the stored project awaited review at each search step: the events before its approval,
the brief versions written by then, and the snowball's paper (added at its approval)."""


def load_searched(root: Path, slug: str = SLUG, *, awaiting: str | None = None) -> ProjectFlow:
    """Store the pre-#973 searched project as ``slug`` under ``root`` and open it.

    Args:
        root: The projects folder (``tmp_path`` in a test).
        slug: The new project's slug.
        awaiting: ``gather.search`` or ``gather.snowball`` to store it as it was while that step
            awaited review (its results not yet approved, so not merged), as an old project left
            there would be; ``None`` for the whole project, at ``filter``.

    Returns:
        The project's flow.
    """
    events, briefs, snowballed = CUTS[awaiting] if awaiting else (None, None, "")
    meta = yaml.safe_load((SEARCHED / "project.yaml").read_text(encoding="utf-8"))
    if awaiting:
        meta.update(current_stage=awaiting, stage_status="awaiting_review")
    store = flow_module.ProjectStore.create(
        root, slug, meta["name"], meta["review_type"], meta["settings_bundle"]
    )
    fields = {"current_stage", "stage_status", "protocol_version"}
    store.update_meta(**{k: v for k, v in meta.items() if k in fields})
    for kind, (folder, pattern) in VERSIONED.items():
        regex = re.compile(re.escape(pattern.split("{")[0]) + r"(\d{3,})" + r"\.\w+$")
        found = sorted(
            (int(m.group(1)), path)
            for path in (SEARCHED / folder).glob("*")
            if (m := regex.fullmatch(path.name))
        )
        for number, path in found:
            if kind == "brief" and briefs is not None and number > briefs:
                continue
            assert store.write_version(kind, path.read_text(encoding="utf-8")) == number  # type: ignore[arg-type]
    for log, model in LOGS.items():
        path = SEARCHED / f"{log}.jsonl"
        lines = path.read_text(encoding="utf-8").splitlines()
        if log == "events" and events is not None:
            lines = lines[:events]
        for line in lines:
            store.append(log, model.model_validate(json.loads(line)))  # type: ignore[arg-type]
    for path in sorted((SEARCHED / "papers").glob("*.json")):
        paper = PaperRecord.model_validate_json(path.read_text(encoding="utf-8"))
        if awaiting == "gather.search" and paper.source != "upload":
            continue  # added when the results were approved
        if paper.id == snowballed and awaiting:
            continue
        store.write_paper(paper)
    for path in sorted((SEARCHED / "searches").glob("*.json")):
        store.write_search_run(SearchRun.model_validate_json(path.read_text(encoding="utf-8")))
    return ProjectFlow(store)
