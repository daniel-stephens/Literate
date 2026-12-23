"""``python -m literate_server evalparity``: the port-parity eval (SPEC §6, H10-8).

Runs the benchmark eval (:func:`literate.evaluation.run_eval`) twice on the same papers, labels
and protocol, under the same project slug: once on the folder store and once on this server's
Postgres store. Then it compares the two results (:func:`literate.evaluation.parity_differences`):
the counts must be the same, and the rates within run-to-run noise. The report holds both results
and every difference; a difference ends the command with exit 1.

A live model sometimes fails scoping (its protocol draft does not pass validation), which says
nothing about the store. A run that stops at scoping is tried again, up to ``--scoping-attempts``
times in all, under the slug with ``-2``, ``-3`` added; the report lists each run given up on.

Both runs call the model, so a live run costs about twice one ``make eval``. Like the eval it
needs ``LITERATE_AUTO_APPROVE=1``. The Postgres run leaves its project in the server's database,
and the folder run in ``--projects``, for looking at afterwards.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import connections

from literate.core.paths import projects_root
from literate.core.store import ProjectStore
from literate.evaluation import (
    RATE_NOISE,
    EvalError,
    EvalResult,
    parity_differences,
    run_eval,
    write_report,
)
from literate.runtime.base import AgentRuntime, RuntimeConfigError
from literate.runtime.cost import CostTracker
from literate.runtime.select import make_runtime, runtime_name_from_env
from literate_server.store.models import Project
from literate_server.store.postgres import PostgresStore


class Command(BaseCommand):
    """Run the eval on the folder store and on Postgres, and compare."""

    help = "Run the benchmark eval on the folder store and on Postgres and compare (H10-8)."

    def add_arguments(self, parser: CommandParser) -> None:
        """The eval's own options, and where the folder run and the report go."""
        parser.add_argument("--papers", required=True, help="folder of benchmark PDFs")
        parser.add_argument("--labels", required=True, help="provisional filter labels (YAML)")
        parser.add_argument("--protocol", default=None, help="adopt this protocol file")
        parser.add_argument("--slug", default=None, help="project slug of both runs")
        parser.add_argument("--runtime", default=None, help="agent runtime (default: from env)")
        parser.add_argument("--model", default=None, help="model name")
        parser.add_argument("--projects", default=None, help="folder of the folder-store run")
        parser.add_argument("--out", default=None, help="report file (default eval/results/…)")
        parser.add_argument(
            "--scoping-attempts",
            type=int,
            default=3,
            help="runs to try on each store when one stops at scoping (default 3)",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        """Run both, write the report, and stop with exit 1 when they differ."""
        folder = Path(options["papers"])
        pdfs = sorted(folder.glob("*.pdf")) if folder.is_dir() else []
        if not pdfs:
            raise CommandError(f"no PDFs in {folder}")
        now = datetime.now(UTC)
        slug = options["slug"] or f"eval-parity-{now:%Y%m%d-%H%M}"
        name = options["runtime"] or runtime_name_from_env()

        def runtime_for(tracker: CostTracker) -> AgentRuntime:
            try:
                return make_runtime(name, tracker)
            except (ValueError, RuntimeConfigError) as exc:
                raise CommandError(f"cannot start the {name} runtime: {exc}") from exc

        common: dict[str, Any] = {
            "model": options["model"],
            "protocol": Path(options["protocol"]) if options["protocol"] else None,
        }
        root = Path(options["projects"]) if options["projects"] else projects_root()
        attempts = max(1, options["scoping_attempts"])
        given_up: dict[str, list[dict[str, Any]]] = {"folder": [], "postgres": []}

        slugs = [slug, *(f"{slug}-{attempt}" for attempt in range(2, attempts + 1))]
        # every slug a run may use must be free on both stores before either runs: a run costs
        # money and leaves a project, and a refusal halfway would leave one store's without a report
        taken = [f"{s!r} in {root}" for s in slugs if (root / s).exists()]
        in_database = Project.objects.filter(slug__in=slugs).values_list("slug", flat=True)
        taken += [f"{s!r} in the database" for s in sorted(in_database)]
        if taken:
            raise CommandError(
                f"project {', '.join(taken)} exists; the eval never overwrites, choose another "
                "--slug (with --scoping-attempts N, the slug with -2 to -N added must be free too)"
            )

        def run(store: str, where: Path, **how: Any) -> EvalResult:
            """The eval on one store; a run that stops at scoping is tried again."""
            for attempt_slug in slugs:
                result = run_eval(
                    where,
                    pdfs,
                    Path(options["labels"]),
                    runtime_for,
                    slug=attempt_slug,
                    **common,
                    **how,
                )
                if result.reached != "scoping" or attempt_slug == slugs[-1]:
                    break
                given_up[store].append(
                    {"slug": attempt_slug, "stopped": result.stopped, "usd": result.total_cost_usd}
                )
                self.stdout.write(f"{store}: {attempt_slug} stopped at scoping; trying again")
            return result

        try:
            on_folder = run("folder", root, store_type=ProjectStore)
            on_postgres = run(
                "postgres",
                Path(settings.LITERATE_FILES_DIR),
                store_type=PostgresStore,
                after_job=connections.close_all,  # each ingest thread's own connection
            )
        except EvalError as exc:
            raise CommandError(str(exc)) from exc
        differences = parity_differences(on_folder, on_postgres)
        report = {
            "slug": slug,
            "runtime": name,
            "noise": RATE_NOISE,
            "differences": differences,
            "given_up_at_scoping": given_up,
            "folder": on_folder.model_dump(mode="json"),
            "postgres": on_postgres.model_dump(mode="json"),
        }
        target = Path(options["out"] or f"eval/results/{now:%Y-%m-%d}-{slug}.json")
        try:
            write_report(report, target)
        except OSError as exc:
            raise CommandError(f"cannot write {target}: {exc.strerror or exc}") from exc
        self.stdout.write(f"report: {target}")
        for store, result in (("folder", on_folder), ("postgres", on_postgres)):
            self.stdout.write(
                f"{store}: reached {result.reached}, quote checks {result.quote_check_rate}, "
                f"filter agreement {result.filter_agreement}, answers filled "
                f"{result.answers_filled}, ${result.total_cost_usd}"
            )
        if differences:
            raise CommandError("the two stores differ: " + "; ".join(differences))
        self.stdout.write("parity: the counts are the same and the rates within noise")
