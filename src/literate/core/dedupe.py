"""Duplicate detection and merging for paper records (SPEC §3.6, backlog H2-5).

Two records are the same paper when their DOIs match (case and ``https://doi.org/`` ignored). With
two different DOIs they are not, unless one is an arXiv DOI (``10.48550/arXiv.…``): a preprint and
its published version carry different ones (:func:`is_arxiv_doi`). Otherwise their normalised titles
must be at least :data:`TITLE_RATIO` similar and their years must agree (or one must be missing). A
duplicate is merged into the record already kept. The kept record's id, file and text never change;
its missing fields are filled from the duplicate and the external ids are combined. Processing is in
input order, so the outcome is deterministic.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Iterable, Sequence

from pydantic import BaseModel, ConfigDict

from literate.core.models import PaperRecord
from literate.core.queryplan import normalise_title

TITLE_RATIO = 0.9
"""Similarity of normalised titles (``difflib`` ratio) at or above which two titles match."""

FILLABLE = ("doi", "abstract", "venue", "year", "pdf_url", "url")
"""Fields a kept record takes from its duplicate when it has none."""


def strip_doi(value: str | None) -> str | None:
    """A DOI without its ``https://doi.org/`` or ``doi:`` prefix, or ``None``.

    (Moved here from ``connectors/base.py`` when the connectors were taken out, #974.)"""
    if not value:
        return None
    doi = re.sub(r"^(https?://(dx\.)?doi\.org/|doi:)", "", value.strip(), flags=re.IGNORECASE)
    return doi or None


def normalise_doi(doi: str | None) -> str | None:
    """A DOI without prefix, case-folded, or ``None``."""
    stripped = strip_doi(doi)
    return stripped.casefold() if stripped else None


ARXIV_DOI_PREFIX = "10.48550/arxiv."
"""arXiv's DataCite DOIs. A preprint's DOI and its published version's differ, so two different
DOIs of which one is an arXiv DOI do not settle the question; the title and year decide."""


def is_arxiv_doi(doi: str | None) -> bool:
    """Whether ``doi`` (in any form :func:`normalise_doi` accepts) is an arXiv DOI."""
    normalised = normalise_doi(doi)
    return bool(normalised and normalised.startswith(ARXIV_DOI_PREFIX))


def same_paper(a: PaperRecord, b: PaperRecord) -> bool:
    """Whether ``a`` and ``b`` describe the same paper (see the module docstring)."""
    doi_a, doi_b = normalise_doi(a.doi), normalise_doi(b.doi)
    if doi_a and doi_b:
        if doi_a == doi_b:
            return True
        if not (is_arxiv_doi(doi_a) or is_arxiv_doi(doi_b)):
            return False
    if a.year is not None and b.year is not None and a.year != b.year:
        return False
    return titles_match(a.title, b.title)


def titles_match(a: str, b: str) -> bool:
    """Whether two titles are the same after normalisation, allowing small differences."""
    left, right = normalise_title(a), normalise_title(b)
    if not left or not right:
        return False
    if left == right:
        return True
    matcher = difflib.SequenceMatcher(None, left, right, autojunk=False)
    return matcher.real_quick_ratio() >= TITLE_RATIO and matcher.ratio() >= TITLE_RATIO


def merge_records(kept: PaperRecord, duplicate: PaperRecord) -> PaperRecord:
    """``kept`` with its empty fields filled from ``duplicate`` and the external ids combined."""
    update: dict[str, object] = {
        name: getattr(duplicate, name)
        for name in FILLABLE
        if getattr(kept, name) in (None, "") and getattr(duplicate, name) not in (None, "")
    }
    if not kept.authors and duplicate.authors:
        update["authors"] = list(duplicate.authors)
    external = {**duplicate.external_ids, **kept.external_ids}
    if external != kept.external_ids:
        update["external_ids"] = external
    return kept.model_copy(update=update) if update else kept


class DedupeResult(BaseModel):
    """What merging a batch of records into a library would do."""

    model_config = ConfigDict(frozen=True)

    added: tuple[PaperRecord, ...] = ()
    """New papers, in input order."""
    enriched: tuple[PaperRecord, ...] = ()
    """Library papers that gained fields or ids from a duplicate (their latest form)."""
    merged: tuple[tuple[str, str], ...] = ()
    """``(incoming id, id it merged into)`` for every duplicate, in input order."""

    @property
    def duplicates(self) -> int:
        """How many incoming records were duplicates (of the library or of each other)."""
        return len(self.merged)


def dedupe(library: Sequence[PaperRecord], incoming: Iterable[PaperRecord]) -> DedupeResult:
    """Merge ``incoming`` into ``library`` (neither is modified); see :class:`DedupeResult`."""
    kept: list[PaperRecord] = list(library)
    from_library = {record.id for record in library}
    by_doi: dict[str, int] = {}
    for position, existing in enumerate(kept):
        doi = normalise_doi(existing.doi)
        if doi:
            by_doi.setdefault(doi, position)
    added_ids: list[str] = []
    enriched_ids: set[str] = set()
    merged: list[tuple[str, str]] = []
    for record in incoming:
        index = _find(kept, by_doi, record)
        if index is None:
            kept.append(record)
            added_ids.append(record.id)
            doi = normalise_doi(record.doi)
            if doi:
                by_doi.setdefault(doi, len(kept) - 1)
            continue
        target = kept[index]
        merged.append((record.id, target.id))
        combined = merge_records(target, record)
        if combined is not target:
            kept[index] = combined
            if target.id in from_library:
                enriched_ids.add(target.id)
            doi = normalise_doi(combined.doi)
            if doi:
                by_doi.setdefault(doi, index)
    final = {record.id: record for record in kept}
    return DedupeResult(
        added=tuple(final[i] for i in added_ids),
        enriched=tuple(r for r in kept if r.id in enriched_ids),
        merged=tuple(merged),
    )


def _find(kept: Sequence[PaperRecord], by_doi: dict[str, int], record: PaperRecord) -> int | None:
    doi = normalise_doi(record.doi)
    if doi and doi in by_doi:
        return by_doi[doi]
    for index, candidate in enumerate(kept):
        if same_paper(candidate, record):
            return index
    return None
