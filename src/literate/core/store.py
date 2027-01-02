"""``ProjectStore``: the only class that writes to a project folder (SPEC §3.1).

Guarantees:

* every file write is atomic (temp file in the same directory, then ``os.replace``, then an fsync
  of the directory) so a reader sees the old file or the new one, never a partial one;
* versioned documents (brief, protocol, report) get a new ``vNNN`` file, created exclusively, so an
  existing version is never overwritten;
* the ``.jsonl`` logs are append-only: there is no method that truncates or rewrites one, and every
  record is re-validated against the log's model before it is written;
* every name that becomes a path component is validated by :mod:`literate.core.paths`;
* a project folder appears under its final name only once it is complete.

Nothing else in ``src/`` writes under a project folder; ``tests/core/test_store.py`` enforces that.
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import re
import shutil
import tempfile
import threading
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO, Literal, TypeVar, overload

import yaml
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
from literate.core.paths import SLUG_PATTERN, validate_filename, validate_id, validate_slug
from literate.core.review_types import REVIEW_TYPES, ReviewSettings, get_bundle, validate_bundle
from literate.core.store_api import StoredFile

_M = TypeVar("_M", bound=StoreModel)

META_FILE = "project.yaml"
CONFIG_FILE = "config.yaml"
"""The review's runtime, model and databases (:mod:`literate.core.review_config`)."""
TEMP_PREFIX = ".tmp-"
_WITHDRAWN = re.compile(r"^(\d{3,})-")
"""A withdrawn attachment's number, the prefix of its kept name."""
FILE_MODE = 0o600
"""The mode of every file the store writes, whichever write path made it: owner-only, as
``mkstemp`` gives, since a project holds papers and the person's notes (the ``O_EXCL`` fallback
would otherwise follow the umask)."""
SUBDIRS = ("brief", "protocol", "files", "papers", "text", "searches", "notes", "reports")

LogName = Literal[
    "decisions", "answers", "chat", "events", "costs", "retrievals", "studies", "appraisals"
]
LOGS: dict[str, type[StoreModel]] = {
    "decisions": Decision,
    "answers": Answer,
    "chat": ChatMessage,
    "events": Event,
    "costs": CostRecord,
    "retrievals": Retrieval,
    "studies": Study,
    "appraisals": Appraisal,
}
ADDED_LOGS = frozenset({"retrievals", "studies", "appraisals"})
"""Logs added after projects already existed (H8): a project made before them has no file, so a
missing one reads as empty and the first append creates it. Every other missing log is damage."""

DocumentKind = Literal[
    "brief",
    "protocol",
    "directions",
    "report",
    "query_plan",
    "snowball",
    "guide",
    "synthesis_plan",
    "certainty",
    "gap_analysis",
    "query_help",
    "scoping_state",
]
# kind -> (folder, file name pattern with the version number)
VERSIONED: dict[str, tuple[str, str]] = {
    "brief": ("brief", "brief.v{n:03d}.md"),
    "protocol": ("protocol", "questions.v{n:03d}.yaml"),
    "directions": ("protocol", "directions.v{n:03d}.yaml"),
    "report": ("reports", "report.v{n:03d}.md"),
    "query_plan": ("searches", "plan.v{n:03d}.yaml"),
    "snowball": ("searches", "snowball.v{n:03d}.yaml"),
    "guide": ("protocol", "screening-guide.v{n:03d}.yaml"),
    "synthesis_plan": ("reports", "synthesis-plan.v{n:03d}.yaml"),
    "certainty": ("reports", "certainty.v{n:03d}.yaml"),
    "gap_analysis": ("searches", "gaps.v{n:03d}.yaml"),
    "query_help": ("searches", "help.v{n:03d}.yaml"),  # #960, apart from gather.search's plan
    "scoping_state": ("protocol", "interview-state.v{n:03d}.json"),  # #1070, grounded interview
}


def _version_regex(pattern: str) -> re.Pattern[str]:
    """Regex that fullmatches a version file name for ``pattern`` and captures the number."""
    prefix, suffix = pattern.split("{n:03d}")
    return re.compile(re.escape(prefix) + r"(\d{3,})" + re.escape(suffix))


_VERSION_RES = {kind: _version_regex(pattern) for kind, (_, pattern) in VERSIONED.items()}

REPORT_ARTIFACTS = frozenset(
    {
        "prisma.json",
        "prisma.md",
        "references.bib",
        "papers.csv",
        "screening.csv",
        "charting.csv",
        "search_strategy.md",
        "search_strategy.csv",
        "prisma_scr_checklist.md",
        "prisma_scr_checklist.csv",
        "appraisal.csv",
        "methods.md",
        "availability.zip",
        "fulltext_excluded.csv",
        "prisma_2020_checklist.md",
        "prisma_2020_checklist.csv",
    }
)

# errno values meaning "this file system cannot hard-link"; any other OSError from os.link is real
_NO_HARDLINK_ERRNOS = frozenset({errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EXDEV})


class StoreError(Exception):
    """Base class for project store errors."""


class ProjectNotFoundError(StoreError):
    """No project folder (or no ``project.yaml``) at the given root and slug."""


class ProjectExistsError(StoreError):
    """A project folder with this slug already exists."""


class UnknownRecordError(StoreError):
    """A paper, page text, search run, note, file or document version that does not exist."""


class RecordExistsError(StoreError):
    """A record that must be new already exists (for example a search run id)."""


class UnstorableValueError(StoreError):
    """A value a store cannot keep as given (for example a NUL character, which Postgres cannot
    store): the caller's input, refused before anything is written."""


class CorruptProjectError(StoreError):
    """A project file exists but cannot be parsed or validated."""


class AttemptsNotSupportedError(StoreError):
    """The store cannot make an attempt of a project (H13-4): the folder store of the CLI."""


ATTEMPT_STARTED = "attempt.started"
"""The kind of the event that opens an attempt's own records (H13-4, :meth:`Store.branch`)."""


def _fsync_dir(folder: Path) -> None:
    """Flush a directory entry change (a rename or a new file) to disk.

    Skipped on Windows, where a directory cannot be opened for fsync; the write itself is still
    atomic there, only its durability across a power loss is weaker.
    """
    if os.name == "nt":  # pragma: no cover - platform specific
        return
    fd = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_temp(target: Path, data: bytes) -> str:
    """Write ``data`` to a fsynced temp file next to ``target`` and return the temp path.

    If writing fails the temp file is removed before the error propagates.
    """
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=TEMP_PREFIX, suffix="~")
    try:
        with os.fdopen(fd, "wb") as handle:  # closes fd on any failure below
            os.fchmod(handle.fileno(), FILE_MODE)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise
    return tmp_name


def _atomic_write(target: Path, data: bytes) -> None:
    """Replace ``target`` with ``data`` so that readers see either the old file or the new one."""
    tmp_name: str | None = None
    try:
        tmp_name = _write_temp(target, data)
        os.replace(tmp_name, target)
        _fsync_dir(target.parent)
    except BaseException:
        if tmp_name is not None:
            Path(tmp_name).unlink(missing_ok=True)
        raise


def _atomic_create(target: Path, data: bytes) -> None:
    """Create ``target`` with ``data``; fail if it already exists (never overwrite).

    The fsynced temp file is hard-linked into place, which is atomic and exclusive. On a file system
    without hard links (exFAT, some network mounts) the fallback is an exclusive ``O_EXCL`` create
    followed by the write, which is still never an overwrite but can briefly expose a partial file.
    """
    tmp_name: str | None = None
    try:
        tmp_name = _write_temp(target, data)
        try:
            os.link(tmp_name, target)  # fails with FileExistsError instead of replacing
        except FileExistsError as exc:
            raise StoreError(f"refusing to overwrite existing {target}") from exc
        except OSError as exc:
            if exc.errno not in _NO_HARDLINK_ERRNOS:
                raise
            _exclusive_write(target, data)  # hard links unsupported here
        _fsync_dir(target.parent)
    finally:
        if tmp_name is not None:
            Path(tmp_name).unlink(missing_ok=True)


def _exclusive_write(target: Path, data: bytes) -> None:
    """Create ``target`` with ``O_EXCL`` and write ``data``; raise ``StoreError`` if it exists.

    A failure after the create removes the partial file, so a version count never sees it.
    """
    try:
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, FILE_MODE)
    except FileExistsError as exc:
        raise StoreError(f"refusing to overwrite existing {target}") from exc
    try:
        with os.fdopen(fd, "wb") as handle:  # closes fd on any failure below
            os.fchmod(handle.fileno(), FILE_MODE)  # the umask applies to os.open's mode
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        target.unlink(missing_ok=True)
        raise


def _append_line(target: Path, line: str) -> None:
    """Append one line (no newline inside) to ``target`` and flush it to disk."""
    if "\n" in line:
        raise ValueError("a log record must serialise to a single line")
    # O_CREAT with the owner-only mode: an added log (ADDED_LOGS) is created by its first append.
    fd = os.open(target, os.O_WRONLY | os.O_APPEND | os.O_CREAT, FILE_MODE)
    with open(fd, "a", encoding="utf-8") as handle:
        handle.write(line + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def _dump_json(value: Any) -> bytes:
    """Serialise a JSON value (already in ``model_dump(mode="json")`` form) with sorted keys."""
    return (json.dumps(value, indent=2, sort_keys=True) + "\n").encode()


def _validated(record: StoreModel) -> dict[str, Any]:
    """Re-validate ``record`` from its field values and return its JSON form.

    ``model_copy(update=...)`` and ``model_construct`` bypass validation, so every write checks the
    values again rather than trusting the instance.
    """
    model = type(record)
    return model.model_validate(record.model_dump(mode="json")).model_dump(mode="json")


def _read_text(target: Path, what: str) -> str:
    """Read a UTF-8 text file, raising ``CorruptProjectError`` if it is not valid UTF-8."""
    try:
        return target.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise CorruptProjectError(f"{what} ({target.name}) is not valid UTF-8: {exc}") from exc


def _stored_file(target: Path) -> StoredFile | None:
    """Name, size and modification time of ``target``, or ``None`` if it is not a file."""
    if not target.is_file():
        return None
    stat = target.stat()
    return StoredFile(target.name, stat.st_size, datetime.fromtimestamp(stat.st_mtime, tz=UTC))


def _load_json(target: Path, what: str) -> Any:
    """Parse a JSON file, raising ``CorruptProjectError`` if it cannot be read as JSON."""
    try:
        return json.loads(target.read_bytes())
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise CorruptProjectError(f"{what} ({target.name}) is not valid JSON: {exc}") from exc


_META_LOCKS: dict[Path, threading.RLock] = {}
_META_LOCKS_GUARD = threading.Lock()


def _meta_lock(path: Path) -> threading.RLock:
    with _META_LOCKS_GUARD:
        return _META_LOCKS.setdefault(path.resolve(), threading.RLock())


def _load_meta(path: Path, slug: str) -> ProjectMeta:
    """Read and validate ``project.yaml`` of the project folder ``path``."""
    meta_file = path / META_FILE
    try:
        with open(meta_file, encoding="utf-8") as handle:
            raw = yaml.safe_load(handle)
        meta = ProjectMeta.model_validate(raw)
    except (OSError, yaml.YAMLError, ValidationError) as exc:
        raise CorruptProjectError(f"{meta_file} is not a valid project file: {exc}") from exc
    if meta.slug != slug:
        raise CorruptProjectError(
            f"{meta_file} names slug {meta.slug!r} but the folder is {slug!r}"
        )
    if meta.review_type not in REVIEW_TYPES:
        # every stage reads the type (the method guides, the protocol schema): refuse it here, once,
        # rather than as an unrecorded failure inside an agent turn (#263)
        raise CorruptProjectError(
            f"{meta_file} names review type {meta.review_type!r}; expected one of "
            f"{', '.join(REVIEW_TYPES)}"
        )
    return meta


class ProjectStore:
    """All reads and writes for one project folder ``<root>/<slug>/``.

    Create with :meth:`create` or :meth:`open`; the constructor is for internal use.
    """

    def __init__(self, path: Path, meta: ProjectMeta) -> None:
        self._path = path
        self._meta = meta

    # ---- lifecycle -------------------------------------------------------------------------------

    @classmethod
    def create(
        cls,
        root: Path,
        slug: str,
        name: str,
        review_type: str,
        settings_bundle: str | None = None,
    ) -> ProjectStore:
        """Create the folder layout and ``project.yaml`` for a new project.

        Args:
            root: Folder that holds all projects (see :func:`literate.core.paths.projects_root`).
            slug: Project folder name; validated before anything is created.
            name: Human-readable project name.
            review_type: ``scoping``, ``systematic`` or ``rapid``.
            settings_bundle: Name of a built-in settings bundle; defaults to ``review_type``.

        Raises:
            InvalidNameError: The slug is not allowed; nothing is created.
            UnknownBundleError: The review type or bundle is not known; nothing is created.
            ProjectExistsError: The folder already exists.
        """
        validate_slug(slug)
        validate_bundle(review_type, settings_bundle)
        root = Path(root)
        path = root / slug
        if path.exists():
            raise ProjectExistsError(f"project {slug!r} already exists at {path}")
        meta = ProjectMeta(
            slug=slug,
            name=name,
            review_type=review_type,
            settings_bundle=settings_bundle or review_type,
        )
        # Build the layout under a temporary name and rename it into place last, so a crash or an
        # error part-way never leaves a half-made folder under the real slug.
        root.mkdir(parents=True, exist_ok=True)
        building = root / f"{TEMP_PREFIX}{slug}-{uuid.uuid4().hex}"
        try:
            building.mkdir()
            for sub in SUBDIRS:
                (building / sub).mkdir()
            for log in LOGS:
                (building / f"{log}.jsonl").touch(mode=FILE_MODE)
                (building / f"{log}.jsonl").chmod(FILE_MODE)  # touch's mode is subject to the umask
            store = cls(building, meta)
            store._write_meta(meta)
            os.rename(building, path)
        except BaseException:
            shutil.rmtree(building, ignore_errors=True)
            raise
        store._path = path
        _fsync_dir(root)  # after the rename: the project exists even if this raises
        return store

    def branch(self, name: str, by: str, note: str = "") -> ProjectStore:
        """Attempts (H13-4) are kept by the server only: a project folder has no record of the
        project it came from, so the folder store refuses, before anything is written.

        Raises:
            AttemptsNotSupportedError: Always.
        """
        raise AttemptsNotSupportedError(
            f"project {self.slug!r} is a folder of the command line, which cannot make attempts:"
            " make an attempt on the server (Postgres store), where the attempt and the project it"
            " came from are kept side by side"
        )

    @classmethod
    def open(cls, root: Path, slug: str) -> ProjectStore:
        """Open an existing project.

        Raises:
            InvalidNameError: The slug is not allowed.
            ProjectNotFoundError: There is no ``project.yaml`` for this slug under ``root``.
            CorruptProjectError: ``project.yaml`` cannot be parsed, fails validation, names a
                different slug than its folder, or names an unknown review type.
        """
        validate_slug(slug)
        path = Path(root) / slug
        if not (path / META_FILE).is_file():
            raise ProjectNotFoundError(f"no project {slug!r} under {root}")
        return cls(path, _load_meta(path, slug))

    @staticmethod
    def list_projects(root: Path) -> list[str]:
        """Slugs of all projects under ``root`` (valid slugs with a ``project.yaml``), sorted."""
        root = Path(root)
        if not root.is_dir():
            return []
        return sorted(
            p.name
            for p in root.iterdir()
            if SLUG_PATTERN.fullmatch(p.name) and (p / META_FILE).is_file()
        )

    @property
    def path(self) -> Path:
        """The project folder."""
        return self._path

    @property
    def slug(self) -> str:
        """The project slug (folder name)."""
        return self._meta.slug

    @property
    def location(self) -> str:
        """The project folder's absolute, resolved path (``Store.location``)."""
        return str(self._path.resolve())

    # ---- project.yaml ----------------------------------------------------------------------------

    @property
    def meta(self) -> ProjectMeta:
        """A copy of the current ``project.yaml`` contents."""
        return self._meta.model_copy(deep=True)

    @property
    def settings(self) -> ReviewSettings:
        """The settings bundle this project was created with (SPEC §3.3).

        Raises:
            UnknownBundleError: ``project.yaml`` names a bundle this build does not have.
        """
        return get_bundle(self._meta.settings_bundle)

    def update_meta(self, **changes: object) -> ProjectMeta:
        """Apply ``changes`` to ``project.yaml`` atomically and return the new metadata.

        Raises:
            ValueError: An attempt to change ``slug`` or ``created``, which are fixed for life.
            pydantic.ValidationError: An unknown field or an invalid value; nothing is written.
        """
        fixed = {"slug", "created"} & changes.keys()
        if fixed:
            raise ValueError(
                f"cannot change {sorted(fixed)}: they are fixed when the project is created"
            )
        # Read-merge-write on what is on disk, under a lock shared by every store object of this
        # project in the process: a store opened earlier (a cached, stale meta) must never write its
        # old fields back over a newer change, such as an approval's protocol_version.
        with _meta_lock(self._path):
            current = _load_meta(self._path, self._meta.slug)
            meta = ProjectMeta.model_validate({**current.model_dump(), **changes})
            self._write_meta(meta)
        return self.meta

    def _write_meta(self, meta: ProjectMeta) -> None:
        text = yaml.safe_dump(meta.model_dump(mode="json"), sort_keys=False)
        _atomic_write(self._path / META_FILE, text.encode("utf-8"))
        self._meta = meta

    # ---- review config ---------------------------------------------------------------------------

    def read_config_text(self) -> str | None:
        """The text of ``config.yaml`` (the review's runtime, model and databases), if any.

        Raises:
            CorruptProjectError: The file is not valid UTF-8.
        """
        target = self._path / CONFIG_FILE
        return _read_text(target, CONFIG_FILE) if target.is_file() else None

    def write_config_text(self, text: str) -> None:
        """Replace ``config.yaml`` atomically; :mod:`literate.core.review_config` validates it."""
        _atomic_write(self._path / CONFIG_FILE, text.encode("utf-8"))

    # ---- versioned documents ---------------------------------------------------------------------

    def _version_dir(self, kind: str) -> tuple[Path, str]:
        if kind not in VERSIONED:
            raise ValueError(f"unknown document kind {kind!r}; expected one of {sorted(VERSIONED)}")
        folder, pattern = VERSIONED[kind]
        return self._path / folder, pattern

    def list_versions(self, kind: DocumentKind) -> list[int]:
        """Version numbers present for ``kind`` (``brief``, ``protocol``, ``report``), ascending."""
        folder, _ = self._version_dir(kind)
        regex = _VERSION_RES[kind]
        versions = []
        for file in folder.iterdir():
            match = regex.fullmatch(file.name)
            if match:
                versions.append(int(match.group(1)))
        return sorted(versions)

    def write_version(self, kind: DocumentKind, text: str) -> int:
        """Write ``text`` as the next version of ``kind`` and return its number (starting at 1).

        A version file is never overwritten: the next number is one above the highest present,
        and the file is created exclusively, so a duplicate number is an error, not a replacement.
        """
        folder, pattern = self._version_dir(kind)
        number = (self.list_versions(kind) or [0])[-1] + 1
        target = folder / pattern.format(n=number)
        _atomic_create(target, text.encode("utf-8"))
        return number

    def version_path(self, kind: DocumentKind, number: int) -> Path | None:
        """Where one version of ``kind`` is, or ``None`` if it does not exist."""
        folder, pattern = self._version_dir(kind)
        target = folder / pattern.format(n=number)
        return target if target.is_file() else None

    def version_info(self, kind: DocumentKind, number: int) -> StoredFile | None:
        """Name, size and time of one version of ``kind``, or ``None`` if it does not exist."""
        folder, pattern = self._version_dir(kind)
        return _stored_file(folder / pattern.format(n=number))

    def read_version(self, kind: DocumentKind, number: int) -> str:
        """Text of one version of ``kind``.

        Raises:
            UnknownRecordError: That version does not exist.
            CorruptProjectError: The file is not valid UTF-8.
        """
        folder, pattern = self._version_dir(kind)
        target = folder / pattern.format(n=number)
        if not target.is_file():
            raise UnknownRecordError(f"no {kind} version {number}")
        return _read_text(target, f"{kind} version {number}")

    def read_latest(self, kind: DocumentKind) -> tuple[int, str] | None:
        """The highest version number of ``kind`` and its text, or ``None`` if there is none."""
        versions = self.list_versions(kind)
        if not versions:
            return None
        return versions[-1], self.read_version(kind, versions[-1])

    # ---- append-only logs ------------------------------------------------------------------------

    def _log_file(self, log: str) -> tuple[Path, type[StoreModel]]:
        if log not in LOGS:
            raise ValueError(f"unknown log {log!r}; expected one of {sorted(LOGS)}")
        target = self._path / f"{log}.jsonl"
        if not target.is_file():
            if log in ADDED_LOGS and not target.exists():
                return target, LOGS[log]
            raise CorruptProjectError(f"{target.name} is missing from the project folder")
        return target, LOGS[log]

    def append(self, log: LogName, record: StoreModel) -> None:
        """Append one record to a log. The record must be an instance of the log's model.

        The record is re-validated from its field values before writing, so a record built with
        ``model_construct`` or mutated into an invalid state is rejected and the log stays readable.

        Raises:
            ValueError: Unknown log name.
            TypeError: The record is not the right model for this log.
            pydantic.ValidationError: The record's current values are not valid for the model.
            CorruptProjectError: The log file has been removed from the project folder.
        """
        target, model = self._log_file(log)
        if not isinstance(record, model):
            raise TypeError(f"log {log!r} takes {model.__name__}, not {type(record).__name__}")
        _append_line(target, json.dumps(_validated(record), sort_keys=True))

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
        """All records of a log, in the order they were appended.

        Raises:
            CorruptProjectError: The log file is missing, or a line cannot be parsed or validated
                (the message names the line).
        """
        target, model = self._log_file(log)
        records: list[StoreModel] = []
        if not target.exists():  # an added log a project made before it has not written yet
            return records
        with open(target, encoding="utf-8") as handle:
            for number, line in enumerate(handle, start=1):
                if not line.strip():
                    continue
                try:
                    records.append(model.model_validate(json.loads(line)))
                except (json.JSONDecodeError, ValidationError) as exc:
                    raise CorruptProjectError(f"{target.name} line {number}: {exc}") from exc
        return records

    def read_events_since(self, after: int) -> list[tuple[int, Event]]:
        """Events after line ``after`` of ``events.jsonl``, each with its 1-based line number.

        Only complete lines count (one still being written waits for the next call). A blank
        line, or one that does not validate as an :class:`Event`, keeps its number but is not
        returned: one bad line must not stop the stream for every reader. This is a change: the
        FastAPI stream skipped only blank lines and sent a bad one to the browser as it was, and
        it tolerated a missing log, which raises here (``create`` always writes the log, so H10-2
        can rely on it). The folder store re-reads the file on each call; that cost is accepted
        here (the stream polls once a second) and gone with the Postgres store.

        Raises:
            CorruptProjectError: The log is missing.
        """
        target, _ = self._log_file("events")
        *complete, _pending = target.read_bytes().split(b"\n")
        events = []
        for number, raw in enumerate(complete, start=1):
            if number <= after or not raw.strip():
                continue
            try:
                events.append((number, Event.model_validate_json(raw)))
            except ValidationError:
                continue  # passed over, as the stream always has (see the docstring)
        return events

    def read_decisions_since(self, after: int) -> tuple[int, list[Decision]]:
        """Decisions after byte ``after`` of ``decisions.jsonl``, and the offset after the last
        complete line: only the new bytes are read, so a caller that keeps the cursor pays for
        what was appended, not the whole log (#847).

        Raises:
            CorruptProjectError: The log is missing, or a line cannot be parsed or validated.
        """
        target, _ = self._log_file("decisions")
        with open(target, "rb") as handle:
            handle.seek(after)
            data = handle.read()
        end = data.rfind(b"\n") + 1  # complete lines only: a line being written waits
        records: list[Decision] = []
        offset = after
        for line in data[:end].split(b"\n")[:-1]:
            start, offset = offset, offset + len(line) + 1
            if not line.strip():
                continue
            try:
                records.append(Decision.model_validate_json(line))
            except ValidationError as exc:
                raise CorruptProjectError(f"{target.name} at byte {start}: {exc}") from exc
        return after + end, records

    def last_event_number(self) -> int:
        """The number of complete lines in ``events.jsonl`` (0 for none).

        Raises:
            CorruptProjectError: The log is missing.
        """
        target, _ = self._log_file("events")
        return target.read_bytes().count(b"\n")

    # ---- papers and page text --------------------------------------------------------------------

    def _paper_file(self, paper_id: str) -> Path:
        return self._path / "papers" / f"{validate_id(paper_id, 'paper id')}.json"

    def write_paper(self, record: PaperRecord) -> None:
        """Create or replace ``papers/<id>.json``."""
        _atomic_write(self._paper_file(record.id), _dump_json(_validated(record)))

    def read_paper(self, paper_id: str) -> PaperRecord:
        """Read one paper record.

        Raises:
            UnknownRecordError: No such paper.
            CorruptProjectError: The file is not valid JSON or not a valid record.
        """
        target = self._paper_file(paper_id)
        if not target.is_file():
            raise UnknownRecordError(f"no paper {paper_id!r}")
        return self._validate_file(PaperRecord, _load_json(target, "paper"), target)

    @staticmethod
    def _validate_file(model: type[_M], raw: Any, target: Path) -> _M:
        try:
            return model.model_validate(raw)
        except ValidationError as exc:
            raise CorruptProjectError(
                f"{target.name} is not a valid {model.__name__}: {exc}"
            ) from exc

    def has_paper(self, paper_id: str) -> bool:
        """Whether ``papers/<id>.json`` exists."""
        return self._paper_file(paper_id).is_file()

    def list_papers(self) -> list[str]:
        """Ids of all papers in the library, sorted."""
        return sorted(p.stem for p in (self._path / "papers").glob("*.json"))

    def read_papers(self) -> list[PaperRecord]:
        """Every paper, sorted by id (each file read once)."""
        return [self.read_paper(paper_id) for paper_id in self.list_papers()]

    def _pages_file(self, paper_id: str) -> Path:
        return self._path / "text" / f"{validate_id(paper_id, 'paper id')}.pages.json"

    def write_pages(self, paper_id: str, pages: list[PageText]) -> str:
        """Write ``text/<id>.pages.json`` and return its path relative to the project folder."""
        target = self._pages_file(paper_id)
        _atomic_write(target, _dump_json([_validated(p) for p in pages]))
        return str(target.relative_to(self._path))

    def read_pages(self, paper_id: str) -> list[PageText]:
        """Read the page map of a paper.

        Raises:
            UnknownRecordError: The paper has no extracted text.
            CorruptProjectError: The file is not valid JSON or not a list of pages.
        """
        target = self._pages_file(paper_id)
        if not target.is_file():
            raise UnknownRecordError(f"no page text for paper {paper_id!r}")
        raw = _load_json(target, "page text")
        if not isinstance(raw, list):
            raise CorruptProjectError(f"{target.name} is not a list of pages")
        return [self._validate_file(PageText, item, target) for item in raw]

    # ---- search runs -----------------------------------------------------------------------------

    def _search_file(self, run_id: str) -> Path:
        return self._path / "searches" / f"{validate_id(run_id, 'run id')}.json"

    def write_search_run(self, run: SearchRun) -> None:
        """Create or replace ``searches/<run_id>.json``."""
        _atomic_write(self._search_file(run.run_id), _dump_json(_validated(run)))

    def create_search_run(self, run: SearchRun) -> None:
        """Create ``searches/<run_id>.json``; never replaces an existing run.

        Raises:
            RecordExistsError: a run with that id exists.
        """
        target = self._search_file(run.run_id)
        if target.exists():
            raise RecordExistsError(f"search run {run.run_id!r} exists")
        try:
            _atomic_create(target, _dump_json(_validated(run)))
        except StoreError as exc:  # created by someone else between the check and the link
            if target.exists():
                raise RecordExistsError(f"search run {run.run_id!r} exists") from exc
            raise

    def read_search_run(self, run_id: str) -> SearchRun:
        """Read one search run.

        Raises:
            UnknownRecordError: No such run.
            CorruptProjectError: The file is not valid JSON or not a valid run.
        """
        target = self._search_file(run_id)
        if not target.is_file():
            raise UnknownRecordError(f"no search run {run_id!r}")
        return self._validate_file(SearchRun, _load_json(target, "search run"), target)

    def list_search_runs(self) -> list[str]:
        """Ids of all search runs, sorted."""
        return sorted(p.stem for p in (self._path / "searches").glob("*.json"))

    # ---- notes -----------------------------------------------------------------------------------

    def _note_file(self, paper_id: str) -> Path:
        return self._path / "notes" / f"{validate_id(paper_id, 'paper id')}.md"

    def write_note(self, paper_id: str, text: str) -> None:
        """Create or replace the manual review note ``notes/<paper_id>.md``."""
        _atomic_write(self._note_file(paper_id), text.encode("utf-8"))

    def list_notes(self) -> list[str]:
        """Paper ids that have a manual note, sorted."""
        folder = self._path / "notes"
        return sorted(p.stem for p in folder.glob("*.md")) if folder.is_dir() else []

    def read_note(self, paper_id: str) -> str | None:
        """The manual note for a paper, or ``None`` if there is none.

        Raises:
            CorruptProjectError: The note is not valid UTF-8.
        """
        target = self._note_file(paper_id)
        return _read_text(target, f"note for {paper_id}") if target.is_file() else None

    # ---- uploads ---------------------------------------------------------------------------------

    def add_file(self, name: str, data: bytes) -> Path:
        """Store an upload as ``files/<name>`` (replacing one of the same name) and return its path.

        Raises:
            RecordExistsError: Another upload's name differs from ``name`` only in case. On a
                case-insensitive file system (the macOS default) they are one file, and writing
                would silently replace it.
        """
        name = validate_filename(name)
        files = self.list_files()
        clash = [f for f in files if f != name and f.casefold() == name.casefold()]
        if clash and name not in files:  # the exact name always replaces itself
            raise RecordExistsError(
                f"files/{clash[0]} differs from {name!r} only in case; rename the upload"
            )
        target = self._path / "files" / name
        _atomic_write(target, data)
        return target

    def file_path(self, name: str) -> Path:
        """Path of an upload.

        Raises:
            UnknownRecordError: No such file.
        """
        target = self._path / "files" / validate_filename(name)
        if not target.is_file():
            raise UnknownRecordError(f"no file {name!r}")
        return target

    def read_file(self, name: str) -> bytes:
        """Contents of an upload."""
        return self.file_path(name).read_bytes()

    def open_file(self, name: str) -> BinaryIO:
        """An upload opened for binary reading; the caller closes it.

        Raises:
            UnknownRecordError: No such file.
        """
        return self.file_path(name).open("rb")

    def list_files(self) -> list[str]:
        """Names of all uploads, sorted. Leftover temp files (``.tmp-…``) are never listed."""
        return sorted(
            p.name
            for p in (self._path / "files").iterdir()
            if p.is_file() and not p.name.startswith(TEMP_PREFIX)
        )

    # ---- attachments (the person's own documents for scoping; never papers) ----------------------

    def add_attachment(self, name: str, data: bytes, text: str) -> str:
        """Store an attachment and its extracted text; returns its (normalised) name.

        An attachment of the same name must be withdrawn first (:meth:`withdraw_attachment`), so
        nothing the agents were given is ever overwritten.

        Raises:
            RecordExistsError: an attachment of that name is still listed.
        """
        name = validate_filename(name)
        if name in self.list_attachments():
            raise RecordExistsError(f"attachment {name!r} exists; withdraw it first")
        folder = self._path / "attachments"
        (folder / "files").mkdir(parents=True, exist_ok=True)
        (folder / "text").mkdir(parents=True, exist_ok=True)
        _atomic_write(folder / "text" / f"{name}.txt", text.encode("utf-8"))
        _atomic_write(folder / "files" / name, data)  # last: an attachment is listed by its file
        return name

    def list_attachments(self) -> list[str]:
        """Names of the attachments, sorted (none in a project made before they existed)."""
        folder = self._path / "attachments" / "files"
        if not folder.is_dir():
            return []
        return sorted(
            p.name for p in folder.iterdir() if p.is_file() and not p.name.startswith(TEMP_PREFIX)
        )

    def read_attachment_text(self, name: str) -> str:
        """The extracted text of an attachment.

        Raises:
            UnknownRecordError: No such attachment.
        """
        target = self._path / "attachments" / "text" / f"{validate_filename(name)}.txt"
        if not target.is_file():
            raise UnknownRecordError(f"no attachment {name!r}")
        return _read_text(target, f"attachment {name}")

    def withdraw_attachment(self, name: str) -> str:
        """Stop listing an attachment: its file and text move to ``attachments/withdrawn/`` under
        a new name (``<n>-<name>``), so the record of what the agents were given is kept.

        Raises:
            UnknownRecordError: No such attachment.
        """
        name = validate_filename(name)
        folder = self._path / "attachments"
        original = folder / "files" / name
        if not original.is_file():
            raise UnknownRecordError(f"no attachment {name!r}")
        withdrawn = folder / "withdrawn"
        kept = self._withdrawn_name(name)
        text = folder / "text" / f"{name}.txt"
        if text.is_file():
            text.rename(withdrawn / f"{kept}.txt")
        original.rename(withdrawn / kept)  # last: until it moves, the attachment is listed
        _fsync_dir(withdrawn)
        return kept

    def _withdrawn_name(self, name: str) -> str:
        """The name a withdrawn copy of ``name`` is kept under: one above the highest number in
        ``attachments/withdrawn/`` (made if missing), never one already used."""
        withdrawn = self._path / "attachments" / "withdrawn"
        withdrawn.mkdir(exist_ok=True)
        numbers = [int(m.group(1)) for p in withdrawn.iterdir() if (m := _WITHDRAWN.match(p.name))]
        number = max(numbers, default=0) + 1
        while any(withdrawn.glob(f"{number:03d}-*")):  # never replace a withdrawn copy
            number += 1
        return f"{number:03d}-{name}"

    def replace_attachment(self, name: str, data: bytes, text: str) -> str:
        """Withdraw the listed attachment and store a new one under its name; returns the name
        the earlier one is kept under.

        The new file and text are written to temporary files first, so the step most likely to
        fail (no space, no permission) happens before anything moves. Then the earlier text and
        file move to ``attachments/withdrawn/``, the new ones are renamed into place and the
        folders are flushed, all under one rollback: an error at any of those steps removes what
        was put in place and moves the earlier text and file back, so the earlier attachment is
        listed with its text again (#482). A process killed part way is not covered: a file
        system has no single operation for the exchange.

        Raises:
            UnknownRecordError: No such attachment.
        """
        name = validate_filename(name)
        folder = self._path / "attachments"
        old_file, old_text = folder / "files" / name, folder / "text" / f"{name}.txt"
        if not old_file.is_file():
            raise UnknownRecordError(f"no attachment {name!r}")
        (folder / "text").mkdir(parents=True, exist_ok=True)
        kept = self._withdrawn_name(name)
        kept_file, kept_text = folder / "withdrawn" / kept, folder / "withdrawn" / f"{kept}.txt"
        temps: list[str] = []
        moved_text = moved_file = placed_text = False
        try:
            temps.append(_write_temp(old_text, text.encode("utf-8")))
            temps.append(_write_temp(old_file, data))
            if old_text.is_file():
                old_text.rename(kept_text)
                moved_text = True
            old_file.rename(kept_file)  # until it moves, the earlier attachment is listed
            moved_file = True
            os.replace(temps[0], old_text)
            placed_text = True
            os.replace(temps[1], old_file)  # last: an attachment is listed by its file
            for changed in (folder / "withdrawn", folder / "text", folder / "files"):
                _fsync_dir(changed)
        except BaseException:
            # put the earlier file and text back over the new ones; each step on its own, so a
            # second error in one does not keep the other from running
            with contextlib.suppress(OSError):
                if moved_file:
                    os.replace(kept_file, old_file)
            with contextlib.suppress(OSError):
                if moved_text:
                    os.replace(kept_text, old_text)
                elif placed_text:  # there was no earlier text: the new one goes
                    old_text.unlink(missing_ok=True)
            raise
        finally:
            for temp in temps:
                Path(temp).unlink(missing_ok=True)
        return kept

    # ---- report artefacts ------------------------------------------------------------------------

    def _artifact_file(self, name: str) -> Path:
        if name not in REPORT_ARTIFACTS:
            raise ValueError(
                f"unknown report artefact {name!r}; expected one of {sorted(REPORT_ARTIFACTS)}"
            )
        return self._path / "reports" / name

    def write_report_artifact(self, name: str, content: str | bytes) -> Path:
        """Atomically replace ``reports/<name>``, one of :data:`REPORT_ARTIFACTS` (the files the
        export writes: ``prisma.json``, ``prisma.md``, ``references.bib``, ``papers.csv``,
        ``screening.csv``, ``charting.csv``).

        These are regenerated outputs, so they are replaced rather than versioned; the report text
        itself is versioned through :meth:`write_version`.
        """
        target = self._artifact_file(name)
        data = content.encode("utf-8") if isinstance(content, str) else content
        _atomic_write(target, data)
        return target

    def report_artifact_path(self, name: str) -> Path | None:
        """Where a report artefact is, or ``None`` if it has not been generated.

        Raises:
            ValueError: ``name`` is not a report artefact.
        """
        target = self._artifact_file(name)
        return target if target.is_file() else None

    def read_report_artifact(self, name: str) -> str:
        """Text of a report artefact.

        Raises:
            UnknownRecordError: Not generated yet.
            CorruptProjectError: The file is not valid UTF-8.
        """
        target = self._artifact_file(name)
        if not target.is_file():
            raise UnknownRecordError(f"report artefact {name!r} has not been generated")
        return _read_text(target, f"report artefact {name}")

    def read_report_artifact_bytes(self, name: str) -> bytes:
        """Bytes of a report artefact.

        Raises:
            UnknownRecordError: Not generated yet.
        """
        target = self._artifact_file(name)
        if not target.is_file():
            raise UnknownRecordError(f"report artefact {name!r} has not been generated")
        return target.read_bytes()

    def open_report_artifact(self, name: str) -> BinaryIO:
        """A report artefact opened for binary reading; the caller closes it. A regeneration
        replaces the file, so an open handle keeps reading the bytes it was opened on.

        Raises:
            UnknownRecordError: Not generated yet.
        """
        try:
            return self._artifact_file(name).open("rb")
        except FileNotFoundError as exc:
            raise UnknownRecordError(f"report artefact {name!r} has not been generated") from exc

    def report_artifact_info(self, name: str) -> StoredFile | None:
        """Name, size and time of a report artefact, or ``None`` if it has not been generated.

        Raises:
            ValueError: ``name`` is not a report artefact.
        """
        return _stored_file(self._artifact_file(name))

    # ---- the data bundle -------------------------------------------------------------------------

    def layout_files(self, names: Iterable[str]) -> list[tuple[str, bytes]]:
        """``(relative path, bytes)`` of each top-level file in ``names`` and of every file under
        each folder in ``names``; hidden files and symbolic links are left out. Sorted by path
        parts (``a/x`` before ``a-b/x``), as the data bundle lists them.
        """
        found: list[Path] = []
        for name in names:
            path = self._path / name
            if path.is_symlink():
                continue
            if path.is_file():
                found.append(path)
            elif path.is_dir():
                found.extend(
                    p
                    for p in path.rglob("*")
                    if p.is_file()
                    and not p.is_symlink()
                    and not any(part.startswith(".") for part in p.relative_to(self._path).parts)
                )
        rels = sorted(PurePosixPath(p.relative_to(self._path).as_posix()) for p in found)
        return [(rel.as_posix(), (self._path / rel).read_bytes()) for rel in rels]
