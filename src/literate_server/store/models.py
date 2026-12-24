"""The store's tables (``docs/port/models.md``). Records are JSONB in the form the folder store
writes; the columns beside it copy the fields that reads filter on. Keys a list returns sorted use
``COLLATE "C"``, so the order is Python's ``sorted``. Every row belongs to a project, which is never
deleted with its records (``RESTRICT``)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from django.conf import settings
from django.db import models
from django.db.models.functions import Lower, Now

C = "C"
"""The collation of sorted text keys: code point order, as Python's ``sorted``."""


def _project() -> Any:
    return models.ForeignKey("store.Project", on_delete=models.RESTRICT)


class Project(models.Model):
    """One project: its slug, its whole ``ProjectMeta``, the review config's text and, for an
    attempt (H13-4), the project it branched from and where."""

    slug: models.TextField[str, str] = models.TextField(unique=True, db_collation=C)
    meta: models.JSONField[Any, Any] = models.JSONField()
    config_text: models.TextField[str | None, str | None] = models.TextField(null=True)
    created: models.DateTimeField[datetime, datetime] = models.DateTimeField()
    attempt_of: Any = models.ForeignKey(
        "self", null=True, on_delete=models.RESTRICT, related_name="attempts"
    )
    """The project this one is an attempt of (H13-4), ``None`` for a project made anew."""
    attempt_of_id: int | None
    branch_point: models.IntegerField[int | None, int | None] = models.IntegerField(null=True)
    """The last event number of ``attempt_of`` copied into this attempt (its branch point)."""

    class Meta:
        db_table = "projects"


class LogRow(models.Model):
    """The core of every append-only log table: ``seq`` counts 1, 2, 3 … per project."""

    project = _project()
    seq: models.IntegerField[int, int] = models.IntegerField()
    record: models.JSONField[Any, Any] = models.JSONField()
    recorded_at: models.DateTimeField[datetime, datetime] = models.DateTimeField(db_default=Now())

    class Meta:
        abstract = True


def _log_meta(table: str, *indexed: str) -> Any:
    """The ``Meta`` of one log table: its name, the unique sequence and the extra indexes."""
    attrs: dict[str, Any] = {
        "db_table": table,
        "constraints": [models.UniqueConstraint(fields=["project", "seq"], name=f"{table}_seq")],
        "indexes": [
            models.Index(fields=["project", column], name=f"{table}_{column}") for column in indexed
        ],
    }
    return type("Meta", (), attrs)


class DecisionLog(LogRow):
    """``decisions``: screening decisions."""

    paper_id: models.TextField[str, str] = models.TextField()
    stage: models.TextField[str, str] = models.TextField()
    by: models.TextField[str, str] = models.TextField()
    Meta = _log_meta("log_decisions", "paper_id")


class AnswerLog(LogRow):
    """``answers``: extraction answers."""

    paper_id: models.TextField[str, str] = models.TextField()
    question_id: models.TextField[str, str] = models.TextField()
    by: models.TextField[str, str] = models.TextField()
    Meta = _log_meta("log_answers", "paper_id")


class ChatLog(LogRow):
    """``chat``: the conversation."""

    Meta = _log_meta("log_chat")


class EventLog(LogRow):
    """``events``: ``seq`` is the event stream's cursor."""

    kind: models.TextField[str, str] = models.TextField()
    stage: models.TextField[str | None, str | None] = models.TextField(null=True)
    Meta = _log_meta("log_events", "kind")


class CostLog(LogRow):
    """``costs``: one row per model call."""

    stage: models.TextField[str | None, str | None] = models.TextField(null=True)
    usd: models.DecimalField[float | Decimal, Decimal] = models.DecimalField(
        max_digits=20, decimal_places=10
    )
    Meta = _log_meta("log_costs")


class RetrievalLog(LogRow):
    """``retrievals``: full-text retrieval outcomes."""

    paper_id: models.TextField[str, str] = models.TextField()
    Meta = _log_meta("log_retrievals", "paper_id")


class StudyLog(LogRow):
    """``studies``: reports grouped into studies."""

    study_id: models.TextField[str, str] = models.TextField()
    Meta = _log_meta("log_studies")


class AppraisalLog(LogRow):
    """``appraisals``: quality appraisal judgements."""

    study_id: models.TextField[str, str] = models.TextField()
    paper_id: models.TextField[str, str] = models.TextField()
    Meta = _log_meta("log_appraisals", "paper_id")


LOG_TABLES: dict[str, type[LogRow]] = {
    "decisions": DecisionLog,
    "answers": AnswerLog,
    "chat": ChatLog,
    "events": EventLog,
    "costs": CostLog,
    "retrievals": RetrievalLog,
    "studies": StudyLog,
    "appraisals": AppraisalLog,
}
"""The model of each ``LogName``."""


class DocumentVersion(models.Model):
    """One version of a versioned document; append-only like the logs."""

    project = _project()
    kind: models.TextField[str, str] = models.TextField()
    number: models.IntegerField[int, int] = models.IntegerField()
    text: models.TextField[str, str] = models.TextField()
    created: models.DateTimeField[datetime, datetime] = models.DateTimeField(db_default=Now())

    class Meta:
        db_table = "document_versions"
        constraints = [
            models.UniqueConstraint(
                fields=["project", "kind", "number"], name="document_versions_number"
            )
        ]


def _keyed(table: str, key: str) -> Any:
    """The ``Meta`` of a replaceable record table: its name and its unique key."""
    unique = models.UniqueConstraint(fields=["project", key], name=f"{table}_key")
    return type("Meta", (), {"db_table": table, "constraints": [unique]})


class PaperRow(models.Model):
    """A paper record."""

    project = _project()
    paper_id: models.TextField[str, str] = models.TextField(db_collation=C)
    record: models.JSONField[Any, Any] = models.JSONField()
    updated: models.DateTimeField[datetime, datetime] = models.DateTimeField(db_default=Now())
    Meta = _keyed("papers", "paper_id")


class SearchRunRow(models.Model):
    """A search run."""

    project = _project()
    run_id: models.TextField[str, str] = models.TextField(db_collation=C)
    record: models.JSONField[Any, Any] = models.JSONField()
    updated: models.DateTimeField[datetime, datetime] = models.DateTimeField(db_default=Now())
    Meta = _keyed("search_runs", "run_id")


class NoteRow(models.Model):
    """A person's note on a paper."""

    project = _project()
    paper_id: models.TextField[str, str] = models.TextField(db_collation=C)
    text: models.TextField[str, str] = models.TextField()
    updated: models.DateTimeField[datetime, datetime] = models.DateTimeField(db_default=Now())
    Meta = _keyed("notes", "paper_id")


class BlobRow(models.Model):
    """Bytes kept on the file volume: where (relative to the volume), how many and their hash."""

    project = _project()
    volume_path: models.TextField[str, str] = models.TextField()
    bytes: models.BigIntegerField[int, int] = models.BigIntegerField()
    sha256: models.CharField[str, str] = models.CharField(max_length=64)
    updated: models.DateTimeField[datetime, datetime] = models.DateTimeField(db_default=Now())

    class Meta:
        abstract = True


class PageTextRow(BlobRow):
    """A paper's page text (the pages JSON is on the volume)."""

    paper_id: models.TextField[str, str] = models.TextField(db_collation=C)
    Meta = _keyed("page_texts", "paper_id")


class ReportArtifactRow(BlobRow):
    """A report artefact (one of ``REPORT_ARTIFACTS``), regenerated rather than versioned."""

    name: models.TextField[str, str] = models.TextField(db_collation=C)
    Meta = _keyed("report_artifacts", "name")


class FileRow(BlobRow):
    """An upload. A name that differs from another only in case is refused."""

    name: models.TextField[str, str] = models.TextField(db_collation=C)

    class Meta:
        db_table = "files"
        constraints = [
            models.UniqueConstraint(fields=["project", "name"], name="files_key"),
            models.UniqueConstraint("project", Lower("name"), name="files_key_lower"),
        ]


class AttachmentRow(BlobRow):
    """An attachment and its text. Never deleted; withdrawing it is its one update."""

    name: models.TextField[str, str] = models.TextField(db_collation=C)
    text: models.TextField[str, str] = models.TextField()
    withdrawn_as: models.TextField[str | None, str | None] = models.TextField(
        null=True, db_collation=C
    )
    withdrawn: models.DateTimeField[datetime | None, datetime | None] = models.DateTimeField(
        null=True
    )

    class Meta:
        db_table = "attachments"
        constraints = [
            models.UniqueConstraint(
                fields=["project", "name"],
                condition=models.Q(withdrawn_as__isnull=True),
                name="attachments_listed",
            ),
            models.UniqueConstraint(fields=["project", "withdrawn_as"], name="attachments_kept"),
        ]


class JobRow(models.Model):
    """A job the server started (H10-5): what the worker runs and where it stands. Not a record
    of the review (the ``job.*`` events are); its state changes as the job runs: ``queued``,
    ``running``, then ``done`` or ``failed``. A project with a queued or running job refuses
    writes (409), in every web process."""

    project = _project()
    job_id: models.TextField[str, str] = models.TextField(db_collation=C)
    kind: models.TextField[str, str] = models.TextField()
    name: models.TextField[str, str] = models.TextField()
    stage: models.TextField[str | None, str | None] = models.TextField(null=True)
    args: models.JSONField[Any, Any] = models.JSONField()
    files_dir: models.TextField[str, str] = models.TextField()
    """The file volume the job's store opens (the web process's ``LITERATE_FILES_DIR``)."""
    state: models.TextField[str, str] = models.TextField()
    result: models.JSONField[Any, Any] = models.JSONField(null=True)
    error: models.TextField[str | None, str | None] = models.TextField(null=True)
    worker: models.TextField[str | None, str | None] = models.TextField(null=True)
    queued: models.DateTimeField[datetime, datetime] = models.DateTimeField(db_default=Now())
    started: models.DateTimeField[datetime | None, datetime | None] = models.DateTimeField(
        null=True
    )
    ended: models.DateTimeField[datetime | None, datetime | None] = models.DateTimeField(null=True)

    class Meta:
        db_table = "jobs"
        constraints = [
            models.UniqueConstraint(fields=["project", "job_id"], name="jobs_key"),
            models.CheckConstraint(
                condition=models.Q(state__in=["queued", "running", "done", "failed"]),
                name="jobs_state",
            ),
        ]
        indexes = [models.Index(fields=["project", "state"], name="jobs_project_state")]


ROLES = ("owner", "reviewer", "read-only")
"""A member's roles (SPEC §3.10, H12-2): ``read-only`` reads, ``reviewer`` also writes, ``owner``
also deletes the project and manages its members."""


class Membership(models.Model):
    """A person's role in a project (H12-2). Not a record of the review: it changes and is
    deleted with its user or project. A project with no members is seen only by superusers."""

    project: Any = models.ForeignKey("store.Project", on_delete=models.CASCADE)
    user: Any = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    role: models.TextField[str, str] = models.TextField()

    class Meta:
        db_table = "members"
        constraints = [
            models.UniqueConstraint(fields=["project", "user"], name="members_key"),
            models.CheckConstraint(condition=models.Q(role__in=ROLES), name="members_role"),
        ]
