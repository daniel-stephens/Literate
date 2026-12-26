"""Adding PDFs to the library: the person's side of ``gather.upload`` (SPEC §3.8).

:func:`upload_files` checks every path first (readable, a safe name, not clashing with a different
upload), then copies the files into ``files/`` and ingests each one as a background job. At the
``gather.upload`` checkpoint it also drafts the checkpoint as the person and, once the library holds
at least one paper, submits it for the person's approval (an upload while it awaits review
reopens it as the person and submits it again); at any other checkpoint papers are simply added
(they can be uploaded before scoping, for the scoping agent to see).
"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from literate.connectors.base import searching_enabled
from literate.core.flow import ProjectFlow
from literate.core.jobs import JobEnv, JobRunner, job_args, job_kind, run_job
from literate.core.machine import TransitionError, require_human
from literate.core.paths import validate_filename
from literate.ingest.ingest import IngestError, IngestResult, Library, ingest_file

CHECKPOINT = "gather.upload"
INGEST = "ingest"
"""The job kind that ingests one stored upload (:mod:`literate.core.jobs`)."""


@job_kind(INGEST)
def ingest_job(env: JobEnv, args: dict[str, object]) -> IngestResult:
    """Ingest the stored upload ``args["file"]`` as ``args["by"]`` (:func:`ingest_file`)."""
    library = env.shared if isinstance(env.shared, Library) else None
    return ingest_file(env.store, str(args["file"]), by=str(args["by"]), library=library)


class UploadError(ValueError):
    """A path cannot be uploaded; raised before anything is written."""


class UploadItem(BaseModel):
    """What became of one file."""

    model_config = ConfigDict(frozen=True)

    file: str
    ok: bool
    paper_id: str | None = None
    title: str | None = None
    duplicate: bool = False
    error: str | None = None


class UploadReport(BaseModel):
    """The outcome of one upload: per file, the library size and where the checkpoint stands."""

    model_config = ConfigDict(frozen=True)

    items: tuple[UploadItem, ...]
    library_size: int
    submitted: bool = False
    """Whether ``gather.upload`` was submitted for review by this upload."""

    @property
    def failed(self) -> int:
        """How many files could not be ingested."""
        return sum(1 for item in self.items if not item.ok)


def read_uploads(flow: ProjectFlow, paths: list[Path]) -> list[tuple[str, bytes]]:
    """Read and name-check every path before anything is written (:func:`check_uploads`).

    Raises:
        UploadError: unreadable path, unsafe name or a name clash.
    """
    files = []
    for path in paths:
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise UploadError(f"cannot read {path}: {exc.strerror or exc}") from exc
        files.append((path.name, data))
    return check_uploads(flow, files)


def check_uploads(flow: ProjectFlow, files: list[tuple[str, bytes]]) -> list[tuple[str, bytes]]:
    """Name-check ``(name, data)`` uploads before anything is written; the names as stored.

    A name already used in ``files/`` by different content, or used twice in one upload, is
    refused: one file would replace the other. The same content under the same name is fine.

    Raises:
        UploadError: an unsafe name or a name clash.
    """
    store = flow.store
    # names are compared case-folded: on a case-insensitive filesystem (the macOS default)
    # "A.pdf" and "a.pdf" are one file, and one would replace the other
    existing = {name.casefold(): name for name in store.list_files()}
    checked: list[tuple[str, bytes]] = []
    for raw, data in files:
        try:
            name = validate_filename(raw)
        except ValueError as exc:
            raise UploadError(str(exc)) from exc
        if any(name.casefold() == seen.casefold() for seen, _ in checked):
            raise UploadError(f"two files are named {name!r} (ignoring case); rename one")
        taken = existing.get(name.casefold())
        if taken is not None and store.read_file(taken) != data:
            raise UploadError(f"files/{taken} already holds a different file; rename yours")
        if taken is not None:
            name = taken  # the same content under the stored spelling is reused
        checked.append((name, data))
    return checked


def upload_files(flow: ProjectFlow, paths: list[Path], by: str) -> UploadReport:
    """Copy ``paths`` into the project and ingest them; drive ``gather.upload`` when it is current.

    Raises:
        UploadError: a path cannot be uploaded (nothing written).
        ApprovalError: ``by`` is not a person's id.
    """
    require_human(by, "upload")
    if not paths:
        raise UploadError("no files to upload")
    return upload_data(flow, read_uploads(flow, paths), by)


def upload_data(
    flow: ProjectFlow,
    uploads: list[tuple[str, bytes]],
    by: str,
    *,
    after_job: Callable[[], None] | None = None,
    submit: bool = True,
    closes_batch: bool = False,
) -> UploadReport:
    """Store ``(name, data)`` uploads and ingest them, as :func:`upload_files` does for paths.

    ``submit=False`` leaves ``gather.upload`` drafting after the upload instead of submitting it
    with the new summary: the page sends a batch one file per request with ``submit`` false for
    all but the last, so the batch reopens the checkpoint once and is submitted once (#232).
    ``closes_batch`` marks that last one: its submit says the library's size, as its own counts
    are only its file's.

    The ingest jobs run on a runner of their own; ``after_job`` goes to it (:class:`JobRunner`):
    the Django server closes the worker thread's database connection there.

    Raises:
        UploadError: no uploads, an unsafe name or a name clash (nothing written).
        ApprovalError: ``by`` is not a person's id.
    """
    require_human(by, "upload")
    if not uploads:
        raise UploadError("no files to upload")
    files = check_uploads(flow, uploads)
    machine = flow.machine
    at_upload = machine.current_checkpoint == CHECKPOINT
    if at_upload and machine.status == "awaiting_review":
        # more papers reopen the library as the person (a note naming them, not one for an agent);
        # it is submitted again below with the new summary
        names = ", ".join(name for name, _ in files)
        machine.reopen(CHECKPOINT, f"Adding papers: {names}", by=by)
    if at_upload and machine.status != "drafting":
        flow.start_drafting(CHECKPOINT, by=by)
    store = flow.store
    for name, data in files:
        store.add_file(name, data)
    # the papers are read once for the batch, by its first job (#397)
    env = JobEnv(store, shared=Library(store))
    with JobRunner(store, stage=machine.current_checkpoint, after_job=after_job) as runner:
        for name, _ in files:
            args = job_args({"file": name, "by": by})
            runner.submit(f"ingest {name}", partial(run_job, INGEST, env, args))
        outcomes = runner.wait()
    items = []
    for (name, _), outcome in zip(files, outcomes, strict=True):
        if outcome.ok and isinstance(outcome.result, IngestResult):
            paper = outcome.result.paper
            items.append(
                UploadItem(
                    file=name,
                    ok=True,
                    paper_id=paper.id,
                    title=paper.title,
                    duplicate=outcome.result.duplicate,
                )
            )
        elif isinstance(outcome.exception, IngestError):  # "name: Type: reason" -> "Type: reason"
            reason = str(outcome.exception).removeprefix(f"{name}: ")
            items.append(UploadItem(file=name, ok=False, error=reason))
        else:
            items.append(UploadItem(file=name, ok=False, error=outcome.error))
    library = len(store.list_papers())
    submitted = False
    if at_upload and library > 0 and submit:
        added = sum(1 for i in items if i.ok and not i.duplicate)
        duplicates = sum(1 for i in items if i.duplicate)
        failed = sum(1 for i in items if not i.ok)
        summary = (
            library_summary(library)  # the batch's files were counted one request at a time
            if closes_batch
            else (
                f"{library} papers in the library: {added} added, {duplicates} duplicates, "
                f"{failed} failed"
            )
        )
        flow.submit(CHECKPOINT, summary=summary, by=by)
        submitted = True
    return UploadReport(items=tuple(items), library_size=library, submitted=submitted)


def library_summary(size: int) -> str:
    """How a submitted library is described: "1 paper in the library", "3 papers ..."."""
    return f"{size} {'paper' if size == 1 else 'papers'} in the library"


def submit_library(flow: ProjectFlow, by: str) -> UploadReport:
    """Submit ``gather.upload`` with the papers already in the library, uploading nothing.

    For papers added before Gather (from the Project or Scoping page): without this the step
    could only be submitted by uploading one more file.

    Raises:
        ApprovalError: ``by`` is not a person's id.
        TransitionError: the project is not at ``gather.upload``, or it already awaits review.
        UploadError: the library is empty and searching is switched off (with searching on,
            H13-1d, the searches can fill an empty library). Nothing is written in any of these
            cases.
    """
    require_human(by, "submit the library")
    machine = flow.machine
    if machine.current_checkpoint != CHECKPOINT:
        raise TransitionError(
            f"the library is submitted at {CHECKPOINT}; the project is at "
            f"{machine.current_checkpoint!r}"
        )
    if machine.status == "awaiting_review":
        raise TransitionError(f"{CHECKPOINT} already awaits review")
    library = len(flow.store.list_papers())
    if library == 0 and not searching_enabled():
        raise UploadError("the library is empty; upload PDFs first")
    if machine.status != "drafting":
        flow.start_drafting(CHECKPOINT, by=by)
    flow.submit(CHECKPOINT, summary=library_summary(library), by=by)
    return UploadReport(items=(), library_size=library, submitted=True)
