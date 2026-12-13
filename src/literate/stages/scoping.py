"""The scoping agent: drafts the protocol for the person to approve (SPEC §3.8, scoping row).

One :func:`run_scoping` call is one agent run at the ``scoping`` checkpoint. The agent reads the
brief (in its system prompt), the user's text uploads and any question list, and submits a
protocol: the review question, the question set, inclusion and exclusion criteria and a review-type
recommendation (:data:`~literate.core.protocol.SCOPING_OUTPUT_SCHEMA`). The run writes it as the
next ``protocol/questions.vNNN.yaml``, posts the agent's clarifying questions to the project chat
and submits the checkpoint. Anything short of a valid protocol fails the checkpoint with the reason;
nothing is ever submitted in its place. Approval is the person's, through
:meth:`~literate.core.flow.ProjectFlow.approve`.
"""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict

from literate.core.attachments import attachments_text
from literate.core.flow import ProjectFlow
from literate.core.machine import TransitionError, require_human
from literate.core.models import ChatMessage
from literate.core.protocol import (
    SCOPING_OUTPUT_SCHEMA,
    Protocol,
    ProtocolError,
    Question,
    merge_questions,
    parse_question_list,
    protocol_changes,
    protocol_from_output,
    protocol_from_yaml,
    protocol_to_yaml,
    scoping_output_rules,
    without_repeated_suggestions,
)
from literate.core.protocol import (
    accept_suggestion as accept_one,
)
from literate.runtime.base import AgentResult, AgentRuntime, Message
from literate.runtime.cost import CostTracker
from literate.skills import method_for
from literate.stages.base import build_task, record_agent_run, run_agent
from literate.stages.interview import conversation_text

CHECKPOINT = "scoping"
AGENT_ID = "scoping-agent"
"""The ``by`` on the scoping agent's transitions, chat messages and tool calls."""
TEXT_UPLOADS = (".txt", ".md")
MAX_UPLOAD_CHARS = 20_000
"""Most characters of text uploads put into the agent's first message, in total."""

SYSTEM_PROMPT = """You are the scoping agent of LITERATE, a literature review assistant.

Your job is to draft the review protocol for the person running this review. You propose; the
person decides. You cannot approve anything.

Draft:
- review_question: one clear question the review answers.
- research_questions: the questions the review as a whole must answer (usually one to four),
  taken from the conversation; the first is RQ1, the next RQ2, and so on.
- questions: the protocol questions (usually 4 to 10). Each names the research questions it
  serves ("serves": ["RQ1"]) and its kind: "extract" for a fact answered from every included
  paper, or "gap" for something answered across the papers in synthesis (what is missing,
  understudied or contradictory). Each has an answer_type: "text", "yes_no", "number" or
  "category" (a category question lists at least two categories); a gap question is "text".
  Every research question needs at least one question serving it.
- inclusion and exclusion: short, checkable criteria a screener can apply to a title and abstract.
  Each must be usable as written: if one needs a value the person has not given (a year, a
  language), leave it out and ask for the value in clarifying_questions. An inclusion criterion
  describes papers to keep; an exclusion criterion describes papers to leave out, as a positive
  condition a paper can meet ("Studies of systems other than large language models", "Published
  before 2015"), never in the negative ("Studies not addressing large language models",
  "Non-empirical studies"): a screener marks an exclusion "met" to exclude a paper. Do not repeat
  an inclusion criterion as its negation under exclusion.
- recommendation: the review type that fits ("scoping", "systematic" or "rapid") and why.
- clarifying_questions: what you would ask the person before going further (at most a few).
- suggestions: 2 to 5 further questions or criteria the person might want but did not ask for,
  kept out of the draft so they can add each with one click. Write each exactly as it would
  appear in the protocol, not as advice: a question goes under "questions" with its
  answer_type ({"text": "Does the study compare the chatbot with a human tutor?",
  "answer_type": "yes_no"}); a criterion goes under "inclusion" or "exclusion" as the criterion
  itself ("Studies set outside education"). Offer ones that would change what the review finds;
  never repeat what is in the draft.

Ground everything in the project brief, the conversation with the person and the uploads
below, and follow "# Method" below. Draft what the person told you; do not ask again what they
already answered. If the person supplied questions, they are kept as they are: do not repeat
them; add only what is missing. If notes from the reviewer are present, the previous draft was
sent back: address every note. You may read the previous draft with read_protocol. Submit the
protocol with submit_output."""


OUTCOMES_PROMPT = """This review rates the certainty of evidence for each outcome, so also draft:
- outcomes: the outcomes or findings the review reports and rates (usually one to five), each with
  a short "name" ("Attack success rate") and a "description" saying what is measured and how. Name
  the primary outcome first. Never leave outcomes empty."""
"""Added to the system prompt in a review type with ``quality_scoring`` (systematic, H8-12)."""


class ScopingOutcome(BaseModel):
    """What one scoping run did."""

    model_config = ConfigDict(frozen=True)

    ok: bool
    """``True`` when a protocol was written and the checkpoint submitted for review."""
    stop_reason: str
    protocol_version: int | None = None
    reason: str | None = None
    """Why the checkpoint failed, when it did."""
    cost_usd: float = 0.0


def load_question_lists(flow: ProjectFlow, names: Sequence[str]) -> tuple[Question, ...]:
    """The user's questions from the named ``files/`` uploads, in order, numbered ``Q1…``.

    Raises:
        ProtocolError: a list cannot be read (see :func:`parse_question_list`).
        UnknownRecordError: no such upload.
    """
    questions: list[Question] = []
    for name in names:
        questions.extend(parse_question_list(flow.store.read_file(name), name))
    return merge_questions(questions, ())


def run_scoping(
    flow: ProjectFlow,
    runtime: AgentRuntime,
    tracker: CostTracker,
    *,
    question_files: Sequence[str] = (),
    request: str = "",
    model: str | None = None,
    max_turns: int = 10,
    seed: int | None = None,
) -> ScopingOutcome:
    """Run the scoping agent once and submit its protocol, or fail the checkpoint with the reason.

    Args:
        question_files: uploads in ``files/`` holding the user's own questions; merged into the
            draft, user questions first.
        request: extra instructions from the person, added to the first message and, when not
            blank, recorded in the chat log as the person's message that started the draft.

    Raises:
        TransitionError: the project is not at ``scoping`` or the checkpoint cannot be drafted
            (for example it is awaiting review). Nothing is written.
        ProtocolError: a question list cannot be read. Raised before any transition or model call.
    """
    machine = flow.machine
    if machine.current_checkpoint != CHECKPOINT:
        raise TransitionError(
            f"the project is at {machine.current_checkpoint!r}, not {CHECKPOINT!r}"
        )
    user_questions = load_question_lists(flow, question_files)
    if machine.status != "drafting":  # a crashed run left it drafting: resume as is
        flow.start_drafting(CHECKPOINT, by=AGENT_ID)
    # built before the request joins the chat, so the agent reads that message once
    first = _first_message(flow, user_questions, request, set(question_files))
    if request.strip():  # the chat message that started this draft, shown with the reply
        store = flow.store
        store.append("chat", ChatMessage(role="user", text=request.strip(), stage=CHECKPOINT))
    rated = flow.store.settings.quality_scoring
    system = SYSTEM_PROMPT + (f"\n\n{OUTCOMES_PROMPT}" if rated else "")
    task, tools = build_task(
        flow.store,
        CHECKPOINT,
        system + "\n\n# Method\n" + method_for(flow.store.meta.review_type, "drafting"),
        tracker,
        messages=[Message(role="user", content=first)],
        output_schema=SCOPING_OUTPUT_SCHEMA,
        output_rules=scoping_output_rules(quality_scoring=rated),
        model=model,
        max_turns=max_turns,
        seed=seed,
        by=AGENT_ID,
    )
    result, usage_known = run_agent(runtime, task, tools, tracker)
    record_agent_run(flow.store, CHECKPOINT, AGENT_ID, result, usage_known=usage_known)
    if not result.ok:
        return _fail(flow, result.stop_reason, f"{result.stop_reason}: {result.error}", result)
    try:
        protocol = protocol_from_output(result.output)
        if user_questions:
            merged = merge_questions(user_questions, protocol.questions)
            protocol = Protocol.model_validate({**protocol.model_dump(), "questions": merged})
            protocol = without_repeated_suggestions(protocol)  # the person's questions too
    except (ProtocolError, ValueError) as exc:
        return _fail(flow, "invalid_output", f"invalid_output: {exc}", result)
    store = flow.store
    previous = store.read_latest("protocol")
    version = store.write_version("protocol", protocol_to_yaml(protocol))
    if previous is not None:  # a later draft: say so and what changed, where it was revised
        store.append(
            "chat",
            ChatMessage(
                role="agent",
                text=_revised_text(version, previous, protocol),
                stage=CHECKPOINT,
            ),
        )
    for text in protocol.clarifying_questions:
        store.append("chat", ChatMessage(role="agent", text=text, stage=CHECKPOINT))
    flow.submit(CHECKPOINT, summary=_summary(protocol, version), by=AGENT_ID)
    return ScopingOutcome(
        ok=True, stop_reason=result.stop_reason, protocol_version=version, cost_usd=result.cost_usd
    )


def accept_suggestion(flow: ProjectFlow, suggestion_id: str, by: str) -> int:
    """Add suggestion ``suggestion_id`` of the draft awaiting review; returns the new version.

    The draft with the suggestion moved in is the person's edit (:meth:`ProjectFlow.edit_protocol`).

    Raises:
        TransitionError: ``scoping`` is not awaiting review, or has no draft.
        ApprovalError: ``by`` is not a person.
        ProtocolError: no such suggestion, it repeats a question already in the draft, or the
            draft cannot be read.
    """
    # the person and the stage first, as edit_protocol checks them: a refusal says why it is
    # refused, not that the suggestion is unknown
    require_human(by, "add a suggestion")
    machine = flow.machine
    if machine.current_checkpoint != CHECKPOINT or machine.status != "awaiting_review":
        raise TransitionError(
            f"suggestions are added while scoping awaits review; the project is at "
            f"{machine.current_checkpoint} ({machine.status})"
        )
    latest = flow.store.read_latest("protocol")
    if latest is None:
        raise TransitionError("scoping has no draft protocol")
    protocol = accept_one(protocol_from_yaml(latest[1]), suggestion_id)
    return flow.edit_protocol(protocol_to_yaml(protocol), by=by)


def _first_message(
    flow: ProjectFlow, user_questions: Sequence[Question], request: str, lists: set[str]
) -> str:
    store = flow.store
    parts = ["Draft the protocol for this review."]
    if request.strip():
        parts.append(f"The person asks:\n{request.strip()}")
    talked = conversation_text(store)
    if talked:
        parts.append(talked)
    if user_questions:
        listed = "\n".join(f"- {q.text}" for q in user_questions)
        parts.append(
            f"The person's own questions (kept as they are; do not repeat them):\n{listed}"
        )
    attached = attachments_text(store)
    if attached:
        parts.append(f"The person's own documents:\n\n{attached}")
    budget = MAX_UPLOAD_CHARS
    texts: list[str] = []
    others: list[str] = []
    for name in store.list_files():
        if name in lists:  # already shown above as the person's questions
            continue
        if not name.lower().endswith(TEXT_UPLOADS) or budget <= 0:
            others.append(name)
            continue
        text = store.read_file(name).decode("utf-8", errors="replace")
        shown = text[:budget]
        budget -= len(shown)
        cut = "\n[… cut: the uploads are longer than this message allows]" if shown != text else ""
        texts.append(f"## Upload: {name}\n{shown}{cut}")
    if texts:
        parts.append("Text uploads:\n\n" + "\n\n".join(texts))
    if others:
        parts.append("Other uploads (not shown): " + ", ".join(others))
    latest = store.list_versions("protocol")
    if latest:
        parts.append(f"A previous draft exists: protocol v{latest[-1]} (read_protocol).")
    return "\n\n".join(parts)


def _revised_text(version: int, previous: tuple[int, str], protocol: Protocol) -> str:
    """The chat line for a later draft: that it is ready, and what changed from the version
    before it, which is the one the person last saw, whether drafted or edited by them (#224)."""
    ready = f"Draft v{version} of the protocol is ready for you to read."
    before, text = previous
    try:
        changes = protocol_changes(protocol_from_yaml(text), protocol)
    except (ProtocolError, ValueError) as exc:  # said, not hidden: the draft itself is fine
        return f"{ready} It could not be compared with v{before}: {exc}"
    if not changes:
        return f"{ready} Its questions and criteria are the same as v{before}."
    return f"{ready} What changed from v{before}:\n" + "\n".join(f"- {c}" for c in changes)


def _summary(protocol: Protocol, version: int) -> str:
    recommended = (
        f"; recommends {protocol.recommendation.review_type}" if protocol.recommendation else ""
    )
    return (
        f"protocol v{version}: {len(protocol.questions)} questions, "
        f"{len(protocol.inclusion)} inclusion and {len(protocol.exclusion)} exclusion criteria"
        f"{recommended}"
    )


def _fail(flow: ProjectFlow, stop_reason: str, reason: str, result: AgentResult) -> ScopingOutcome:
    flow.fail(CHECKPOINT, reason, by=AGENT_ID)
    return ScopingOutcome(
        ok=False, stop_reason=stop_reason, reason=reason, cost_usd=result.cost_usd
    )


def revise_scoping(
    flow: ProjectFlow,
    runtime: AgentRuntime,
    tracker: CostTracker,
    text: str,
    by: str,
    *,
    model: str | None = None,
) -> ScopingOutcome:
    """Revise the draft awaiting review from the person's message: send it back with ``text`` as
    the note (by ``by``), then draft the next version with ``text`` as the request. The API runs
    the two halves apart (:func:`start_revision` under the lock, the draft as a job).

    Raises:
        ApprovalError: ``by`` is not a person's id. Nothing is written.
        TransitionError: scoping is not awaiting review. Nothing is written.
    """
    start_revision(flow, text, by)
    return run_scoping(flow, runtime, tracker, request=text, model=model)


def start_revision(flow: ProjectFlow, text: str, by: str) -> None:
    """The first, synchronous half of :func:`revise_scoping`: check and send the draft back.

    Raises:
        ApprovalError: ``by`` is not a person's id. Nothing is written.
        TransitionError: scoping is not awaiting review. Nothing is written.
    """
    require_human(by, "revise the draft")
    machine = flow.machine
    if machine.current_checkpoint != CHECKPOINT or machine.status != "awaiting_review":
        raise TransitionError(
            f"only a draft awaiting review can be revised; scoping is at "
            f"{machine.current_checkpoint} ({machine.status})"
        )
    flow.send_back(CHECKPOINT, note=text.strip(), by=by)
