"""The ``Store`` contract: what stages, the flow, the CLI and the API may ask of a project store.

``ProjectStore`` (the folder store, :mod:`literate.core.store`) implements it today; the Postgres
store of H10-3 implements it next (SPEC §3.10). The members are exactly those that code outside
``core/store.py`` uses, plus the replacements for the places that still reach into the folder
(:data:`REACH_PAST`); ``tests/core/test_store_api.py`` fails when code outside the store uses a
``ProjectStore`` member that is not declared here.

Guarantees every store keeps (each method's docstring adds its own):

* **Logs are append-only.** No member updates or deletes a log record. ``read`` returns every record
  of a log in append order, each re-validated against the log's model.
* **Versions are numbered from 1 with no gaps** per document kind. A version, once written, is never
  replaced; a second writer of the same number gets ``StoreError``, never an overwrite.
* **A replaced document is replaced atomically.** A reader sees the old one or the new one, never a
  mix (papers, page text, search runs, notes, uploads, report artefacts, ``config.yaml``, meta).
* **``update_meta`` re-reads before merging**, so a store opened earlier never writes stale fields
  back over a newer change.
* **Lists are sorted by code point** (Python's ``sorted``; ``COLLATE "C"`` in Postgres).
* **Errors** are the :class:`~literate.core.store.StoreError` family: ``ProjectNotFoundError``,
  ``ProjectExistsError``, ``UnknownRecordError`` (a record that does not exist),
  ``RecordExistsError`` (a record that must be new), ``CorruptProjectError`` (a stored record
  that no longer validates). A bad name is ``InvalidNameError`` and an unknown log, kind or
  artefact ``ValueError``, raised before anything is read or written.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePath
from typing import TYPE_CHECKING, Any, BinaryIO, Literal, Protocol, overload, runtime_checkable

if TYPE_CHECKING:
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
    from literate.core.review_types import ReviewSettings
    from literate.core.store import DocumentKind, LogName, ProjectStore


@dataclass(frozen=True)
class StoredFile:
    """What a listing shows about a stored file: its name, size in bytes and last change (UTC)."""

    name: str
    size: int
    modified: datetime


REACH_PAST: dict[str, tuple[str, ...]] = {}
"""``ProjectStore`` members that code outside the store still uses although they are not in
:class:`Store`, each with the members that replace it. Empty since H10-2 switched the last call
sites (``path`` to ``location``, ``read_events_since``, ``last_event_number`` and
``layout_files``; ``version_path`` to ``version_info`` and ``read_version``;
``report_artifact_path`` to ``report_artifact_info`` and ``read_report_artifact_bytes``;
``file_path`` to ``open_file``; ``_write_meta`` to ``update_meta``); keep it empty."""


@runtime_checkable
class Store(Protocol):
    """One project's records. Open one with :meth:`open` or :meth:`create`.

    Runtime-checkable, so a pydantic field typed ``Store`` (``ToolContext.store``) still refuses
    an object that is not a store; the check looks only at which members exist.
    """

    # ---- projects ----------------------------------------------------------------------------

    @classmethod
    def create(
        cls,
        root: Path,
        slug: str,
        name: str,
        review_type: str,
        settings_bundle: str | None = None,
    ) -> Store:
        """Create a project and its meta; nothing is visible under ``slug`` until it is complete.

        ``root`` is where projects live (the projects folder; for Postgres, the file volume).

        Raises:
            InvalidNameError: The slug is not allowed. UnknownBundleError: unknown type or bundle.
            ProjectExistsError: The slug is taken.
        """
        ...

    @classmethod
    def open(cls, root: Path, slug: str) -> Store:
        """Open an existing project.

        Raises:
            InvalidNameError, ProjectNotFoundError, CorruptProjectError (the meta does not
            validate, names another slug or an unknown review type).
        """
        ...

    @staticmethod
    def list_projects(root: Path) -> list[str]:
        """Slugs of every complete project under ``root``, sorted."""
        ...

    @property
    def slug(self) -> str:
        """The project slug, fixed for life."""
        ...

    @property
    def location(self) -> str:
        """Where the project lives, as one string: unique per project in an installation, the
        same for every store object of it, so it serves as a lock key and can be shown and passed
        to another process that reopens it (the folder store: the absolute folder path)."""
        ...

    def branch(self, name: str, by: str, note: str = "") -> Store:
        """Make an attempt of this project (H13-4) and return its store: a new project named
        ``name`` holding a copy of every record of this one as it stands (logs, document versions,
        papers, page text, search runs, notes, uploads, attachments, report artefacts, config),
        then one ``attempt.started`` event by ``by`` whose data names the project it came from
        (``from``), the last event number copied (``point``) and ``note``. This project is never
        changed; the two share no record from then on (uploaded bytes may be shared by content
        hash, as they never change). The attempt's slug is made from its family's first project.

        Raises:
            AttemptsNotSupportedError: The store cannot make attempts (the folder store).
        """
        ...

    # ---- meta and config ---------------------------------------------------------------------

    @property
    def meta(self) -> ProjectMeta:
        """A copy of the meta as this object last read or wrote it (may lag another writer)."""
        ...

    @property
    def settings(self) -> ReviewSettings:
        """The project's settings bundle. Raises UnknownBundleError for a bundle not built in."""
        ...

    def update_meta(self, **changes: object) -> ProjectMeta:
        """Merge ``changes`` into the stored meta, re-read under a per-project lock, and replace it
        atomically; returns a copy. ``ValueError`` for ``slug``/``created``; a ``ValidationError``
        writes nothing."""
        ...

    def read_config_text(self) -> str | None:
        """The review config's text, or ``None`` if never written.

        CorruptProjectError: not UTF-8."""
        ...

    def write_config_text(self, text: str) -> None:
        """Replace the review config's text atomically."""
        ...

    # ---- versioned documents ------------------------------------------------------------------

    def list_versions(self, kind: DocumentKind) -> list[int]:
        """The version numbers of ``kind``, ascending (``[]`` when none)."""
        ...

    def write_version(self, kind: DocumentKind, text: str) -> int:
        """Add ``text`` as version (highest + 1) of ``kind`` and return the number. Never replaces:
        ``StoreError`` if that number appeared meanwhile."""
        ...

    def read_version(self, kind: DocumentKind, number: int) -> str:
        """One version's text. UnknownRecordError: no such version. CorruptProjectError: not
        UTF-8."""
        ...

    def read_latest(self, kind: DocumentKind) -> tuple[int, str] | None:
        """The highest version of ``kind`` and its text, or ``None``."""
        ...

    def version_info(self, kind: DocumentKind, number: int) -> StoredFile | None:
        """Name, size and time of one version, or ``None`` if it does not exist."""
        ...

    # ---- append-only logs ---------------------------------------------------------------------

    def append(self, log: LogName, record: StoreModel) -> None:
        """Append one record after re-validating it. ``TypeError``: not the log's model;
        ``ValidationError``: invalid values (nothing written); CorruptProjectError: log missing."""
        ...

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
        """Every record of ``log`` in append order. CorruptProjectError names a record that does
        not validate."""
        ...

    def read_events_since(self, after: int) -> list[tuple[int, Event]]:
        """The events numbered above ``after``, with their numbers, in append order.

        Numbers start at 1, grow in append order and are never reused, so ``after`` is a resumable
        cursor (the event stream's ids); they may skip (a blank line in a folder log keeps its
        number). A record still being written is not returned yet. A record that does not
        validate as an :class:`Event` keeps its number and is passed over, never raised: one bad
        record must not stop the event stream for every reader (the FastAPI stream sent such a line
        raw; skipping it is a deliberate change). Each event is returned as the
        validated model; the stream sends it re-serialised (``model_dump_json``), not the stored
        bytes.
        """
        ...

    def last_event_number(self) -> int:
        """The number of the latest event recorded (0 when none): a cursor for "only new ones"."""
        ...

    def read_decisions_since(self, after: int) -> tuple[int, list[Decision]]:
        """The decisions appended after cursor ``after`` (0: from the start), in append order, and
        the cursor to pass next time (#847). A cursor is the store's own (a byte offset of the
        folder log, a ``seq`` in Postgres): only one this method returned is passed back. A record
        still being written is not returned yet.

        Raises:
            CorruptProjectError: as :meth:`read` does for a record that cannot be read.
        """
        ...

    # ---- papers, page text, search runs, notes -------------------------------------------------

    def list_papers(self) -> list[str]:
        """Ids of every paper, sorted."""
        ...

    def has_paper(self, paper_id: str) -> bool:
        """Whether the paper exists."""
        ...

    def read_paper(self, paper_id: str) -> PaperRecord:
        """One paper. UnknownRecordError: none; CorruptProjectError: does not validate."""
        ...

    def read_papers(self) -> list[PaperRecord]:
        """Every paper, sorted by id: ``[read_paper(i) for i in list_papers()]`` in one read (a
        store with a database answers it with one query, #548). CorruptProjectError: one does not
        validate."""
        ...

    def write_paper(self, record: PaperRecord) -> None:
        """Create or atomically replace a paper (re-validated first)."""
        ...

    def write_pages(self, paper_id: str, pages: list[PageText]) -> str:
        """Create or replace a paper's page text; returns the key to store in ``text_path``
        (``text/<id>.pages.json`` in every store)."""
        ...

    def read_pages(self, paper_id: str) -> list[PageText]:
        """A paper's pages. UnknownRecordError: no text; CorruptProjectError: does not validate."""
        ...

    def list_search_runs(self) -> list[str]:
        """Ids of every search run, sorted."""
        ...

    def read_search_run(self, run_id: str) -> SearchRun:
        """One run. UnknownRecordError: none; CorruptProjectError: does not validate."""
        ...

    def write_search_run(self, run: SearchRun) -> None:
        """Create or atomically replace a search run."""
        ...

    def create_search_run(self, run: SearchRun) -> None:
        """Create a search run; RecordExistsError if the id exists, even by a racing writer."""
        ...

    def list_notes(self) -> list[str]:
        """Paper ids that have a note, sorted."""
        ...

    def read_note(self, paper_id: str) -> str | None:
        """A paper's note, or ``None``."""
        ...

    def write_note(self, paper_id: str, text: str) -> None:
        """Create or atomically replace a paper's note."""
        ...

    # ---- uploads and attachments ----------------------------------------------------------------

    def add_file(self, name: str, data: bytes) -> PurePath:
        """Store an upload, replacing the same name; only the result's ``.name`` (the stored
        name) is part of the contract. RecordExistsError: another upload differs only in case."""
        ...

    def list_files(self) -> list[str]:
        """Names of every upload, sorted (never a temporary file)."""
        ...

    def read_file(self, name: str) -> bytes:
        """An upload's bytes. UnknownRecordError: none."""
        ...

    def open_file(self, name: str) -> BinaryIO:
        """An upload opened for reading in binary, for streaming; the caller closes it.
        UnknownRecordError: none."""
        ...

    def add_attachment(self, name: str, data: bytes, text: str) -> str:
        """Store an attachment and its text; returns its name. RecordExistsError: one of that name
        is listed (withdraw it first: nothing given to an agent is overwritten)."""
        ...

    def list_attachments(self) -> list[str]:
        """Names of the listed (not withdrawn) attachments, sorted."""
        ...

    def read_attachment_text(self, name: str) -> str:
        """An attachment's extracted text. UnknownRecordError: none listed."""
        ...

    def withdraw_attachment(self, name: str) -> str:
        """Stop listing an attachment but keep it under a new name ``<nnn>-<name>`` (returned),
        numbered from 001 per project and never reused. UnknownRecordError: none listed."""
        ...

    def replace_attachment(self, name: str, data: bytes, text: str) -> str:
        """Withdraw the listed attachment ``name`` and store a new one under that name, as one
        step; returns the name the earlier one is kept under (as :meth:`withdraw_attachment`).
        A failure leaves the earlier one listed, with its text (#482). UnknownRecordError: none
        listed."""
        ...

    # ---- report artefacts and the bundle -------------------------------------------------------

    def write_report_artifact(self, name: str, content: str | bytes) -> PurePath:
        """Atomically replace a report artefact (regenerated, so not versioned); ``ValueError``
        for a name not in ``REPORT_ARTIFACTS``. Callers do not use the result."""
        ...

    def read_report_artifact(self, name: str) -> str:
        """An artefact's text. UnknownRecordError: not generated; CorruptProjectError: not UTF-8."""
        ...

    def read_report_artifact_bytes(self, name: str) -> bytes:
        """An artefact's bytes (``availability.zip`` is binary). UnknownRecordError: not
        generated."""
        ...

    def open_report_artifact(self, name: str) -> BinaryIO:
        """An artefact opened for binary reading, so a download is streamed rather than read
        whole; the caller closes it. UnknownRecordError: not generated."""
        ...

    def report_artifact_info(self, name: str) -> StoredFile | None:
        """Name, size and time of an artefact, or ``None`` if not generated."""
        ...

    def layout_files(self, names: Iterable[str]) -> list[tuple[str, bytes]]:
        """The project as the folder layout of SPEC §3.1 would hold it, for the data bundle:
        ``(path, bytes)`` for each top-level file in ``names`` and every file under each folder
        in ``names``, hidden files and links left out, sorted by path parts. A database store
        renders its records into the same paths and bytes."""
        ...


if TYPE_CHECKING:

    def _project_store_is_a_store(store: ProjectStore) -> Store:
        """Never called: mypy checks here that ``ProjectStore`` satisfies ``Store``."""
        return store
