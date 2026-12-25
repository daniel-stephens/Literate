"""``python -m literate_server failqueuedjobs``: end every queued job without running it (#532).

For data copied from another stack (``scripts/restore.sh --fail-queued-jobs``, used by
``scripts/copy-prod-to-staging.sh``): a worker sends its queued jobs again when it starts, and
here they would be the other stack's jobs, run with this stack's API keys. Each job is ended the
way the server ends one that was cut off: a ``job.failed`` event, the checkpoint it left
``drafting`` failed with the reason, and its row ``failed``. Run it before the worker starts.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError

from literate_server.jobs import NOT_RUN, QUEUED, fail_queued
from literate_server.store.models import JobRow


class Command(BaseCommand):
    """End the queued jobs as failed, through the server's own code."""

    help = "End every queued job without running it, as a cut-off job is ended (#532)."

    def handle(self, *args: Any, **options: Any) -> None:
        """Fail the queued jobs and say which; exit non-zero when any is still queued, so the
        restore stops before the worker starts."""
        ended, unrecorded = fail_queued(NOT_RUN)
        for job in ended:
            self.stdout.write(f"not run: {job}")
        for job in unrecorded:
            self.stdout.write(f"row ended, its end not recorded (check this project): {job}")
        self.stdout.write(f"{len(ended) + len(unrecorded)} queued job(s) ended as failed.")
        left = JobRow.objects.filter(state=QUEUED).count()
        if left:
            raise CommandError(
                f"{left} job(s) are still queued and would run when the worker starts: "
                "see the log above, then run this command again before starting the worker"
            )
