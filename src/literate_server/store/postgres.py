"""``PostgresStore``: the :class:`~literate.core.store_api.Store` kept in Postgres (SPEC §3.10).

It keeps the guarantees of the ``Store`` docstrings with the tables of ``docs/port/models.md``:

* a replaced record is one ``INSERT … ON CONFLICT … DO UPDATE``;
* bytes (page text, uploads, attachments, report artefacts) are written to the file volume under
  ``root`` first, named by their SHA-256, and the row that points at them commits after; a row never
  points at bytes that change, and a read checks the hash;
* records are re-validated and stored in the form the folder store writes.

The logs, the versioned documents and ``layout_files`` are H10-3b (#478). The ORM runs in sync
code; the API calls it from threads, each with its own connection.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO, TypeVar

from django.db import IntegrityError, connection, transaction
from django.db.models import Model
from django.utils import timezone
from pydantic import ValidationError

from literate.core.models import PageText, PaperRecord, ProjectMeta, SearchRun, StoreModel
from literate.core.nul import contains_nul
from literate.core.paths import validate_filename, validate_id, validate_slug
from literate.core.review_types import REVIEW_TYPES, ReviewSettings, get_bundle, validate_bundle
from literate.core.store import (
    REPORT_ARTIFACTS,
    CorruptProjectError,
    ProjectExistsError,
    ProjectNotFoundError,
    RecordExistsError,
    StoreError,
    UnknownRecordError,
    _atomic_write,  # the folder store's writers, so both stores write the same bytes
    _dump_json,
    _validated,
)
from literate.core.store_api import StoredFile
from literate_server.store import models as m

_M = TypeVar("_M", bound=StoreModel)
_R = TypeVar("_R", bound=Model)
_WITHDRAWN = re.compile(r"^(\d{3,})-")


def _lock(*key: object) -> None:
    """Take an advisory lock on ``key`` until the current transaction ends (call inside one)."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", [":".join(map(str, key))]
        )


class NulCharacterError(StoreError):
    """A value holds U+0000, which Postgres cannot store in text or JSON; nothing is written."""


def _storable(value: object, what: str) -> None:
    """Refuse ``value`` (a string, or JSON) if it holds a NUL, before anything is written."""
    if contains_nul(value):
        raise NulCharacterError(f"{what} contains a NUL character, which the database cannot store")


def _is_unique_violation(exc: IntegrityError, constraint: str | None = None) -> bool:
    """Whether ``exc`` is a unique violation (of ``constraint``, when given); any other integrity
    error (a foreign key, a not-null column) is re-raised by the callers, never reported as a
    duplicate."""
    cause = exc.__cause__
    if getattr(cause, "sqlstate", None) != "23505":
        return False
    return (
        constraint is None
        or getattr(getattr(cause, "diag", None), "constraint_name", None) == constraint
    )


def _load_meta(project: m.Project) -> ProjectMeta:
    """A project's meta, checked as the folder store checks ``project.yaml``."""
    try:
        meta = ProjectMeta.model_validate(project.meta)
    except ValidationError as exc:
        raise CorruptProjectError(
            f"project {project.slug!r}: the meta is not valid: {exc}"
        ) from exc
    if meta.slug != project.slug:
        raise CorruptProjectError(f"project {project.slug!r}: the meta names slug {meta.slug!r}")
    if meta.review_type not in REVIEW_TYPES:
        raise CorruptProjectError(
            f"project {project.slug!r} names review type {meta.review_type!r}; expected one of "
            f"{', '.join(REVIEW_TYPES)}"
        )
    return meta


def _sha256_of(path: Path) -> str:
    """The SHA-256 of a file's bytes, read in chunks."""
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _valid(model: type[_M], raw: Any, what: str) -> _M:
    """``raw`` validated as ``model``; ``CorruptProjectError`` naming ``what`` if it is not."""
    try:
        return model.model_validate(raw)
    except ValidationError as exc:
        raise CorruptProjectError(f"{what} is not a valid {model.__name__}: {exc}") from exc


class PostgresStore:
    """One project's records in Postgres, its bytes on the file volume ``root``.

    Create with :meth:`create` or :meth:`open`; the constructor is for internal use.
    """

    def __init__(self, root: Path, project: m.Project) -> None:
        self._root = Path(root)
        self._id: int = project.pk
        self._meta = _load_meta(project)

    # ---- projects --------------------------------------------------------------------------------

    @classmethod
    def create(
        cls,
        root: Path,
        slug: str,
        name: str,
        review_type: str,
        settings_bundle: str | None = None,
    ) -> PostgresStore:
        """Insert a project and its meta in one transaction (``Store.create``)."""
        validate_slug(slug)
        validate_bundle(review_type, settings_bundle)
        meta = ProjectMeta(
            slug=slug,
            name=name,
            review_type=review_type,
            settings_bundle=settings_bundle or review_type,
        )
        data = meta.model_dump(mode="json")
        _storable(data, f"project {slug!r}")
        Path(root).mkdir(parents=True, exist_ok=True)
        try:
            with transaction.atomic():
                project = m.Project.objects.create(slug=slug, meta=data, created=meta.created)
        except IntegrityError as exc:
            if not _is_unique_violation(exc):  # the slug is the projects table's one unique key
                raise
            raise ProjectExistsError(f"project {slug!r} already exists") from exc
        return cls(root, project)

    @classmethod
    def open(cls, root: Path, slug: str) -> PostgresStore:
        """Open an existing project (``Store.open``)."""
        validate_slug(slug)
        try:
            project = m.Project.objects.get(slug=slug)
        except m.Project.DoesNotExist as exc:
            raise ProjectNotFoundError(f"no project {slug!r}") from exc
        return cls(root, project)

    @staticmethod
    def list_projects(root: Path) -> list[str]:
        """Slugs of every project, sorted; none when the file volume ``root`` does not exist."""
        if not Path(root).is_dir():
            return []
        return list(m.Project.objects.order_by("slug").values_list("slug", flat=True))

    @property
    def slug(self) -> str:
        """The project slug."""
        return self._meta.slug

    @property
    def location(self) -> str:
        """``postgres:<slug>``."""
        return f"postgres:{self._meta.slug}"

    # ---- meta and config -------------------------------------------------------------------------

    @property
    def meta(self) -> ProjectMeta:
        """A copy of the meta as this object last read or wrote it."""
        return self._meta.model_copy(deep=True)

    @property
    def settings(self) -> ReviewSettings:
        """The project's settings bundle (``UnknownBundleError`` for one not built in)."""
        return get_bundle(self._meta.settings_bundle)

    def update_meta(self, **changes: object) -> ProjectMeta:
        """Merge ``changes`` into the meta read under ``SELECT … FOR UPDATE`` and write it back."""
        fixed = {"slug", "created"} & changes.keys()
        if fixed:
            raise ValueError(
                f"cannot change {sorted(fixed)}: they are fixed when the project is created"
            )
        with transaction.atomic():
            project = m.Project.objects.select_for_update().get(pk=self._id)
            current = _load_meta(project)
            meta = ProjectMeta.model_validate({**current.model_dump(), **changes})
            project.meta = meta.model_dump(mode="json")
            _storable(project.meta, "the project meta")
            project.save(update_fields=["meta"])
        self._meta = meta
        return self.meta

    def read_config_text(self) -> str | None:
        """The review config's text, or ``None``."""
        text: str | None = (
            m.Project.objects.filter(pk=self._id).values_list("config_text", flat=True).get()
        )
        return text

    def write_config_text(self, text: str) -> None:
        """Replace the review config's text."""
        _storable(text, "the review config")
        m.Project.objects.filter(pk=self._id).update(config_text=text)

    # ---- replaceable records ---------------------------------------------------------------------

    def _upsert(self, table: type[Model], key: str, value: str, **fields: object) -> None:
        """Create or replace the row ``key = value`` in one ``INSERT … ON CONFLICT DO UPDATE``."""
        _storable(fields, f"{table._meta.db_table} {value!r}")
        fields["updated"] = timezone.now()
        table.objects.bulk_create(
            [table(project_id=self._id, **{key: value}, **fields)],
            update_conflicts=True,
            unique_fields=["project", key],
            update_fields=list(fields),
        )

    def _row(self, table: type[_R], **key: object) -> _R | None:
        row: _R | None = table.objects.filter(project_id=self._id, **key).first()
        return row

    def _keys(self, table: type[Model], key: str, **where: object) -> list[str]:
        rows = table.objects.filter(project_id=self._id, **where).order_by(key)
        return list(rows.values_list(key, flat=True))

    def _put(self, data: bytes) -> dict[str, object]:
        """Write ``data`` to the volume as ``<slug>/blobs/<sha256>`` (fsynced, renamed into place)
        and return the row's columns for it. Bytes without a row are garbage, never a record."""
        sha = hashlib.sha256(data).hexdigest()
        rel = f"{self.slug}/blobs/{sha}"
        target = self._root / rel
        if not (target.is_file() and _sha256_of(target) == sha):  # a damaged copy is rewritten
            target.parent.mkdir(parents=True, exist_ok=True)
            _atomic_write(target, data)
        return {"volume_path": rel, "bytes": len(data), "sha256": sha}

    def _get(self, row: m.BlobRow, what: str) -> bytes:
        """The bytes a row points at, checked against its hash."""
        try:
            data = (self._root / row.volume_path).read_bytes()
        except FileNotFoundError as exc:
            raise CorruptProjectError(f"{what}: its bytes are missing from the volume") from exc
        if hashlib.sha256(data).hexdigest() != row.sha256:
            raise CorruptProjectError(f"{what}: its bytes on the volume do not match their hash")
        return data

    def list_papers(self) -> list[str]:
        """Ids of every paper, sorted."""
        return self._keys(m.PaperRow, "paper_id")

    def has_paper(self, paper_id: str) -> bool:
        """Whether the paper exists."""
        validate_id(paper_id, "paper id")
        return m.PaperRow.objects.filter(project_id=self._id, paper_id=paper_id).exists()

    def read_paper(self, paper_id: str) -> PaperRecord:
        """One paper. UnknownRecordError: none; CorruptProjectError: does not validate."""
        row = self._row(m.PaperRow, paper_id=validate_id(paper_id, "paper id"))
        if row is None:
            raise UnknownRecordError(f"no paper {paper_id!r}")
        return _valid(PaperRecord, row.record, f"paper {paper_id}")

    def write_paper(self, record: PaperRecord) -> None:
        """Create or replace a paper (re-validated first)."""
        paper_id = validate_id(record.id, "paper id")
        self._upsert(m.PaperRow, "paper_id", paper_id, record=_validated(record))

    def write_pages(self, paper_id: str, pages: list[PageText]) -> str:
        """Create or replace a paper's page text; returns ``text/<id>.pages.json``."""
        validate_id(paper_id, "paper id")
        blob = self._put(_dump_json([_validated(p) for p in pages]))
        self._upsert(m.PageTextRow, "paper_id", paper_id, **blob)
        return f"text/{paper_id}.pages.json"

    def read_pages(self, paper_id: str) -> list[PageText]:
        """A paper's pages. UnknownRecordError: no text; CorruptProjectError: does not validate."""
        row = self._row(m.PageTextRow, paper_id=validate_id(paper_id, "paper id"))
        if row is None:
            raise UnknownRecordError(f"no page text for paper {paper_id!r}")
        what = f"page text of {paper_id}"
        raw = json.loads(self._get(row, what))
        if not isinstance(raw, list):
            raise CorruptProjectError(f"{what} is not a list of pages")
        return [_valid(PageText, item, what) for item in raw]

    def list_search_runs(self) -> list[str]:
        """Ids of every search run, sorted."""
        return self._keys(m.SearchRunRow, "run_id")

    def read_search_run(self, run_id: str) -> SearchRun:
        """One run. UnknownRecordError: none; CorruptProjectError: does not validate."""
        row = self._row(m.SearchRunRow, run_id=validate_id(run_id, "run id"))
        if row is None:
            raise UnknownRecordError(f"no search run {run_id!r}")
        return _valid(SearchRun, row.record, f"search run {run_id}")

    def write_search_run(self, run: SearchRun) -> None:
        """Create or replace a search run."""
        run_id = validate_id(run.run_id, "run id")
        self._upsert(m.SearchRunRow, "run_id", run_id, record=_validated(run))

    def create_search_run(self, run: SearchRun) -> None:
        """Insert a search run; RecordExistsError if the id exists, even by a racing writer."""
        run_id = validate_id(run.run_id, "run id")
        data = _validated(run)
        _storable(data, f"search run {run_id!r}")
        try:
            with transaction.atomic():
                m.SearchRunRow.objects.create(project_id=self._id, run_id=run_id, record=data)
        except IntegrityError as exc:
            if not _is_unique_violation(exc, "search_runs_key"):
                raise
            raise RecordExistsError(f"search run {run_id!r} exists") from exc

    def list_notes(self) -> list[str]:
        """Paper ids that have a note, sorted."""
        return self._keys(m.NoteRow, "paper_id")

    def read_note(self, paper_id: str) -> str | None:
        """A paper's note, or ``None``."""
        row = self._row(m.NoteRow, paper_id=validate_id(paper_id, "paper id"))
        return None if row is None else str(row.text)

    def write_note(self, paper_id: str, text: str) -> None:
        """Create or replace a paper's note."""
        self._upsert(m.NoteRow, "paper_id", validate_id(paper_id, "paper id"), text=text)

    # ---- uploads and attachments -----------------------------------------------------------------

    def add_file(self, name: str, data: bytes) -> PurePosixPath:
        """Store an upload, replacing the same name. RecordExistsError: another upload's name
        differs only in case (checked under the per-project lock, before anything is replaced)."""
        name = validate_filename(name)
        blob = self._put(data)
        with transaction.atomic():
            _lock("files", self._id)
            names = self._keys(m.FileRow, "name")
            clash = [f for f in names if f != name and f.casefold() == name.casefold()]
            if clash and name not in names:
                raise RecordExistsError(
                    f"files/{clash[0]} differs from {name!r} only in case; rename the upload"
                )
            self._upsert(m.FileRow, "name", name, **blob)
        return PurePosixPath("files", name)

    def list_files(self) -> list[str]:
        """Names of every upload, sorted."""
        return self._keys(m.FileRow, "name")

    def _file(self, name: str) -> m.FileRow:
        row = self._row(m.FileRow, name=validate_filename(name))
        if row is None:
            raise UnknownRecordError(f"no file {name!r}")
        return row

    def read_file(self, name: str) -> bytes:
        """An upload's bytes. UnknownRecordError: none."""
        return self._get(self._file(name), f"file {name}")

    def open_file(self, name: str) -> BinaryIO:
        """An upload opened for binary reading, checked against its hash first; the caller closes
        it. UnknownRecordError: none; CorruptProjectError: missing or damaged."""
        row = self._file(name)
        try:
            handle = (self._root / row.volume_path).open("rb")
        except FileNotFoundError as exc:
            raise CorruptProjectError(
                f"file {name}: its bytes are missing from the volume"
            ) from exc
        if hashlib.file_digest(handle, "sha256").hexdigest() != row.sha256:
            handle.close()
            raise CorruptProjectError(
                f"file {name}: its bytes on the volume do not match their hash"
            )
        handle.seek(0)
        return handle

    def add_attachment(self, name: str, data: bytes, text: str) -> str:
        """Store an attachment and its text. RecordExistsError: one of that name is listed."""
        name = validate_filename(name)
        _storable(text, f"the text of attachment {name!r}")
        blob = self._put(data)
        try:
            with transaction.atomic():
                m.AttachmentRow.objects.create(project_id=self._id, name=name, text=text, **blob)
        except IntegrityError as exc:
            if not _is_unique_violation(exc, "attachments_listed"):
                raise
            raise RecordExistsError(f"attachment {name!r} exists; withdraw it first") from exc
        return name

    def list_attachments(self) -> list[str]:
        """Names of the listed attachments, sorted."""
        return self._keys(m.AttachmentRow, "name", withdrawn_as__isnull=True)

    def _attachment(self, name: str) -> m.AttachmentRow:
        row = self._row(m.AttachmentRow, name=validate_filename(name), withdrawn_as__isnull=True)
        if row is None:
            raise UnknownRecordError(f"no attachment {name!r}")
        return row

    def read_attachment_text(self, name: str) -> str:
        """An attachment's text. UnknownRecordError: none listed."""
        return str(self._attachment(name).text)

    def withdraw_attachment(self, name: str) -> str:
        """Stop listing an attachment; it is kept as ``<nnn>-<name>``, ``nnn`` one above the
        project's highest. UnknownRecordError: none listed."""
        with transaction.atomic():
            _lock("attachments", self._id)
            row = self._attachment(name)
            kept_names = self._keys(m.AttachmentRow, "withdrawn_as", withdrawn_as__isnull=False)
            numbers = [int(k.group(1)) for n in kept_names if (k := _WITHDRAWN.match(n))]
            row.withdrawn_as = f"{max(numbers, default=0) + 1:03d}-{row.name}"
            row.withdrawn = timezone.now()
            row.save(update_fields=["withdrawn_as", "withdrawn"])
        return str(row.withdrawn_as)

    # ---- report artefacts and the bundle ---------------------------------------------------------

    def _artifact(self, name: str) -> m.ReportArtifactRow | None:
        if name not in REPORT_ARTIFACTS:
            raise ValueError(
                f"unknown report artefact {name!r}; expected one of {sorted(REPORT_ARTIFACTS)}"
            )
        return self._row(m.ReportArtifactRow, name=name)

    def write_report_artifact(self, name: str, content: str | bytes) -> PurePosixPath:
        """Create or replace a report artefact (one of ``REPORT_ARTIFACTS``)."""
        self._artifact(name)  # refuses an unknown name before anything is written
        data = content.encode("utf-8") if isinstance(content, str) else content
        self._upsert(m.ReportArtifactRow, "name", name, **self._put(data))
        return PurePosixPath("reports", name)

    def read_report_artifact_bytes(self, name: str) -> bytes:
        """An artefact's bytes. UnknownRecordError: not generated."""
        row = self._artifact(name)
        if row is None:
            raise UnknownRecordError(f"report artefact {name!r} has not been generated")
        return self._get(row, f"report artefact {name}")

    def read_report_artifact(self, name: str) -> str:
        """An artefact's text. UnknownRecordError: not generated; CorruptProjectError: not UTF-8."""
        data = self.read_report_artifact_bytes(name)
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise CorruptProjectError(f"report artefact {name} is not valid UTF-8") from exc

    def report_artifact_info(self, name: str) -> StoredFile | None:
        """Name, size and time of an artefact, or ``None`` if not generated."""
        row = self._artifact(name)
        return None if row is None else StoredFile(name, int(row.bytes), row.updated)
