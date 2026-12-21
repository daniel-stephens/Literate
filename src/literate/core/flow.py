"""The project flow: the stage machine plus everything an approval triggers (SPEC §3).

:class:`ProjectFlow` is the one object the CLI and the API drive. Transitions are still decided by
the :class:`~literate.core.machine.StageMachine` alone, so SPEC §2 rule 1 lives in one place; the
flow adds what else must happen around them: the brief gets a new version after every approval
(rule 6), with an ``events.jsonl`` record of success or failure. It never approves on its own.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence, Sized
from pathlib import Path

from literate.connectors.base import SEARCH_OFF, searching_enabled
from literate.core.answers import (
    REVIEW,
    AnswerError,
    answer_checks_due,
    current_answers,
    final_answers,
    human_answer,
    latest_human_answers,
    record_review_calibration,
    review_calibration_report,
    verification,
)
from literate.core.brief import (
    HEADINGS,
    BriefUpdate,
    append_stage_section,
    initial_brief,
    replace_section,
    review_question_body,
)
from literate.core.calibration import (
    CALIBRATION_SKIPPED,
    calibration_report,
    calibration_skipped,
    checks_due,
)
from literate.core.decisions import (
    FILTER,
    UNSCREENED,
    DecisionError,
    confirmation,
    human_decision,
    included_papers,
    is_person,
    latest_agent_decisions,
    latest_human_decisions,
    require_person,
)
from literate.core.dedupe import DedupeResult, dedupe, merge_records
from literate.core.machine import (
    AUTO_APPROVER,
    ApprovalError,
    StageMachine,
    TransitionError,
    require_human,
)
from literate.core.models import Answer, Decision, Event, PaperRecord, SearchRun
from literate.core.protocol import Protocol, ProtocolError, protocol_from_yaml, protocol_to_yaml
from literate.core.queryplan import QueryPlanError, plan_from_yaml
from literate.core.snowball import SnowballError, draft_from_yaml
from literate.core.stages import CHECKPOINTS
from literate.core.store import ProjectStore

_log = logging.getLogger(__name__)

FLOW_ACTOR = "literate-flow"
"""The ``by`` on the project-creation transitions the flow makes itself (never approvals)."""

BRIEF_UPDATED = "brief.updated"
BRIEF_FAILED = "brief.failed"
PROTOCOL_ADOPTED = "protocol.adopted"
PROTOCOL_AMENDED = "protocol.amended"
"""A person amended the adopted protocol after scoping (:mod:`literate.core.amend`)."""
PROTOCOL_FAILED = "protocol.failed"
PROTOCOL_EDITED = "protocol.edited"
PROTOCOL_CHECKPOINT = "scoping"
"""Approving this checkpoint adopts the latest protocol version for the project."""
WRITABLE_STATUSES = ("not_started", "sent_back", "failed")
"""Scoping statuses at which a person may write the protocol without the agent (H1-12a)."""
UPLOAD_CHECKPOINT = "gather.upload"
"""Approving it while searching is switched off also skips search and snowball (H2-16a)."""
GATHER_SKIPPED = "gather.skipped"
"""A gather step closed without running because searching is switched off (H2-16a)."""
GATHER_SKIP_FAILED = "gather.skip_failed"
"""Closing a gather step as skipped failed; the upload approval stands (H2-16a)."""
SEARCH_CHECKPOINT = "gather.search"
"""Reviewed in two parts: the query plan (:meth:`ProjectFlow.approve_queries`), then the results."""
NOTE_WRITTEN = "note.written"
ABSTRACT_SET = "paper.abstract_set"
"""A person typed or changed a paper's abstract (one the database or the PDF did not give)."""
SYNTHESIS = "synthesis"
"""Approving this checkpoint (the sign-off) writes every export (``literate.export.report``)."""
EXPORT_DONE = "export.done"
EXPORT_FAILED = "export.failed"
AnswerRow = tuple[str, str, bool, str, str | None, int | None]
"""A person's answer to record: paper, question, found, answer, quote, page."""
PAPERS_MERGED = "papers.merged"
PAPERS_FAILED = "papers.failed"
MAX_MERGES_LOGGED = 1000
"""Most ``[incoming, into]`` pairs a ``papers.merged`` event lists; its counts are always whole."""
SNOWBALL_CHECKPOINT = "gather.snowball"
"""Approving this checkpoint adds the latest snowball draft's selection to the library."""
QUERIES_APPROVED = "queries_approved"
"""Key of the approved plan version in the ``stage.reopen`` event that approves the queries."""


def require_searching(checkpoint: str) -> None:
    """Refuse running ``gather.search`` or ``gather.snowball`` while searching is switched off.

    Raises:
        TransitionError: ``checkpoint`` is a search step and ``LITERATE_SEARCH`` is not ``on``.
    """
    if checkpoint in (SEARCH_CHECKPOINT, SNOWBALL_CHECKPOINT) and not searching_enabled():
        raise TransitionError(f"cannot run {checkpoint}: {SEARCH_OFF}")


def queries_approval(store: ProjectStore) -> tuple[int, str] | None:
    """The approved query plan version and who approved it, while that approval is current.

    A send-back of ``gather.search`` after the approval voids it: the person rejected the results,
    so the next run drafts a new plan, even if the agent crashed before writing one. So does going
    back to ``gather.search`` or an earlier checkpoint: the queries are open to change again.
    """
    approval = None
    search = CHECKPOINTS.index(SEARCH_CHECKPOINT)
    for event in store.read("events"):
        if event.kind == "stage.send_back" and event.stage == SEARCH_CHECKPOINT:
            approval = None
            continue
        if (
            event.kind == "stage.go_back"
            and event.stage in CHECKPOINTS
            and CHECKPOINTS.index(event.stage) <= search
        ):
            approval = None
            continue
        version = event.data.get(QUERIES_APPROVED)
        if (
            event.kind == "stage.reopen"
            and event.stage == SEARCH_CHECKPOINT
            and isinstance(version, int)
            and not isinstance(version, bool)
            and event.by
        ):
            approval = (version, event.by)
    return approval


def full_runs(store: ProjectStore, plan_version: int) -> list[SearchRun]:
    """The ``full`` search runs of ``plan_version``, oldest id first."""
    runs = [store.read_search_run(run_id) for run_id in store.list_search_runs()]
    return [r for r in runs if r.kind == "full" and r.plan_version == plan_version]


def plan_runs(store: ProjectStore, plan_version: int) -> list[SearchRun]:
    """The newest full run of each query of ``plan_version``, in the plan's order.

    A query whose run failed and was retried counts once, by its last run. Keyed by database
    because a plan has one query per database (:class:`~literate.core.queryplan.QueryPlan`).
    """
    newest = {run.database: run for run in full_runs(store, plan_version)}  # later ids win
    plan = plan_from_yaml(store.read_version("query_plan", plan_version))
    return [newest[q.database] for q in plan.queries if q.database in newest]


def snowball_selection(store: ProjectStore, version: int) -> list[PaperRecord]:
    """The selected candidates of snowball draft ``version`` as records, ``found_via: snowball``.

    The records are read back from the draft's lookup runs and merged across their copies
    (:func:`~literate.core.dedupe.dedupe`, earlier lookups first), so a field only another source's
    copy had is kept. A selected id that this merge folds into another record stands for that
    record (the library merge then finds the duplicate). They come in selection order.

    Raises:
        SnowballError: the draft cannot be read, or a selected id is in none of its lookups.
    """
    draft = draft_from_yaml(store.read_version("snowball", version))
    records = [r for run_id in draft.lookups for r in store.read_search_run(run_id).records]
    result = dedupe([], records)
    merged = {r.id: r for r in result.added}
    kept_as = dict(result.merged)
    missing = [s.id for s in draft.selected if s.id not in merged and s.id not in kept_as]
    if missing:
        raise SnowballError(
            f"snowball v{version} selects ids found in none of its lookups: "
            f"{', '.join(missing[:5])}"
        )
    chosen = dict.fromkeys(
        merged[s.id if s.id in merged else kept_as[s.id]].id for s in draft.selected
    )
    return [merged[i].model_copy(update={"found_via": "snowball"}) for i in chosen]


def preview_merge(store: ProjectStore, plan_version: int) -> DedupeResult:
    """What merging ``plan_version``'s results (:func:`plan_runs`) would do; writes nothing."""
    library = [store.read_paper(paper_id) for paper_id in store.list_papers()]
    incoming = [record for run in plan_runs(store, plan_version) for record in run.records]
    return dedupe(library, incoming)


class ProjectFlow:
    """A project's store and stage machine, with the brief kept in step with approvals."""

    def __init__(self, store: ProjectStore) -> None:
        self._store = store
        self._machine = StageMachine(store)

    @classmethod
    def create(
        cls,
        root: Path,
        slug: str,
        name: str,
        review_type: str,
        settings_bundle: str | None = None,
        *,
        by: str = FLOW_ACTOR,
    ) -> ProjectFlow:
        """Create a project, write brief v1 and submit the ``project`` checkpoint for approval."""
        store = ProjectStore.create(root, slug, name, review_type, settings_bundle)
        store.write_version("brief", initial_brief(store.meta, store.settings))
        flow = cls(store)
        flow._machine.start_drafting("project", by=by)
        flow._machine.submit(
            "project",
            summary=f"{name}: {review_type} review with the {store.meta.settings_bundle} bundle",
            by=by,
        )
        return flow

    @classmethod
    def open(cls, root: Path, slug: str) -> ProjectFlow:
        """Open an existing project."""
        return cls(ProjectStore.open(root, slug))

    @property
    def store(self) -> ProjectStore:
        """The project's store."""
        return self._store

    @property
    def machine(self) -> StageMachine:
        """The stage machine (read its state here; drive it through the flow)."""
        return self._machine

    # ---- transitions ---------------------------------------------------------------------------

    def start_drafting(self, checkpoint: str, by: str = "agent") -> None:
        """See :meth:`StageMachine.start_drafting`."""
        self._machine.start_drafting(checkpoint, by=by)

    def submit(self, checkpoint: str, summary: str = "", by: str = "agent") -> None:
        """See :meth:`StageMachine.submit`."""
        self._machine.submit(checkpoint, summary=summary, by=by)

    def send_back(self, checkpoint: str, note: str, by: str) -> None:
        """See :meth:`StageMachine.send_back`."""
        self._machine.send_back(checkpoint, note, by=by)

    def go_back(self, to: str, note: str, by: str) -> None:
        """See :meth:`StageMachine.go_back`."""
        self._machine.go_back(to, note, by=by)

    def fail(self, checkpoint: str, reason: str, by: str = "agent") -> None:
        """See :meth:`StageMachine.fail`."""
        self._machine.fail(checkpoint, reason, by=by)

    def approve(self, checkpoint: str, by: str, summary: str | None = None) -> int | None:
        """Approve ``checkpoint`` (the machine decides), then record it in the brief.

        Returns:
            The new brief version, or ``None`` if the brief could not be written; that failure is
            recorded as a ``brief.failed`` event and never hides the approval, which stands.

        Approving ``gather.search`` also merges the approved results into the library
        (:meth:`_merge_results`), and approving ``gather.snowball`` adds the latest snowball
        draft's selection (:meth:`_merge_selection`): a ``papers.merged`` event, or
        ``papers.failed`` if the merge breaks; the approval stands either way, and
        :meth:`retry_merges` re-runs a failed merge.

        Approving ``filter`` is refused while a paper has no decision, while the agent screened
        and the calibration is incomplete, or while a decision the bundle says a person must check
        has not been checked (:func:`~literate.core.calibration.checks_due`).

        Approving ``review`` is refused while an included paper lacks a final answer to some
        question, while some final answer is the agent's and the review calibration is incomplete,
        or while :func:`~literate.core.answers.answer_checks_due` is not empty (failed quote checks,
        or every agent answer under ``human_checks: all``); ``auto`` is also refused while a final
        answer's quote is ``not_found``. A completed calibration is noted after the approval.

        Approving ``synthesis`` (the sign-off) also writes every export
        (:func:`~literate.export.report.export_all`): an ``export.done`` event with the files, or
        ``export.failed``; the approval stands either way.

        Approving ``scoping`` also adopts the latest protocol version: ``project.yaml`` gets its
        ``protocol_version``, a ``protocol.adopted`` event is recorded, and the brief's
        ``Review question`` section shows it.

        Approving ``gather.upload`` while searching is switched off (H2-16a) also closes
        ``gather.search`` and ``gather.snowball`` as skipped (:meth:`_skip_searching`), so the
        review goes on to ``filter`` with the uploaded library.

        Raises:
            TransitionError: the machine refused, or ``scoping`` has no readable protocol to adopt;
                nothing is written.
        """
        version = self._approve_checkpoint(checkpoint, by, summary)
        if checkpoint == UPLOAD_CHECKPOINT and not searching_enabled():
            self._skip_searching(by)
        return version

    def _skip_searching(self, by: str) -> None:
        """Close ``gather.search`` and ``gather.snowball`` as skipped while searching is off.

        The person's approval of the library is the decision that ends Gather, so the skips are
        made in their name through the stage machine (design rule 1 holds: nothing moves on
        without that approval), each with a ``gather.skipped`` event giving the reason.

        A failure part-way is recorded as a ``gather.skip_failed`` event, never raised: the
        upload approval already stands. Going back to ``gather.upload`` and approving it again
        skips once more.
        """
        for checkpoint in (SEARCH_CHECKPOINT, SNOWBALL_CHECKPOINT):
            try:
                self._machine.start_drafting(checkpoint, by=by)
                self._machine.submit(checkpoint, summary=SEARCH_OFF, by=by)
                self._machine.approve(checkpoint, by=by)
            except Exception as exc:  # recorded, never silent; the upload approval stands
                _log.exception("skipping %s failed", checkpoint)
                self._store.append(
                    "events",
                    Event(
                        kind=GATHER_SKIP_FAILED,
                        stage=checkpoint,
                        by=by,
                        data={
                            "error": f"{type(exc).__name__}: {exc}",
                            "recover": "go back to gather.upload and approve it again",
                        },
                    ),
                )
                return
            self._store.append(
                "events",
                Event(kind=GATHER_SKIPPED, stage=checkpoint, by=by, data={"reason": SEARCH_OFF}),
            )

    def _approve_checkpoint(self, checkpoint: str, by: str, summary: str | None) -> int | None:
        """:meth:`approve` for ``checkpoint`` alone: the checks, the approval, its records."""
        adopted = self._protocol_to_adopt(checkpoint)
        results = self._check_search_results(checkpoint)
        selection = self._snowball_to_merge(checkpoint)
        self._check_filter(checkpoint)
        self._check_review(checkpoint, by)
        self._check_review_answers(checkpoint)
        self._check_synthesis(checkpoint)
        self._machine.approve(checkpoint, by=by)
        if checkpoint == REVIEW:  # note a calibration completed since the last run, once
            protocol = protocol_from_yaml(
                self._store.read_version("protocol", self._store.meta.protocol_version)
            )
            record_review_calibration(self._store, protocol)
        if results is not None:
            self._merge_results(results, by)
        if selection is not None:
            self._merge_selection(selection, by)
        if checkpoint == SYNTHESIS:
            self._export(by)
        if adopted is not None:
            number, _ = adopted
            try:
                self._store.update_meta(protocol_version=number)
            except Exception as exc:  # recorded, never silent; the approval already stands
                self._store.append(
                    "events",
                    Event(
                        kind=PROTOCOL_FAILED,
                        stage=checkpoint,
                        by=by,
                        data={"version": number, "error": f"{type(exc).__name__}: {exc}"},
                    ),
                )
                adopted = None  # the brief must not show a protocol the project did not adopt
            else:
                try:
                    self._store.append(
                        "events",
                        Event(
                            kind=PROTOCOL_ADOPTED, stage=checkpoint, by=by, data={"version": number}
                        ),
                    )
                except Exception:  # project.yaml holds the adoption; only its event is missing
                    _log.exception("protocol v%s adopted but its event was not recorded", number)
        update = BriefUpdate(
            checkpoint=checkpoint,
            by=by,
            summary=summary if summary is not None else f"{checkpoint} approved",
            protocol_version=self._store.meta.protocol_version,
        )
        try:
            latest = self._store.read_latest("brief")
            recreated = latest is None  # recorded below; never a silent repair
            text = latest[1] if latest else initial_brief(self._store.meta, self._store.settings)
            if adopted is not None:
                text = replace_section(text, HEADINGS[1], review_question_body(*adopted))
            version = self._store.write_version("brief", append_stage_section(text, update))
        except Exception as exc:  # recorded, never silent; the approval already stands
            self._store.append(
                "events",
                Event(
                    kind=BRIEF_FAILED,
                    stage=checkpoint,
                    by=by,
                    data={"error": f"{type(exc).__name__}: {exc}"},
                ),
            )
            return None
        self._store.append(
            "events",
            Event(
                kind=BRIEF_UPDATED,
                stage=checkpoint,
                by=by,
                data={"version": version, "summary": update.summary, "recreated": recreated},
            ),
        )
        return version

    def edit_protocol(self, text: str, by: str) -> int:
        """Replace the scoping draft with a person's protocol; returns the new version.

        While ``scoping`` awaits review the person edits the draft, then approves or sends back.
        Before any draft (``not_started``), or after ``sent_back`` or ``failed``, the person writes
        the protocol themselves, without the agent (H1-12a): drafting starts and the version is
        submitted in their name, so scoping then awaits review as after an agent's draft. The
        text must parse as a :class:`Protocol`; it is stored in canonical form (YAML comments are
        not kept) and a ``protocol.edited`` event records who edited it (``written: true`` when
        the person wrote it rather than edited a draft).

        Raises:
            ApprovalError: ``by`` is not a human id.
            TransitionError: the project is not at ``scoping``, or the agent is drafting.
            ProtocolError: the text is not a valid protocol. Nothing is written in any case.
        """
        require_human(by, "edit")
        machine = self._machine
        if machine.current_checkpoint != PROTOCOL_CHECKPOINT:
            raise TransitionError(
                f"the protocol can be written or edited only at {PROTOCOL_CHECKPOINT}; "
                f"the project is at {machine.current_checkpoint} ({machine.status})"
            )
        written = machine.status in WRITABLE_STATUSES
        if not written and machine.status != "awaiting_review":
            raise TransitionError(
                f"the scoping agent is drafting the protocol ({machine.status}); "
                "wait for its draft, then edit it"
            )
        protocol = protocol_from_yaml(text)
        if written:
            machine.start_drafting(PROTOCOL_CHECKPOINT, by=by)
        try:
            version = self._store.write_version("protocol", protocol_to_yaml(protocol))
            self._store.append(
                "events",
                Event(
                    kind=PROTOCOL_EDITED,
                    stage=PROTOCOL_CHECKPOINT,
                    by=by,
                    data={"version": version, "written": written},
                ),
            )
        except Exception as exc:
            if written:  # not left drafting in the person's name, which only an agent run ends
                machine.fail(PROTOCOL_CHECKPOINT, f"writing the protocol failed: {exc}", by=by)
            raise
        if written:
            machine.submit(PROTOCOL_CHECKPOINT, summary=f"protocol written by {by}", by=by)
        return version

    def decide(
        self,
        rows: list[tuple[str, str, str, str]],
        by: str,
        notes: Sequence[str | None] | None = None,
    ) -> list[Decision]:
        """Record a person's screening decisions: ``(paper_id, decision, criterion, reason)`` rows.

        ``notes`` holds the person's note for each row, in row order (H3-4a); ``None`` for no notes.
        A list of another length is a ``ValueError``.

        Allowed while the project is at ``filter``, whatever its status, so a person can label
        papers before the agent runs (calibration) and check its decisions after. Every row is
        checked (:func:`~literate.core.decisions.human_decision`) before any is written.

        Raises:
            DecisionError: a row is invalid or ``by`` is not a person's id; the message names the
                row. Nothing is written.
            TransitionError: the project is not at ``filter`` or has no adopted protocol.
        """
        machine = self._machine
        if machine.current_checkpoint != FILTER:
            raise TransitionError(
                f"screening decisions are recorded at {FILTER}; the project is at "
                f"{machine.current_checkpoint} ({machine.status})"
            )
        version = self._store.meta.protocol_version
        if version < 1:
            raise TransitionError("the project has no adopted protocol; approve scoping first")
        if notes is not None and len(notes) != len(rows):
            raise ValueError(f"{len(notes)} notes for {len(rows)} rows")
        protocol = protocol_from_yaml(self._store.read_version("protocol", version))
        decisions = []
        for number, (paper_id, decision, criterion, reason) in enumerate(rows, start=1):
            try:
                decisions.append(
                    human_decision(
                        self._store,
                        protocol,
                        paper_id,
                        decision,
                        criterion,
                        reason,
                        by,
                        note=notes[number - 1] if notes else None,
                    )
                )
            except DecisionError as exc:
                where = f"row {number} ({paper_id})" if len(rows) > 1 else paper_id
                raise DecisionError(f"{where}: {exc}") from exc
        for record in decisions:
            self._store.append("decisions", record)
        return decisions

    def confirm(
        self, paper_ids: list[str] | None, by: str, only: str | None = None
    ) -> tuple[list[Decision], list[str]]:
        """A person confirms the agent's current decisions on ``paper_ids`` (``None``: every paper).

        ``only`` keeps the agent decisions with that value. Papers a person has already decided
        are skipped. A paper the agent could not screen (H7-1) has nothing to confirm: naming it
        is refused, and confirming every paper leaves it out. Every paper is checked before
        anything is written.

        Returns:
            The decisions recorded and the papers skipped.

        Raises:
            DecisionError: a named paper has no current agent decision or is an unlabelled blind
                check paper (H3-6), ``only`` is not a decision value, or ``by`` is not a person's
                id. Nothing is written.
            TransitionError: the project is not at ``filter``.
        """
        require_person(by)
        self._at_filter("confirmations")
        if only is not None and only not in ("include", "exclude", "unsure"):
            raise DecisionError(f"only must be include, exclude or unsure, not {only!r}")
        agent = latest_agent_decisions(self._store)
        human = latest_human_decisions(self._store)
        names = list(agent) if paper_ids is None else list(dict.fromkeys(paper_ids))
        missing = [p for p in names if p not in agent]
        if missing:
            raise DecisionError(
                f"no current agent decision to confirm for {_first(missing)}; run filter first"
            )
        from literate.core.holdout import pending_check  # avoids an import cycle

        blind = {p for p in pending_check(self._store) if p not in human}
        if paper_ids is None:  # "confirm all" never settles an unscreened or blind check paper
            names = [p for p in names if agent[p].criterion != UNSCREENED and p not in blind]
        elif any(p in blind for p in names):
            paper = next(p for p in names if p in blind)
            raise DecisionError(
                f"{paper} is a blind check paper: decide it yourself; agreeing with the agent "
                "would measure the agent against itself"
            )
        chosen = [p for p in names if only is None or agent[p].decision == only]
        skipped = [p for p in chosen if p in human]
        records = [confirmation(agent[p], by) for p in chosen if p not in human]
        for record in records:
            self._store.append("decisions", record)
        return records, skipped

    def submit_manual_filter(self, by: str) -> str:
        """Submit ``filter`` screened by people alone; returns the summary.

        Drafts the checkpoint as ``by`` if needed. Refused unless every library paper has a
        person's decision.

        Raises:
            DecisionError: ``by`` is not a person's id, or a paper has no person's decision.
            TransitionError: the project is not at ``filter``, or ``filter`` awaits review or is
                approved. Nothing is written in any case.
        """
        require_person(by)
        machine = self._at_filter("a manual screening")
        if machine.status in ("awaiting_review", "approved"):
            raise TransitionError(f"cannot submit filter: it is {machine.status}")
        papers = self._store.list_papers()
        human = latest_human_decisions(self._store)
        undecided = [p for p in papers if p not in human]
        if undecided:
            raise DecisionError(
                f"{len(undecided)} of {len(papers)} papers have no person's decision "
                f"({_first(undecided)}); record them with literate decide"
            )
        counts = {"include": 0, "exclude": 0, "unsure": 0}
        for paper in papers:
            counts[human[paper].decision] += 1
        summary = (
            f"filter (manual): {len(papers)} papers decided by people: {counts['include']} "
            f"include, {counts['exclude']} exclude, {counts['unsure']} unsure"
        )
        if machine.status != "drafting":
            self.start_drafting(FILTER, by=by)
        self.submit(FILTER, summary=summary, by=by)
        return summary

    def answer(self, rows: list[AnswerRow], by: str) -> list[Answer]:
        """Record a person's own answers: ``(paper, question, found, answer, quote, page)`` rows.

        Allowed while the project is at ``review``, whatever its status. Every row is checked and
        quote-checked (:func:`~literate.core.answers.human_answer`) before any is written.

        Raises:
            DecisionError: ``by`` is not a person's id.
            AnswerError: a row is invalid; the message names it. Nothing is written.
            TransitionError: the project is not at ``review`` or has no adopted protocol.
        """
        require_person(by)
        protocol = self._review_protocol("answers")
        answers = []
        for number, (paper, question, found, text, quote, page) in enumerate(rows, start=1):
            try:
                answers.append(
                    human_answer(
                        self._store,
                        protocol,
                        paper,
                        question,
                        found=found,
                        answer=text,
                        quote=quote,
                        page=page,
                        by=by,
                    )
                )
            except AnswerError as exc:
                where = f"row {number} ({paper} {question})" if len(rows) > 1 else ""
                raise AnswerError(f"{where}: {exc}" if where else str(exc)) from exc
        for answer in answers:
            self._store.append("answers", answer)
        return answers

    def verify(self, paper_id: str, question_id: str, by: str) -> Answer:
        """A person confirms the agent's current answer to ``question_id`` for ``paper_id``.

        Raises:
            DecisionError: ``by`` is not a person's id.
            AnswerError: there is no current agent answer to verify (or the paper is no longer
                included).
            TransitionError: the project is not at ``review`` or has no adopted protocol.
        """
        require_person(by)
        self._review_protocol("verifications")
        current = next(
            (
                a
                for a in current_answers(self._store)
                if a.paper_id == paper_id and a.question_id == question_id
            ),
            None,
        )
        if current is None:
            raise AnswerError(
                f"no current agent answer to verify for {paper_id} {question_id}; run review first"
            )
        record = verification(current, by, self._store.meta.protocol_version)
        self._store.append("answers", record)
        return record

    def skip_calibration(self, by: str, *, skip: bool = True) -> None:
        """Let the filter agent screen without a calibration (``skip``), or take that back.

        For a person who trusts the agent straight away (the owner's request of 2026-12-14):
        the calibration sample is empty while skipped, so the run screens every paper at once.
        The ``calibration.skipped`` event names the person and the protocol version, so the
        audit trail and the PRISMA checklist show the agent was not measured. The bundle's human
        checks after screening still apply.

        Raises:
            DecisionError: ``by`` is not a person's id.
            TransitionError: the project is not at ``filter``, ``filter`` awaits review or is
                approved, or (taking it back) the agent has already screened without one.
        """
        require_person(by)
        machine = self._machine
        if machine.current_checkpoint != FILTER:
            raise TransitionError(f"the project is at {machine.current_checkpoint!r}, not 'filter'")
        if machine.status in ("awaiting_review", "approved"):
            raise TransitionError(f"cannot change the calibration: filter is {machine.status}")
        skipped = calibration_skipped(self._store) is not None
        if skipped == skip:
            return  # already so: nothing to record
        if not skip and latest_agent_decisions(self._store):
            raise TransitionError(
                "the agent has already screened without a calibration; send filter back to "
                "calibrate after all"
            )
        self._store.append(
            "events",
            Event(
                kind=CALIBRATION_SKIPPED,
                stage=FILTER,
                by=by,
                data={"protocol_version": self._store.meta.protocol_version, "skipped": skip},
            ),
        )

    def set_abstract(self, paper_id: str, text: str, by: str) -> PaperRecord:
        """Put the person's ``text`` in as the abstract of ``paper_id``, replacing any there.

        For a paper whose record came without one: the filter agent screens on the title and the
        abstract. Allowed at any checkpoint, like a note; the ``paper.abstract_set`` event names the
        checkpoint, the person and whether an abstract was replaced, so the audit trail shows which
        abstracts a person typed. A paper already screened is not screened again by this.

        Raises:
            DecisionError: ``by`` is not a person's id.
            AnswerError: the paper is unknown or the text is blank.
        """
        require_person(by)
        if not self._store.has_paper(paper_id):
            raise AnswerError(f"no paper {paper_id!r} in the library")
        abstract = " ".join(text.split())
        if not abstract:
            raise AnswerError("the abstract must not be blank")
        record = self._store.read_paper(paper_id)
        replaced = bool(record.abstract and record.abstract.strip())
        updated = record.model_copy(update={"abstract": abstract})
        self._store.write_paper(updated)
        self._store.append(
            "events",
            Event(
                kind=ABSTRACT_SET,
                stage=self._machine.current_checkpoint,
                by=by,
                data={"paper_id": paper_id, "chars": len(abstract), "replaced": replaced},
            ),
        )
        return updated

    def write_note(self, paper_id: str, text: str, by: str) -> None:
        """Store a person's review note for ``paper_id`` (``notes/<paper>.md``, latest wins).

        Allowed at any checkpoint: a note can be taken while screening as well as while reviewing;
        the ``note.written`` event names the checkpoint it was written at.

        Raises:
            DecisionError: ``by`` is not a person's id.
            AnswerError: the paper is unknown or the text is blank.
        """
        require_person(by)
        if not self._store.has_paper(paper_id):
            raise AnswerError(f"no paper {paper_id!r} in the library")
        if not text.strip():
            raise AnswerError("the note must not be blank")
        self._store.write_note(paper_id, text if text.endswith("\n") else text + "\n")
        self._store.append(
            "events",
            Event(
                kind=NOTE_WRITTEN,
                stage=self._machine.current_checkpoint,
                by=by,
                data={"paper_id": paper_id, "chars": len(text)},
            ),
        )

    def _review_protocol(self, what: str) -> Protocol:
        machine = self._machine
        if machine.current_checkpoint != REVIEW:
            raise TransitionError(
                f"{what} are recorded at {REVIEW}; the project is at "
                f"{machine.current_checkpoint} ({machine.status})"
            )
        version = self._store.meta.protocol_version
        if version < 1:
            raise TransitionError("the project has no adopted protocol; approve scoping first")
        return protocol_from_yaml(self._store.read_version("protocol", version))

    def _at_filter(self, what: str) -> StageMachine:
        machine = self._machine
        if machine.current_checkpoint != FILTER:
            raise TransitionError(
                f"{what} are recorded at {FILTER}; the project is at "
                f"{machine.current_checkpoint} ({machine.status})"
            )
        return machine

    def approve_queries(self, by: str) -> int:
        """Approve the latest query plan and reopen ``gather.search`` so its queries can run.

        The first of the checkpoint's two reviews (SPEC §3.8): the person accepts the queries; the
        checkpoint goes back to drafting for the searches
        (:func:`literate.stages.search.run_searches`), and approving the checkpoint later approves
        their results. The approval is recorded in the
        one ``stage.reopen`` event (``queries_approved``: the plan version), so it cannot be split
        from the transition.

        Returns:
            The approved plan version.

        Raises:
            ApprovalError: ``by`` is not a human id.
            TransitionError: searching is switched off, ``gather.search`` is not awaiting review,
                it has no readable plan, or the latest plan is already approved (its results are
                what awaits review).
        """
        require_human(by, "approve queries", allow_auto=True)
        require_searching(SEARCH_CHECKPOINT)
        machine = self._machine
        if machine.current_checkpoint != SEARCH_CHECKPOINT or machine.status != "awaiting_review":
            raise TransitionError(
                f"queries can be approved only while {SEARCH_CHECKPOINT} awaits review; "
                f"the project is at {machine.current_checkpoint} ({machine.status})"
            )
        latest = self._store.read_latest("query_plan")
        if latest is None:
            raise TransitionError(f"{SEARCH_CHECKPOINT} has no query plan; run the query agent")
        version, text = latest
        approval = queries_approval(self._store)
        if approval is not None and approval[0] == version:
            raise TransitionError(
                f"the queries of plan v{version} are already approved; their results await review"
            )
        try:
            plan_from_yaml(text)
        except QueryPlanError as exc:
            raise TransitionError(f"plan v{version} cannot be approved: {exc}") from exc
        machine.reopen(
            SEARCH_CHECKPOINT,
            note=f"queries of plan v{version} approved; run them",
            by=by,
            data={QUERIES_APPROVED: version},
        )
        return version

    def _export(self, by: str) -> None:
        """Write every export after the sign-off; a failure is recorded, never undoes it."""
        # deferred: the exports read the PRISMA counts, whose module imports this one
        from literate.export.report import export_all

        try:
            files, _ = export_all(self._store)
        except Exception as exc:  # recorded, never silent; the approval already stands
            _log.exception("exporting the reports failed")
            self._store.append(
                "events",
                Event(
                    kind=EXPORT_FAILED,
                    stage=SYNTHESIS,
                    by=by,
                    data={"error": f"{type(exc).__name__}: {exc}"},
                ),
            )
            return
        self._store.append(
            "events", Event(kind=EXPORT_DONE, stage=SYNTHESIS, by=by, data={"files": files})
        )

    def pending_merges(self) -> list[tuple[str, int]]:
        """Merges that failed and have not succeeded since: ``(key, version)`` pairs, in order.

        ``key`` is ``plan_version`` (approved search results) or ``snowball_version`` (a snowball
        selection). Until one is retried, the library misses those papers.
        """
        failed: dict[tuple[str, int], None] = {}
        for event in self._store.read("events"):
            if event.kind not in (PAPERS_FAILED, PAPERS_MERGED):
                continue
            for key in ("plan_version", "snowball_version"):
                if key in event.data:
                    marker = (key, int(event.data[key]))
                    if event.kind == PAPERS_FAILED:
                        failed[marker] = None
                    else:
                        failed.pop(marker, None)
        return list(failed)

    def retry_merges(self, by: str) -> list[tuple[str, int, bool]]:
        """Re-run every :meth:`pending_merges` merge; ``(key, version, merged)`` for each.

        Each retry records ``papers.merged`` or another ``papers.failed``, as the first attempt
        did. New papers a failed attempt already wrote (its event's ``written``) are left out of
        the library the retry compares against, so they count as added, not as duplicates, and
        PRISMA's counts (the first ``papers.merged`` of each version) are those of a clean merge.

        Raises:
            ApprovalError: ``by`` is not a person's id (nothing is retried).
        """
        require_human(by, "a merge retry")
        if not is_person(by):
            raise ApprovalError(f"a merge retry needs a person's id, got {by!r}")
        outcomes = []
        for key, version in self.pending_merges():
            if key == "plan_version":
                self._merge_results(version, by)
            else:
                self._merge_selection(version, by)
            outcomes.append((key, version, (key, version) not in self.pending_merges()))
        return outcomes

    def _written_by_failed_attempts(self, key: str, version: int) -> set[str]:
        """Ids of new papers written by earlier failed attempts at this merge."""
        return {
            str(paper_id)
            for event in self._store.read("events")
            if event.kind == PAPERS_FAILED and event.data.get(key) == version
            for paper_id in event.data.get("written", [])
        }

    def _merge_results(self, plan_version: int, by: str) -> None:
        """Add the approved search results (:func:`plan_runs`) to the library."""
        self._merge(
            SEARCH_CHECKPOINT,
            "plan_version",
            plan_version,
            lambda: [r for run in plan_runs(self._store, plan_version) for r in run.records],
            by,
        )

    def _merge_selection(self, version: int, by: str) -> None:
        """Add snowball draft ``version``'s selection to the library, tagged ``snowball``."""
        self._merge(
            SNOWBALL_CHECKPOINT,
            "snowball_version",
            version,
            lambda: snowball_selection(self._store, version),
            by,
        )

    def _merge(
        self,
        stage: str,
        key: str,
        version: int,
        incoming: Callable[[], list[PaperRecord]],
        by: str,
    ) -> None:
        """Merge ``incoming()`` into the library: duplicates merged, one ``papers.merged`` event.

        Runs after the approval, which stands whatever happens here; a failure is recorded as
        ``papers.failed`` with the ids of the new papers already ``written``. A retry
        (:meth:`retry_merges`) leaves those out of the library it compares against, so they are
        added again (the same ids, rewritten) rather than counted as duplicates.
        """
        written: list[str] = []
        try:
            records = incoming()
            earlier = self._written_by_failed_attempts(key, version)
            library = [
                self._store.read_paper(i) for i in self._store.list_papers() if i not in earlier
            ]
            result = dedupe(library, records)
            for record in result.enriched:
                self._store.write_paper(record)
            stored = set(self._store.list_papers())
            for record in result.added:
                if record.id in earlier and record.id in stored:
                    # written by a failed attempt and perhaps enriched since: keep what it has
                    record = merge_records(self._store.read_paper(record.id), record)
                self._store.write_paper(record)
                written.append(record.id)
        except Exception as exc:  # recorded, never silent; the approval already stands
            _log.exception("merging %s v%s into the library failed", key, version)
            self._store.append(
                "events",
                Event(
                    kind=PAPERS_FAILED,
                    stage=stage,
                    by=by,
                    data={
                        key: version,
                        "error": f"{type(exc).__name__}: {exc}",
                        "written": written,
                    },
                ),
            )
            return
        self._store.append(
            "events",
            Event(
                kind=PAPERS_MERGED,
                stage=stage,
                by=by,
                data={
                    key: version,
                    "identified": len(records),
                    "duplicates": result.duplicates,
                    "added": len(result.added),
                    "enriched": len(result.enriched),
                    "merges": [list(pair) for pair in result.merged[:MAX_MERGES_LOGGED]],
                },
            ),
        )

    def _check_review(self, checkpoint: str, by: str) -> None:
        """Refuse an ``auto`` approval of ``review`` while a final answer's quote is ``not_found``.

        A person's own quote is held to the same rule; a person's correction with a quote that is
        found clears the agent's ``not_found``, because the final answer is then the person's.
        """
        if checkpoint != REVIEW or by != AUTO_APPROVER:
            return
        final = [
            item.answer
            for by_question in final_answers(self._store).values()
            for item in by_question.values()
        ]
        not_found = sorted({a.paper_id for a in final if a.quote_check == "not_found"})
        if not_found:
            papers = "1 paper" if len(not_found) == 1 else f"{len(not_found)} papers"
            raise TransitionError(
                f"review cannot be auto-approved: answers in {papers} cite quotes "
                f"that were not found ({_first(not_found)}); a person must check them"
            )

    def _check_synthesis(self, checkpoint: str) -> None:
        """Refuse approving ``synthesis`` when the protocol was amended after the report was
        submitted: the report would miss the changed questions or research questions (H1-9b2)."""
        machine = self._machine
        if (
            checkpoint != SYNTHESIS
            or machine.current_checkpoint != checkpoint
            or machine.status != "awaiting_review"
        ):
            return
        events = self._store.read("events")
        submitted = max(
            (n for n, e in enumerate(events) if e.kind == "stage.submit" and e.stage == SYNTHESIS),
            default=-1,
        )
        if any(e.kind == PROTOCOL_AMENDED for e in events[submitted + 1 :]):
            raise TransitionError(
                "synthesis cannot be approved: the protocol was amended after this report was "
                "written; send it back and run synthesis again"
            )

    def _check_review_answers(self, checkpoint: str) -> None:
        """Refuse approving ``review`` until all is answered, calibrated and the checks are done."""
        machine = self._machine
        if (
            checkpoint != REVIEW
            or machine.current_checkpoint != checkpoint
            or machine.status != "awaiting_review"
        ):
            return
        store = self._store
        protocol = protocol_from_yaml(store.read_version("protocol", store.meta.protocol_version))
        questions = {q.id for q in protocol.extract_questions}
        final = final_answers(store)
        open_ = [p for p in included_papers(store) if not questions <= final.get(p, {}).keys()]
        if open_:
            raise TransitionError(
                f"review cannot be approved: {_count(open_, 'paper')} without an answer to every "
                f"question ({_first(open_)}); run review again or answer them"
            )
        agent_final = any(item.source == "agent" for row in final.values() for item in row.values())
        if agent_final:  # every final answer a person's: there is nothing to calibrate
            report = review_calibration_report(store, protocol)
            if not report.complete:
                waiting = [*report.unanswered, *report.unchecked]
                raise TransitionError(
                    f"review cannot be approved: the calibration is incomplete "
                    f"({_first(waiting)} need every answer checked or given again by a person)"
                )
        due = answer_checks_due(store)
        if due:
            pairs = [f"{p} {q}" for p, q in due]
            raise TransitionError(
                f"review cannot be approved: {_count(due, 'answer')} need a person's check "
                f"({_first(pairs)}); verify or correct them with literate answer"
            )

    def submit_manual_review(self, by: str) -> str:
        """Submit ``review`` answered by people alone; returns the summary.

        Raises:
            DecisionError: ``by`` is not a person's id.
            AnswerError: an included paper has a question without a person's answer.
            TransitionError: the project is not at ``review``, or ``review`` awaits review or is
                approved. Nothing is written in any case.
        """
        require_person(by)
        self._review_protocol("a manual review")
        machine = self._machine
        if machine.status in ("awaiting_review", "approved"):
            raise TransitionError(f"cannot submit review: it is {machine.status}")
        store = self._store
        protocol = protocol_from_yaml(store.read_version("protocol", store.meta.protocol_version))
        questions = {q.id for q in protocol.extract_questions}
        human = latest_human_answers(store)
        papers = included_papers(store)
        open_ = [p for p in papers if not questions <= human.get(p, {}).keys()]
        if open_:
            raise AnswerError(
                f"{_count(open_, 'paper')} of {len(papers)} lack a person's answer to every "
                f"question ({_first(open_)}); answer them with literate answer"
            )
        summary = f"review (manual): {_count(papers, 'paper')} answered by people"
        if machine.status != "drafting":
            self.start_drafting(REVIEW, by=by)
        self.submit(REVIEW, summary=summary, by=by)
        return summary

    def _check_filter(self, checkpoint: str) -> None:
        """Refuse approving ``filter`` until every paper is decided, calibrated and checked."""
        machine = self._machine
        if (
            checkpoint != FILTER
            or machine.current_checkpoint != checkpoint
            or machine.status != "awaiting_review"
        ):
            return  # not this checkpoint, or the machine will refuse with its own reason
        store = self._store
        papers = store.list_papers()
        decided = latest_agent_decisions(store).keys() | latest_human_decisions(store).keys()
        undecided = [p for p in papers if p not in decided]
        if undecided:
            raise TransitionError(
                f"filter cannot be approved: {len(undecided)} papers have no decision "
                f"({_first(undecided)}); run filter again"
            )
        report = calibration_report(store)
        agent_screened = bool(latest_agent_decisions(store))  # a manual screening needs none
        skipped = calibration_skipped(store) is not None  # a person let the agent screen straight
        if papers and agent_screened and not report.complete and not skipped:
            both = set(report.labelled) & set(report.screened)
            open_ = [p for p in report.sample if p not in both]
            raise TransitionError(
                f"filter cannot be approved: the calibration is incomplete "
                f"({len(report.labelled)} of {len(report.sample)} labelled by a person, "
                f"{len(report.screened)} screened by the agent; still open: "
                f"{_first(open_)})"
            )
        due = checks_due(store)
        if due:
            raise TransitionError(
                f"filter cannot be approved: {len(due)} decisions need a person's check "
                f"({_first(due)}); record them with literate decide"
            )

    def _snowball_to_merge(self, checkpoint: str) -> int | None:
        """The snowball draft version whose selection approving ``checkpoint`` will add."""
        machine = self._machine
        if (
            checkpoint != SNOWBALL_CHECKPOINT
            or machine.current_checkpoint != checkpoint
            or machine.status != "awaiting_review"
        ):
            return None  # not this checkpoint, or the machine will refuse with its own reason
        latest = self._store.read_latest("snowball")
        if latest is None:
            raise TransitionError(f"{SNOWBALL_CHECKPOINT} has no snowball draft to approve")
        version, text = latest
        try:
            draft_from_yaml(text)
        except SnowballError as exc:
            raise TransitionError(f"snowball draft v{version} cannot be approved: {exc}") from exc
        return version

    def _check_search_results(self, checkpoint: str) -> int | None:
        """Refuse approving ``gather.search`` until the latest plan was approved and has run."""
        machine = self._machine
        if (
            checkpoint != SEARCH_CHECKPOINT
            or machine.current_checkpoint != checkpoint
            or machine.status != "awaiting_review"
        ):
            return None  # not this checkpoint, or the machine will refuse with its own reason
        versions = self._store.list_versions("query_plan")
        approval = queries_approval(self._store)
        if not versions or approval is None or approval[0] != versions[-1]:
            raise TransitionError(
                f"approve the queries first (literate approve-queries), then their results; "
                f"{SEARCH_CHECKPOINT} awaits review of a query plan"
            )
        if not full_runs(self._store, versions[-1]):
            raise TransitionError(
                f"the queries of plan v{versions[-1]} have not run yet; run {SEARCH_CHECKPOINT}"
            )
        return versions[-1]

    def _protocol_to_adopt(self, checkpoint: str) -> tuple[int, Protocol] | None:
        """The latest protocol when approving ``scoping`` is due; ``None`` for other approvals."""
        machine = self._machine
        if (
            checkpoint != PROTOCOL_CHECKPOINT
            or machine.current_checkpoint != checkpoint
            or machine.status != "awaiting_review"
        ):
            return None  # nothing to adopt, or the machine will refuse with its own reason
        latest = self._store.read_latest("protocol")
        if latest is None:
            raise TransitionError("scoping has no protocol to approve; run the scoping agent first")
        number, text = latest
        try:
            return number, protocol_from_yaml(text)
        except ProtocolError as exc:
            raise TransitionError(f"protocol v{number} cannot be approved: {exc}") from exc


def _first(ids: list[str], limit: int = 5) -> str:
    return ", ".join(ids[:limit]) + (", …" if len(ids) > limit else "")


def _count(items: Sized, noun: str) -> str:
    return f"1 {noun}" if len(items) == 1 else f"{len(items)} {noun}s"
