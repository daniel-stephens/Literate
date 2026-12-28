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


def load_searched(root: Path, slug: str = SLUG) -> ProjectFlow:
    """Store the pre-#973 searched project as ``slug`` under ``root`` and open it.

    Args:
        root: The projects folder (``tmp_path`` in a test).
        slug: The new project's slug.

    Returns:
        The project's flow, at ``filter``.
    """
    meta = yaml.safe_load((SEARCHED / "project.yaml").read_text(encoding="utf-8"))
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
            assert store.write_version(kind, path.read_text(encoding="utf-8")) == number  # type: ignore[arg-type]
    for log, model in LOGS.items():
        path = SEARCHED / f"{log}.jsonl"
        for line in path.read_text(encoding="utf-8").splitlines():
            store.append(log, model.model_validate(json.loads(line)))  # type: ignore[arg-type]
    for path in sorted((SEARCHED / "papers").glob("*.json")):
        store.write_paper(PaperRecord.model_validate_json(path.read_text(encoding="utf-8")))
    for path in sorted((SEARCHED / "searches").glob("*.json")):
        store.write_search_run(SearchRun.model_validate_json(path.read_text(encoding="utf-8")))
    return ProjectFlow(store)
