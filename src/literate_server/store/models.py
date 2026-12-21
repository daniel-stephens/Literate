"""The store's tables (``docs/port/models.md``). Records are JSONB in the form the folder store
writes; the columns beside it copy the fields that reads filter on. Keys a list returns sorted use
``COLLATE "C"``, so the order is Python's ``sorted``. Every row belongs to a project, which is never
deleted with its records (``RESTRICT``)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from django.db import models
from django.db.models.functions import Lower, Now

C = "C"
"""The collation of sorted text keys: code point order, as Python's ``sorted``."""


def _project() -> Any:
    return models.ForeignKey("store.Project", on_delete=models.RESTRICT)


class Project(models.Model):
    """One project: its slug, its whole ``ProjectMeta`` and the review config's text."""

    slug: models.TextField[str, str] = models.TextField(unique=True, db_collation=C)
    meta: models.JSONField[Any, Any] = models.JSONField()
    config_text: models.TextField[str | None, str | None] = models.TextField(null=True)
    created: models.DateTimeField[datetime, datetime] = models.DateTimeField()

    class Meta:
        db_table = "projects"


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
