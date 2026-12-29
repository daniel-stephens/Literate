"""Copy a whole project from one store to another (#980): how a review kept in a folder
(:class:`~literate.core.store.ProjectStore`) moves into the server's Postgres store.

Everything is read and written through the :class:`~literate.core.store_api.Store` interface, so
each record is validated again on the way in. The copy keeps every record as it was: the logs in
their order, with each record's own time and actor; every document version under its number; the
papers, their page text, the search runs, notes, uploads, attachments and report artefacts; and the
meta, which holds the stage and its approvals.

The target must be a new, empty project. The copy is not atomic by itself: the caller wraps it
(the server's ``importproject`` command runs it in one database transaction).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import cast, get_args

from literate.core.store import (
    LOGS,
    REPORT_ARTIFACTS,
    DocumentKind,
    LogName,
    StoreError,
    UnknownRecordError,
)
from literate.core.store_api import Store

VersionWriter = Callable[[DocumentKind, int, str, datetime | None], None]
"""Writes one document version: kind, number, text and the time the source stored it (``None``
when the source does not say)."""

FIXED_META = frozenset({"slug", "created"})
"""Meta fields set when a project is created, never copied over (``Store.update_meta`` refuses
them)."""


class CopyError(StoreError):
    """The source holds something the copy cannot carry over; nothing should be kept."""


@dataclass
class CopyCounts:
    """What was copied, for the command's report."""

    versions: int = 0
    records: dict[str, int] = field(default_factory=dict)
    papers: int = 0
    pages: int = 0
    search_runs: int = 0
    notes: int = 0
    files: int = 0
    attachments: int = 0
    report_artifacts: int = 0


def _store_writer(target: Store) -> VersionWriter:
    """The default writer: ``target.write_version``, which numbers versions itself, so the number
    it gives is checked against the source's."""

    def write(kind: DocumentKind, number: int, text: str, _time: datetime | None) -> None:
        given = target.write_version(kind, text)
        if given != number:
            raise CopyError(f"{kind} version {number} was stored as version {given}")

    return write


def copy_project(
    source: Store, target: Store, write_version: VersionWriter | None = None
) -> CopyCounts:
    """Copy every record of ``source`` into ``target``, a project just created.

    ``write_version`` stores each document version; the default is ``target.write_version``. The
    server passes one that keeps the source's times.

    Raises:
        CopyError: the target is not empty, a version numbering has a gap, or the source has
            withdrawn attachments (not copied yet: they would need their withdrawal order).
        StoreError: reading the source or writing the target failed (a corrupt record included).
    """
    if target.list_papers() or target.read("events"):
        raise CopyError(f"project {target.slug!r} is not empty; copy only into a new project")
    write = write_version or _store_writer(target)
    counts = CopyCounts()

    # attachments are small (notes and protocols the person gave the agents): read once, together
    attachment_bytes = dict(source.layout_files(["attachments"]))
    withdrawn = [path for path in attachment_bytes if path.startswith("attachments/withdrawn/")]
    if withdrawn:
        raise CopyError(
            "the project has withdrawn attachments, which the copy does not carry over yet: "
            + ", ".join(withdrawn)
        )

    meta = source.meta.model_dump()
    target.update_meta(**{k: v for k, v in meta.items() if k not in FIXED_META})
    config = source.read_config_text()
    if config is not None:
        target.write_config_text(config)

    for kind in cast(tuple[DocumentKind, ...], get_args(DocumentKind)):
        numbers = source.list_versions(kind)
        if numbers != list(range(1, len(numbers) + 1)):
            raise CopyError(f"{kind} versions are numbered {numbers}, not 1, 2, 3 …")
        for number in numbers:
            info = source.version_info(kind, number)
            write(kind, number, source.read_version(kind, number), info.modified if info else None)
            counts.versions += 1

    for log in cast(tuple[LogName, ...], tuple(LOGS)):
        records = source.read(log)
        for record in records:
            target.append(log, record)
        counts.records[log] = len(records)

    for paper in source.read_papers():
        target.write_paper(paper)
        counts.papers += 1
        try:
            pages = source.read_pages(paper.id)
        except UnknownRecordError:
            continue  # a paper with no extracted text
        target.write_pages(paper.id, pages)
        counts.pages += 1

    for run_id in source.list_search_runs():
        target.create_search_run(source.read_search_run(run_id))
        counts.search_runs += 1
    for paper_id in source.list_notes():
        note = source.read_note(paper_id)
        if note is not None:
            target.write_note(paper_id, note)
            counts.notes += 1
    for name in source.list_files():
        target.add_file(name, source.read_file(name))
        counts.files += 1

    for name in source.list_attachments():
        data = attachment_bytes.get(f"attachments/files/{name}")
        if data is None:
            raise CopyError(f"attachment {name!r} is listed but its file cannot be read")
        target.add_attachment(name, data, source.read_attachment_text(name))
        counts.attachments += 1

    for name in sorted(REPORT_ARTIFACTS):
        if source.report_artifact_info(name) is not None:
            target.write_report_artifact(name, source.read_report_artifact_bytes(name))
            counts.report_artifacts += 1
    return counts
