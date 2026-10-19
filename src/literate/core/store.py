"""``ProjectStore``: the only class that writes to a project folder (SPEC §3.1).

Guarantees:

* every file write is atomic (temp file in the same directory, then ``os.replace``);
* versioned documents (brief, protocol, report) get a new ``vNNN`` file and are never overwritten;
* the ``.jsonl`` logs are append-only: there is no method that truncates or rewrites one;
* every name that becomes a path component is validated by :mod:`literate.core.paths`.

Nothing else in ``src/`` writes under a project folder; ``tests/core/test_store.py`` enforces that.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Literal, overload

import yaml

from literate.core.models import (
    Answer,
    ChatMessage,
    CostRecord,
    Decision,
    Event,
    PageText,
    PaperRecord,
    ProjectMeta,
    SearchRun,
    StoreModel,
)
from literate.core.paths import validate_filename, validate_id, validate_slug

META_FILE = "project.yaml"
SUBDIRS = ("brief", "protocol", "files", "papers", "text", "searches", "notes", "reports")

LogName = Literal["decisions", "answers", "chat", "events", "costs"]
LOGS: dict[str, type[StoreModel]] = {
    "decisions": Decision,
    "answers": Answer,
    "chat": ChatMessage,
    "events": Event,
    "costs": CostRecord,
}

DocumentKind = Literal["brief", "protocol", "report"]
# kind -> (folder, file name pattern with the version number)
VERSIONED: dict[str, tuple[str, str]] = {
    "brief": ("brief", "brief.v{n:03d}.md"),
    "protocol": ("protocol", "questions.v{n:03d}.yaml"),
    "report": ("reports", "report.v{n:03d}.md"),
}
_VERSION_RE = re.compile(r"\.v(\d{3,})\.")

REPORT_ARTIFACTS = frozenset({"prisma.json", "references.bib", "papers.csv"})


class StoreError(Exception):
    """Base class for project store errors."""


class ProjectNotFoundError(StoreError):
    """No project folder (or no ``project.yaml``) at the given root and slug."""


class ProjectExistsError(StoreError):
    """A project folder with this slug already exists."""


class UnknownRecordError(StoreError):
    """A paper, page text, search run, note, file or document version that does not exist."""


def _atomic_write(target: Path, data: bytes) -> None:
    """Write ``data`` to ``target`` so that readers see either the old file or the new one."""
    tmp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=target.parent, prefix=".tmp-", suffix="~", delete=False
        ) as handle:
            tmp_name = handle.name
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
    except BaseException:
        if tmp_name is not None:
            Path(tmp_name).unlink(missing_ok=True)
        raise


def _append_line(target: Path, line: str) -> None:
    """Append one line (no newline inside) to ``target`` and flush it to disk."""
    if "\n" in line:
        raise ValueError("a log record must serialise to a single line")
    with open(target, "a", encoding="utf-8") as handle:
        handle.write(line + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def _dump_json(model: StoreModel) -> bytes:
    return (json.dumps(model.model_dump(mode="json"), indent=2, sort_keys=True) + "\n").encode()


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
            review_type: ``scoping``, ``systematic`` or ``rapid`` (validated by H0-7's bundles).
            settings_bundle: Name of the settings bundle; defaults to ``review_type``.

        Raises:
            InvalidNameError: The slug is not allowed; nothing is created.
            ProjectExistsError: The folder already exists.
        """
        validate_slug(slug)
        path = Path(root) / slug
        if path.exists():
            raise ProjectExistsError(f"project {slug!r} already exists at {path}")
        meta = ProjectMeta(
            slug=slug,
            name=name,
            review_type=review_type,
            settings_bundle=settings_bundle or review_type,
        )
        path.mkdir(parents=True)
        for sub in SUBDIRS:
            (path / sub).mkdir()
        for log in LOGS:
            (path / f"{log}.jsonl").touch()
        store = cls(path, meta)
        store._write_meta(meta)
        return store

    @classmethod
    def open(cls, root: Path, slug: str) -> ProjectStore:
        """Open an existing project.

        Raises:
            InvalidNameError: The slug is not allowed.
            ProjectNotFoundError: There is no ``project.yaml`` for this slug under ``root``.
        """
        validate_slug(slug)
        path = Path(root) / slug
        meta_file = path / META_FILE
        if not meta_file.is_file():
            raise ProjectNotFoundError(f"no project {slug!r} under {root}")
        with open(meta_file, encoding="utf-8") as handle:
            raw = yaml.safe_load(handle)
        meta = ProjectMeta.model_validate(raw)
        return cls(path, meta)

    @staticmethod
    def list_projects(root: Path) -> list[str]:
        """Slugs of all projects under ``root`` (folders with a ``project.yaml``), sorted."""
        root = Path(root)
        if not root.is_dir():
            return []
        return sorted(p.name for p in root.iterdir() if (p / META_FILE).is_file())

    @property
    def path(self) -> Path:
        """The project folder."""
        return self._path

    @property
    def slug(self) -> str:
        """The project slug (folder name)."""
        return self._meta.slug

    # ---- project.yaml ----------------------------------------------------------------------------

    @property
    def meta(self) -> ProjectMeta:
        """A copy of the current ``project.yaml`` contents."""
        return self._meta.model_copy(deep=True)

    def update_meta(self, **changes: object) -> ProjectMeta:
        """Apply ``changes`` to ``project.yaml`` atomically and return the new metadata.

        Raises:
            pydantic.ValidationError: An unknown field or an invalid value; nothing is written.
        """
        meta = ProjectMeta.model_validate({**self._meta.model_dump(), **changes})
        self._write_meta(meta)
        return self.meta

    def _write_meta(self, meta: ProjectMeta) -> None:
        text = yaml.safe_dump(meta.model_dump(mode="json"), sort_keys=False)
        _atomic_write(self._path / META_FILE, text.encode("utf-8"))
        self._meta = meta

    # ---- versioned documents ---------------------------------------------------------------------

    def _version_dir(self, kind: str) -> tuple[Path, str]:
        if kind not in VERSIONED:
            raise ValueError(f"unknown document kind {kind!r}; expected one of {sorted(VERSIONED)}")
        folder, pattern = VERSIONED[kind]
        return self._path / folder, pattern

    def list_versions(self, kind: DocumentKind) -> list[int]:
        """Version numbers present for ``kind`` (``brief``, ``protocol``, ``report``), ascending."""
        folder, pattern = self._version_dir(kind)
        prefix = pattern.split(".v")[0]
        versions = []
        for file in folder.iterdir():
            match = _VERSION_RE.search(file.name)
            if match and file.name.startswith(prefix + ".v"):
                versions.append(int(match.group(1)))
        return sorted(versions)

    def write_version(self, kind: DocumentKind, text: str) -> int:
        """Write ``text`` as the next version of ``kind`` and return its number (starting at 1).

        A version file is never overwritten: the next number is one above the highest present.
        """
        folder, pattern = self._version_dir(kind)
        number = (self.list_versions(kind) or [0])[-1] + 1
        target = folder / pattern.format(n=number)
        if target.exists():  # pragma: no cover - defensive; list_versions makes this impossible
            raise StoreError(f"refusing to overwrite {target}")
        _atomic_write(target, text.encode("utf-8"))
        return number

    def read_version(self, kind: DocumentKind, number: int) -> str:
        """Text of one version of ``kind``.

        Raises:
            UnknownRecordError: That version does not exist.
        """
        folder, pattern = self._version_dir(kind)
        target = folder / pattern.format(n=number)
        if not target.is_file():
            raise UnknownRecordError(f"no {kind} version {number}")
        return target.read_text(encoding="utf-8")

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
        return self._path / f"{log}.jsonl", LOGS[log]

    def append(self, log: LogName, record: StoreModel) -> None:
        """Append one record to a log. The record must be an instance of the log's model.

        Raises:
            ValueError: Unknown log name.
            TypeError: The record is not the right model for this log.
        """
        target, model = self._log_file(log)
        if not isinstance(record, model):
            raise TypeError(f"log {log!r} takes {model.__name__}, not {type(record).__name__}")
        _append_line(target, json.dumps(record.model_dump(mode="json"), sort_keys=True))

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

    def read(self, log: LogName) -> list[Any]:
        """All records of a log, in the order they were appended."""
        target, model = self._log_file(log)
        records: list[StoreModel] = []
        with open(target, encoding="utf-8") as handle:
            for line in handle:
                if line.strip():
                    records.append(model.model_validate(json.loads(line)))
        return records

    # ---- papers and page text --------------------------------------------------------------------

    def _paper_file(self, paper_id: str) -> Path:
        return self._path / "papers" / f"{validate_id(paper_id, 'paper id')}.json"

    def write_paper(self, record: PaperRecord) -> None:
        """Create or replace ``papers/<id>.json``."""
        _atomic_write(self._paper_file(record.id), _dump_json(record))

    def read_paper(self, paper_id: str) -> PaperRecord:
        """Read one paper record.

        Raises:
            UnknownRecordError: No such paper.
        """
        target = self._paper_file(paper_id)
        if not target.is_file():
            raise UnknownRecordError(f"no paper {paper_id!r}")
        return PaperRecord.model_validate_json(target.read_bytes())

    def has_paper(self, paper_id: str) -> bool:
        """Whether ``papers/<id>.json`` exists."""
        return self._paper_file(paper_id).is_file()

    def list_papers(self) -> list[str]:
        """Ids of all papers in the library, sorted."""
        return sorted(p.stem for p in (self._path / "papers").glob("*.json"))

    def _pages_file(self, paper_id: str) -> Path:
        return self._path / "text" / f"{validate_id(paper_id, 'paper id')}.pages.json"

    def write_pages(self, paper_id: str, pages: list[PageText]) -> str:
        """Write ``text/<id>.pages.json`` and return its path relative to the project folder."""
        target = self._pages_file(paper_id)
        payload = json.dumps([p.model_dump(mode="json") for p in pages], indent=2) + "\n"
        _atomic_write(target, payload.encode("utf-8"))
        return str(target.relative_to(self._path))

    def read_pages(self, paper_id: str) -> list[PageText]:
        """Read the page map of a paper.

        Raises:
            UnknownRecordError: The paper has no extracted text.
        """
        target = self._pages_file(paper_id)
        if not target.is_file():
            raise UnknownRecordError(f"no page text for paper {paper_id!r}")
        raw = json.loads(target.read_text(encoding="utf-8"))
        return [PageText.model_validate(item) for item in raw]

    # ---- search runs -----------------------------------------------------------------------------

    def _search_file(self, run_id: str) -> Path:
        return self._path / "searches" / f"{validate_id(run_id, 'run id')}.json"

    def write_search_run(self, run: SearchRun) -> None:
        """Create or replace ``searches/<run_id>.json``."""
        _atomic_write(self._search_file(run.run_id), _dump_json(run))

    def read_search_run(self, run_id: str) -> SearchRun:
        """Read one search run.

        Raises:
            UnknownRecordError: No such run.
        """
        target = self._search_file(run_id)
        if not target.is_file():
            raise UnknownRecordError(f"no search run {run_id!r}")
        return SearchRun.model_validate_json(target.read_bytes())

    def list_search_runs(self) -> list[str]:
        """Ids of all search runs, sorted."""
        return sorted(p.stem for p in (self._path / "searches").glob("*.json"))

    # ---- notes -----------------------------------------------------------------------------------

    def _note_file(self, paper_id: str) -> Path:
        return self._path / "notes" / f"{validate_id(paper_id, 'paper id')}.md"

    def write_note(self, paper_id: str, text: str) -> None:
        """Create or replace the manual review note ``notes/<paper_id>.md``."""
        _atomic_write(self._note_file(paper_id), text.encode("utf-8"))

    def read_note(self, paper_id: str) -> str | None:
        """The manual note for a paper, or ``None`` if there is none."""
        target = self._note_file(paper_id)
        return target.read_text(encoding="utf-8") if target.is_file() else None

    # ---- uploads ---------------------------------------------------------------------------------

    def add_file(self, name: str, data: bytes) -> Path:
        """Store an upload as ``files/<name>`` (replacing any existing one) and return its path."""
        target = self._path / "files" / validate_filename(name)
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

    def list_files(self) -> list[str]:
        """Names of all uploads, sorted."""
        return sorted(p.name for p in (self._path / "files").iterdir() if p.is_file())

    # ---- report artefacts ------------------------------------------------------------------------

    def _artifact_file(self, name: str) -> Path:
        if name not in REPORT_ARTIFACTS:
            raise ValueError(
                f"unknown report artefact {name!r}; expected one of {sorted(REPORT_ARTIFACTS)}"
            )
        return self._path / "reports" / name

    def write_report_artifact(self, name: str, content: str | bytes) -> Path:
        """Atomically replace ``reports/<name>`` (one of ``prisma.json``, ``references.bib``,
        ``papers.csv``).

        These are regenerated outputs, so they are replaced rather than versioned; the report text
        itself is versioned through :meth:`write_version`.
        """
        target = self._artifact_file(name)
        data = content.encode("utf-8") if isinstance(content, str) else content
        _atomic_write(target, data)
        return target

    def read_report_artifact(self, name: str) -> str:
        """Text of a report artefact.

        Raises:
            UnknownRecordError: Not generated yet.
        """
        target = self._artifact_file(name)
        if not target.is_file():
            raise UnknownRecordError(f"report artefact {name!r} has not been generated")
        return target.read_text(encoding="utf-8")
