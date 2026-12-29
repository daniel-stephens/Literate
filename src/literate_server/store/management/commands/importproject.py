"""``python -m literate_server importproject <folder> [--slug S] [--owner USERNAME]``: copy a
review kept in a folder (``projects/<slug>/``, the folder store) into this server's Postgres store,
its files onto the file volume (#980).

Every record is read and written through the ``Store`` interface
(:func:`literate.core.store_copy.copy_project`). The records keep their own times and actors;
document versions keep the time the folder stored them, and the project its creation time. The
import is all or nothing: one database transaction, and the bytes it wrote to the volume are
taken away again if it fails (:meth:`PostgresStore.creating`), while the transaction still holds
the slug, so a refused or failed import never touches another project's bytes. (A failure of the
commit itself, such as a lost database connection, rolls the rows back after that and leaves the
copied bytes on the volume, under no project's rows.) An existing
slug is refused; ``--slug`` gives the project another. The calibration and spot-check samples
are drawn in an order seeded by the slug (:mod:`literate.core.calibration`), so under another
slug they can hold other papers: the command says so.
``--owner`` makes that user its owner; without it the project has no member and only superusers
see it until ``addmember`` gives it one.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import transaction

from literate.core.paths import validate_slug
from literate.core.store import (
    DocumentKind,
    ProjectNotFoundError,
    ProjectStore,
    StoreError,
)
from literate.core.store_copy import CopyCounts, copy_project
from literate_server.activity.record import record
from literate_server.members import OWNER, add_member
from literate_server.store import models as m
from literate_server.store.postgres import PostgresStore


def import_project(
    folder: Path, root: Path, slug: str | None = None, owner: Any | None = None
) -> tuple[PostgresStore, CopyCounts]:
    """Copy the folder project at ``folder`` into a new Postgres project (its bytes under
    ``root``), named ``slug`` (default: the folder's own), owned by ``owner`` if given.

    Raises:
        ProjectNotFoundError: ``folder`` is not a project folder.
        ProjectExistsError: the slug is taken.
        StoreError: a record could not be read or written (``CopyError`` included); nothing is
            kept.
    """
    source = ProjectStore.open(folder.parent, folder.name)
    slug = slug or source.slug
    validate_slug(slug)
    meta = source.meta
    with (
        transaction.atomic(),
        PostgresStore.creating(
            root, slug, meta.name, meta.review_type, meta.settings_bundle
        ) as target,
    ):
        project_id = m.Project.objects.get(slug=slug).pk

        def write_version(
            kind: DocumentKind, number: int, text: str, time: datetime | None
        ) -> None:
            # inserted with its time: the table is append-only, so it cannot be set later
            fields: dict[str, Any] = {"created": time} if time is not None else {}
            m.DocumentVersion.objects.create(
                project_id=project_id, kind=kind, number=number, text=text, **fields
            )

        counts = copy_project(source, target, write_version)
        row = m.Project.objects.get(pk=project_id)
        row.created = meta.created
        row.meta = {**row.meta, "created": meta.created.isoformat()}
        row.save(update_fields=["created", "meta"])
        if owner is not None:
            add_member(slug, owner, OWNER)
    return PostgresStore.open(root, slug), counts


class Command(BaseCommand):
    """Import a folder-store project into the Postgres store."""

    help = "Copy a review kept in a folder (projects/<slug>/) into this server's store (#980)."

    def add_arguments(self, parser: CommandParser) -> None:
        """``folder``, ``--slug``, ``--owner``."""
        parser.add_argument("folder", help="the project's folder, e.g. projects/my-review")
        parser.add_argument("--slug", help="the slug to give it here (default: the folder's)")
        parser.add_argument("--owner", help="the username to make its owner")

    def handle(self, *args: Any, **options: Any) -> None:
        """Import, then print what was copied; any refusal stops with a message and exit 1."""
        folder = Path(options["folder"]).resolve()
        owner = None
        if options["owner"]:
            try:
                owner = get_user_model().objects.get(username=options["owner"])
            except get_user_model().DoesNotExist:
                raise CommandError(
                    f"no user named {options['owner']!r} "
                    "(`python -m literate_server adduser` makes one)"
                ) from None
        try:
            store, counts = import_project(
                folder, Path(settings.LITERATE_FILES_DIR), options["slug"], owner
            )
        except ProjectNotFoundError as exc:
            raise CommandError(f"{folder} is not a project folder: {exc}") from None
        except (
            StoreError,
            ValueError,
            OSError,
        ) as exc:  # OSError: a full volume, an unreadable file
            raise CommandError(f"nothing imported: {exc}") from None
        record(
            "importproject",
            username=options["owner"] or "",
            project=store.slug,
            route=f"importproject {folder.name} --slug {store.slug}",
        )
        records = sum(counts.records.values())
        self.stdout.write(
            f"Imported {store.slug} at {store.meta.current_stage} ({store.meta.stage_status}): "
            f"{counts.papers} papers "
            f"({counts.pages} with text), {counts.files} files, {counts.versions} document "
            f"versions, {records} log records, {counts.search_runs} search runs, "
            f"{counts.notes} notes, {counts.attachments} attachments."
            + ("" if owner is None else f" {options['owner']} is its owner.")
        )
        if store.slug != folder.name:
            self.stdout.write(
                f"Note: renamed from {folder.name}. The calibration and spot-check samples are"
                " drawn by slug, so they can hold other papers than in the folder."
            )
