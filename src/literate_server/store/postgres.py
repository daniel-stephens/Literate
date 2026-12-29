"""``PostgresStore``: the :class:`~literate.core.store_api.Store` kept in Postgres (SPEC §3.10).

It keeps the guarantees of the ``Store`` docstrings with the tables of ``docs/port/models.md``:

* a log record or a document version gets the next number (``seq``, ``number``) under a
  transaction-scoped advisory lock per project and table, so concurrent writers get 1, 2, 3 … with
  no gap and no duplicate, and commit in number order (an event stream never sees ``n + 1`` before
  ``n``); the unique constraint is the backstop and turns a duplicate into ``StoreError``;
* the log and version tables refuse ``UPDATE`` and ``DELETE`` in the database (migration 0003);
* a replaced record is one ``INSERT … ON CONFLICT … DO UPDATE``;
* bytes (page text, uploads, attachments, report artefacts) are written to the file volume under
  ``root`` first, named by their SHA-256, and the row that points at them commits after; a row never
  points at bytes that change, and a read checks the hash;
* records are re-validated and stored in the form the folder store writes, and
  :meth:`~PostgresStore.layout_files` renders the folder's paths and bytes from them.

The ORM runs in sync code; the API calls it from threads, each with its own connection.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from functools import partial
from itertools import count
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, BinaryIO, Literal, TypeVar, overload

import yaml
from django.db import IntegrityError, connection, transaction
from django.db.models import Max, Model
from django.utils import timezone
from pydantic import ValidationError

from literate.core.models import (
    Answer,
    Appraisal,
    ChatMessage,
    CostRecord,
    Decision,
    Event,
    PageText,
    PaperRecord,
    ProjectMeta,
    Retrieval,
    SearchRun,
    StoreModel,
    Study,
)
from literate.core.nul import contains_nul
from literate.core.paths import validate_filename, validate_id, validate_slug
from literate.core.review_types import REVIEW_TYPES, ReviewSettings, get_bundle, validate_bundle
from literate.core.store import (
    ATTEMPT_STARTED,
    CONFIG_FILE,
    LOGS,
    META_FILE,
    REPORT_ARTIFACTS,
    VERSIONED,
    CorruptProjectError,
    DocumentKind,
    LogName,
    ProjectExistsError,
    ProjectNotFoundError,
    RecordExistsError,
    StoreError,
    UnknownRecordError,
    UnstorableValueError,
    _atomic_write,  # the folder store's writers, so both stores write the same bytes
    _dump_json,
    _validated,
)
from literate.core.store_api import Store, StoredFile
from literate_server.store import models as m

_M = TypeVar("_M", bound=StoreModel)
_R = TypeVar("_R", bound=Model)
_WITHDRAWN = re.compile(r"^(\d{3,})-")
_LOG_CORE = {"id", "project", "seq", "record", "recorded_at"}
"""The columns every log table has; the others are copied from the record."""


def advisory_xact_lock(*key: object) -> None:
    """Take an advisory lock on ``key`` until the current transaction ends (call inside one)."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", [":".join(map(str, key))]
        )


class NulCharacterError(UnstorableValueError):
    """A value holds U+0000, which Postgres cannot store in text or JSON; nothing is written."""


def _storable(value: object, what: str) -> None:
    """Refuse ``value`` (a string, or JSON) before anything is written if Postgres cannot store it:
    a NUL, a non-finite number or a lone surrogate."""
    if contains_nul(value):
        raise NulCharacterError(f"{what} contains a NUL character, which the database cannot store")
    try:  # jsonb also refuses NaN, Infinity and lone surrogates; refuse them as plainly
        json.dumps(value, allow_nan=False, ensure_ascii=False).encode("utf-8")
    except TypeError:
        return  # not JSON-shaped here; the record's own validation covers it
    except ValueError as exc:  # UnicodeEncodeError is a ValueError
        raise UnstorableValueError(
            f"{what} holds a value the database cannot store: {exc}"
        ) from exc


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


COPIED: tuple[type[Model], ...] = (
    *m.LOG_TABLES.values(),
    m.DocumentVersion,
    m.PaperRow,
    m.SearchRunRow,
    m.NoteRow,
    m.PageTextRow,
    m.ReportArtifactRow,
    m.FileRow,
    m.AttachmentRow,
)
"""The tables of a project's records, which an attempt copies (H13-4); not ``jobs`` (the server's
runs, not records of the review) nor ``members`` (copied by the attempts route)."""


def family_root(project: m.Project) -> m.Project:
    """The first project of ``project``'s family: itself, or the project its attempts came from."""
    while project.attempt_of_id is not None:
        project = m.Project.objects.get(pk=project.attempt_of_id)
    return project


def _attempt_slug(root: str, n: int) -> str:
    """``<root>-attempt-<n>``, the root cut so the slug stays within 64 characters."""
    suffix = f"-attempt-{n}"
    return root[: 64 - len(suffix)] + suffix


def _copy_rows(table: type[Model], source: int, target: int, **where: object) -> None:
    """Insert into ``table`` a copy of each of ``source``'s rows (``where`` narrows them) as rows
    of ``target``, every column kept but the id and the project."""
    columns = [
        f.attname for f in table._meta.concrete_fields if f.attname not in ("id", "project_id")
    ]
    rows = table.objects.filter(project_id=source, **where).order_by("pk").values(*columns)
    table.objects.bulk_create([table(project_id=target, **row) for row in rows], batch_size=500)


def _volume_files(folder: Path) -> set[Path]:
    """Every file under ``folder`` (none if it does not exist)."""
    return {p for p in folder.rglob("*") if p.is_file()} if folder.is_dir() else set()


def _discard_new_files(folder: Path, before: set[Path]) -> None:
    """Take away the files under ``folder`` that are not in ``before``, then the folders left
    empty; the files that were there before stay."""
    for path in _volume_files(folder) - before:
        path.unlink(missing_ok=True)
    if not folder.is_dir():
        return
    for sub in sorted((p for p in folder.rglob("*") if p.is_dir()), reverse=True):
        if not any(sub.iterdir()):
            sub.rmdir()
    if not any(folder.iterdir()):
        folder.rmdir()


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

    @classmethod
    @contextmanager
    def creating(
        cls,
        root: Path,
        slug: str,
        name: str,
        review_type: str,
        settings_bundle: str | None = None,
    ) -> Iterator[PostgresStore]:
        """:meth:`create` a project for a block that fills it, such as an import (#980): if the
        block raises, the bytes written under the project's folder of the volume since it was
        created are taken away again, and the error goes on. Run it inside the caller's
        transaction, which then rolls the rows back while it still holds the slug, so no other
        writer can have added bytes under that folder meanwhile. A slug already taken raises
        :class:`ProjectExistsError` before anything is noted, and so takes nothing away.
        """
        store = cls.create(root, slug, name, review_type, settings_bundle)
        before = _volume_files(Path(root) / slug)
        try:
            yield store
        except BaseException:
            _discard_new_files(Path(root) / slug, before)
            raise

    def branch(self, name: str, by: str, note: str = "") -> PostgresStore:
        """Make an attempt (``Store.branch``) in one transaction: the attempt's slug is
        ``<root>-attempt-<n>`` (the family's first project, the lowest free ``n``). The log and
        version tables are held under their per-project locks while they are copied, so no append
        lands between the branch point and the copy; the replaceable records are copied as they
        stand (the API holds the project's write lock, which their writers also take). Uploaded
        bytes are shared: the copied rows point at the same content-named files on the volume,
        which no store changes or deletes."""
        with transaction.atomic():
            source = m.Project.objects.select_for_update().get(pk=self._id)
            for table in m.LOG_TABLES.values():
                advisory_xact_lock(table._meta.db_table, self._id)
            for kind in sorted(VERSIONED):
                advisory_xact_lock("document_versions", self._id, kind)
            point = self.last_event_number()
            root = family_root(source).slug
            now = timezone.now()
            for n in count(1):
                slug = _attempt_slug(root, n)
                if m.Project.objects.filter(slug=slug).exists():
                    continue
                meta = _load_meta(source).model_copy(
                    update={"slug": slug, "name": name, "created": now}
                )
                data = meta.model_dump(mode="json")
                _storable(data, f"project {slug!r}")
                try:
                    with transaction.atomic():
                        project = m.Project.objects.create(
                            slug=slug,
                            meta=data,
                            config_text=source.config_text,
                            created=now,
                            attempt_of=source,
                            branch_point=point,
                        )
                except IntegrityError as exc:  # another attempt took the slug meanwhile
                    if not _is_unique_violation(exc):
                        raise
                    continue
                break
            for copied in COPIED:
                where = {"seq__lte": point} if copied is m.EventLog else {}
                _copy_rows(copied, self._id, project.pk, **where)
            attempt = PostgresStore(self._root, project)
            started = {"from": self.slug, "point": point, "note": note}
            attempt.append(
                "events",
                Event(kind=ATTEMPT_STARTED, stage=meta.current_stage, by=by, data=started),
            )
        return attempt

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

    # ---- versioned documents ---------------------------------------------------------------------

    def _versions(self, kind: str) -> Any:
        if kind not in VERSIONED:
            raise ValueError(f"unknown document kind {kind!r}; expected one of {sorted(VERSIONED)}")
        return m.DocumentVersion.objects.filter(project_id=self._id, kind=kind)

    def list_versions(self, kind: DocumentKind) -> list[int]:
        """The version numbers of ``kind``, ascending."""
        return list(self._versions(kind).order_by("number").values_list("number", flat=True))

    def write_version(self, kind: DocumentKind, text: str) -> int:
        """Insert ``text`` as version (highest + 1) of ``kind`` under the per-project lock."""
        versions = self._versions(kind)
        _storable(text, f"{kind} version text")
        number = 0
        try:
            with transaction.atomic():
                advisory_xact_lock("document_versions", self._id, kind)
                number = (versions.aggregate(n=Max("number"))["n"] or 0) + 1
                m.DocumentVersion.objects.create(
                    project_id=self._id, kind=kind, number=number, text=text
                )
        except IntegrityError as exc:
            if not _is_unique_violation(exc, "document_versions_number"):
                raise
            raise StoreError(f"{kind} version {number} exists; refusing to overwrite it") from exc
        return number

    def _version(self, kind: str, number: int) -> m.DocumentVersion | None:
        row: m.DocumentVersion | None = self._versions(kind).filter(number=number).first()
        return row

    def read_version(self, kind: DocumentKind, number: int) -> str:
        """One version's text. UnknownRecordError: no such version."""
        row = self._version(kind, number)
        if row is None:
            raise UnknownRecordError(f"no {kind} version {number}")
        return str(row.text)

    def read_latest(self, kind: DocumentKind) -> tuple[int, str] | None:
        """The highest version of ``kind`` and its text, or ``None``."""
        row = self._versions(kind).order_by("-number").first()
        return None if row is None else (int(row.number), str(row.text))

    def version_info(self, kind: DocumentKind, number: int) -> StoredFile | None:
        """The folder file name (``report.v003.md``), the UTF-8 size and the time written."""
        row = self._version(kind, number)
        if row is None:
            return None
        name = VERSIONED[kind][1].format(n=number)
        return StoredFile(name, len(str(row.text).encode("utf-8")), row.created)

    # ---- append-only logs ------------------------------------------------------------------------

    def _log(self, log: str) -> tuple[type[m.LogRow], type[StoreModel]]:
        if log not in LOGS:
            raise ValueError(f"unknown log {log!r}; expected one of {sorted(LOGS)}")
        return m.LOG_TABLES[log], LOGS[log]

    def append(self, log: LogName, record: StoreModel) -> None:
        """Insert one re-validated record as the log's next ``seq`` under the per-project lock."""
        table, model = self._log(log)
        if not isinstance(record, model):
            raise TypeError(f"log {log!r} takes {model.__name__}, not {type(record).__name__}")
        data = _validated(record)
        _storable(data, f"a {log} record")
        columns = {
            f.name: data[f.name] for f in table._meta.concrete_fields if f.name not in _LOG_CORE
        }
        rows = table.objects.filter(project_id=self._id)
        try:
            with transaction.atomic():
                advisory_xact_lock(table._meta.db_table, self._id)
                seq = (rows.aggregate(n=Max("seq"))["n"] or 0) + 1
                table.objects.create(project_id=self._id, seq=seq, record=data, **columns)
        except IntegrityError as exc:  # only if a writer bypassed the lock
            if not _is_unique_violation(exc, f"{table._meta.db_table}_seq"):
                raise
            raise StoreError(f"{log}: a record took the same number; nothing written") from exc

    @overload
    def read(self, log: Literal["decisions"]) -> list[Decision]: ...
    @overload
    def read(self, log: Literal["answers"]) -> list[Answer]: ...
    @overload
    def read(self, log: Literal["chat"]) -> list[ChatMessage]: ...
    @overload
    def read(self, log: Literal["events"]) -> list[Event]: ...
    @overload
    def read(self, log: Literal["costs"]) -> list[CostRecord]: ...
    @overload
    def read(self, log: Literal["retrievals"]) -> list[Retrieval]: ...
    @overload
    def read(self, log: Literal["studies"]) -> list[Study]: ...
    @overload
    def read(self, log: Literal["appraisals"]) -> list[Appraisal]: ...

    def read(self, log: LogName) -> list[Any]:
        """Every record of ``log`` in ``seq`` order. CorruptProjectError names a bad one."""
        table, model = self._log(log)
        rows = table.objects.filter(project_id=self._id).order_by("seq")
        return [
            _valid(model, raw, f"{log} record {seq}")
            for seq, raw in rows.values_list("seq", "record")
        ]

    def read_events_since(self, after: int) -> list[tuple[int, Event]]:
        """The events with ``seq`` above ``after``; one that does not validate is passed over."""
        rows = m.EventLog.objects.filter(project_id=self._id, seq__gt=after).order_by("seq")
        events = []
        for seq, raw in rows.values_list("seq", "record"):
            try:
                events.append((int(seq), Event.model_validate(raw)))
            except ValidationError:
                continue  # passed over, as the Store contract says
        return events

    def read_decisions_since(self, after: int) -> tuple[int, list[Decision]]:
        """The decisions with ``seq`` above ``after``, and the highest ``seq`` read (#847)."""
        rows = m.DecisionLog.objects.filter(project_id=self._id, seq__gt=after).order_by("seq")
        cursor, records = after, []
        for seq, raw in rows.values_list("seq", "record"):
            records.append(_valid(Decision, raw, f"decisions record {seq}"))
            cursor = int(seq)
        return cursor, records

    def last_event_number(self) -> int:
        """The highest event ``seq`` (0 for none)."""
        rows = m.EventLog.objects.filter(project_id=self._id)
        return int(rows.aggregate(n=Max("seq"))["n"] or 0)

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

    def read_papers(self) -> list[PaperRecord]:
        """Every paper, sorted by id, in one query (#548)."""
        rows = m.PaperRow.objects.filter(project_id=self._id).order_by("paper_id")
        return [
            _valid(PaperRecord, record, f"paper {paper_id}")
            for paper_id, record in rows.values_list("paper_id", "record")
        ]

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
            advisory_xact_lock("files", self._id)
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
        return self._open(self._file(name), f"file {name}")

    def _open(self, row: m.BlobRow, what: str) -> BinaryIO:
        """The bytes a row points at, opened and checked against its hash (read in chunks)."""
        try:
            handle = (self._root / row.volume_path).open("rb")
        except FileNotFoundError as exc:
            raise CorruptProjectError(f"{what}: its bytes are missing from the volume") from exc
        if hashlib.file_digest(handle, "sha256").hexdigest() != row.sha256:
            handle.close()
            raise CorruptProjectError(f"{what}: its bytes on the volume do not match their hash")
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
            advisory_xact_lock("attachments", self._id)
            row = self._attachment(name)
            kept_names = self._keys(m.AttachmentRow, "withdrawn_as", withdrawn_as__isnull=False)
            numbers = [int(k.group(1)) for n in kept_names if (k := _WITHDRAWN.match(n))]
            row.withdrawn_as = f"{max(numbers, default=0) + 1:03d}-{row.name}"
            row.withdrawn = timezone.now()
            row.save(update_fields=["withdrawn_as", "withdrawn"])
        return str(row.withdrawn_as)

    def replace_attachment(self, name: str, data: bytes, text: str) -> str:
        """Withdraw the listed attachment and store a new one under its name, in one transaction:
        a failure leaves the earlier one listed (#482). Returns the name it is kept under.
        UnknownRecordError: none listed."""
        name = validate_filename(name)
        _storable(text, f"the text of attachment {name!r}")
        blob = self._put(data)  # bytes without a row are garbage, never a record
        with transaction.atomic():
            kept = self.withdraw_attachment(name)
            m.AttachmentRow.objects.create(project_id=self._id, name=name, text=text, **blob)
        return kept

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

    def open_report_artifact(self, name: str) -> BinaryIO:
        """An artefact opened for binary reading, checked against its hash first; the caller
        closes it. UnknownRecordError: not generated; CorruptProjectError: missing or damaged."""
        row = self._artifact(name)
        if row is None:
            raise UnknownRecordError(f"report artefact {name!r} has not been generated")
        return self._open(row, f"report artefact {name}")

    def report_artifact_info(self, name: str) -> StoredFile | None:
        """Name, size and time of an artefact, or ``None`` if not generated."""
        row = self._artifact(name)
        return None if row is None else StoredFile(name, int(row.bytes), row.updated)

    def layout_files(self, names: Iterable[str]) -> list[tuple[str, bytes]]:
        """The records rendered as the folder store's paths and bytes (``Store.layout_files``).
        Only the tables under a wanted top-level name are read, and only wanted bytes loaded."""
        wanted = [n.strip("/") for n in names if n.strip("/")]
        found: dict[str, Callable[[], bytes]] = {}
        for path, load in self._layout({n.split("/")[0] for n in wanted}):
            if any(path == n or path.startswith(n + "/") for n in wanted):
                found[path] = load
        paths = sorted(found, key=lambda p: PurePosixPath(p).parts)
        return [(path, found[path]()) for path in paths]

    def _layout(self, tops: set[str]) -> Iterable[tuple[str, Callable[[], bytes]]]:
        """The paths the folder store would hold under the top-level names ``tops``, each with a
        function giving its bytes."""
        if META_FILE in tops:
            yield META_FILE, partial(self._meta_yaml)
        if CONFIG_FILE in tops:
            text = m.Project.objects.filter(pk=self._id).values_list("config_text", flat=True).get()
            if text is not None:
                yield CONFIG_FILE, text.encode
        for log, table in m.LOG_TABLES.items():
            if f"{log}.jsonl" in tops:  # every log file exists, as the folder store creates them
                yield f"{log}.jsonl", partial(self._log_lines, table)
        kinds = [kind for kind, (folder, _) in VERSIONED.items() if folder in tops]
        for version in m.DocumentVersion.objects.filter(project_id=self._id, kind__in=kinds):
            folder, pattern = VERSIONED[version.kind]
            yield f"{folder}/{pattern.format(n=version.number)}", version.text.encode

        def rows(table: type[_R], top: str) -> Iterable[_R]:
            return table.objects.filter(project_id=self._id) if top in tops else []

        for paper in rows(m.PaperRow, "papers"):
            yield f"papers/{paper.paper_id}.json", partial(_dump_json, paper.record)
        for run in rows(m.SearchRunRow, "searches"):
            yield f"searches/{run.run_id}.json", partial(_dump_json, run.record)
        for note in rows(m.NoteRow, "notes"):
            yield f"notes/{note.paper_id}.md", note.text.encode
        for page in rows(m.PageTextRow, "text"):
            yield f"text/{page.paper_id}.pages.json", self._loader(page)
        for upload in rows(m.FileRow, "files"):
            yield f"files/{upload.name}", self._loader(upload)
        for art in rows(m.ReportArtifactRow, "reports"):
            yield f"reports/{art.name}", self._loader(art)
        for att in rows(m.AttachmentRow, "attachments"):
            if att.withdrawn_as is None:
                yield f"attachments/files/{att.name}", self._loader(att)
                yield f"attachments/text/{att.name}.txt", att.text.encode
            else:
                yield f"attachments/withdrawn/{att.withdrawn_as}", self._loader(att)
                yield f"attachments/withdrawn/{att.withdrawn_as}.txt", att.text.encode

    def _meta_yaml(self) -> bytes:
        project = m.Project.objects.get(pk=self._id)
        return yaml.safe_dump(_load_meta(project).model_dump(mode="json"), sort_keys=False).encode()

    def _log_lines(self, table: type[m.LogRow]) -> bytes:
        rows = table.objects.filter(project_id=self._id).order_by("seq")
        records = rows.values_list("record", flat=True)
        return "".join(json.dumps(r, sort_keys=True) + "\n" for r in records).encode()

    def _loader(self, row: m.BlobRow) -> Callable[[], bytes]:
        return lambda: self._get(row, row.volume_path)


if TYPE_CHECKING:

    def _postgres_store_is_a_store(store: PostgresStore) -> Store:
        """Never called: mypy checks here that ``PostgresStore`` satisfies ``Store``."""
        return store
