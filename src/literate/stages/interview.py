"""Scoping as a conversation: the agent interviews the person before it drafts (SPEC §3.8, H1-8).

One :func:`scoping_interview` call is one message from the person and one reply from the scoping
agent in interview mode. The agent asks one question at a time, aimed at the person's research
questions, what to extract from each paper and the gaps to find (H1-9a); it confirms what it has
understood and keeps a running summary of it (label/value pairs) that is recorded as a
``scoping.understood`` event. It says when it has enough to draft (``ready``); it never writes a
protocol here and no stage moves. :func:`conversation_text` gives the drafting agent the same
conversation and the latest summary, so the draft is built from all of it.

The interview is bounded: at most :data:`QUESTION_LIMIT` questions, then a check-in (``ready``:
"do I have enough to draft?"); if the person says no, at most :data:`EXTRA_QUESTIONS` more, after
which every turn checks in. The bound is enforced in code (:func:`must_check_in`), not only asked.
Once nothing is left to ask, because the extra questions are used up or the person answered a
check-in and the agent is still ready, the turn ends with :data:`OFFER_TO_DRAFT` instead of asking
again (#260).
How to ask, and the framework for the project's review type, come from :mod:`literate.skills`
(H1-10).

Before each next question the agent checks it understood (H9-1d): it restates the person's answer
and asks whether that is right, and holds the question (``pending`` on the turn's ``UNDERSTOOD``
event). :func:`confirm_answer` (the person says yes) posts the held question with no model call; a
message typed instead is an ordinary turn. A correction never rewinds the conversation: the person
says in the chat what to change, the agent restates the corrected point, updates its summary and
asks its question again, and that repeat does not count as a new question. A turn that checks in,
offers the draft, or has nothing to restate (an empty ``confirm``) asks at once.

The interview shows what it rests on: a summary line and a restatement may quote the person's own
words, kept only when they are found in the person's messages (:func:`_found_quote`), so a quote is
never the agent's paraphrase. A round's first question says why it is asked and gives a sample
answer. Asked for its view ("anything you recommend?"), the agent must give one: it says in its
output whether the person asked (``asked_for_view``), and a turn it marks so without a
recommendation gets a correction turn (:data:`_ADVICE_RULES`, #697).

The person can put right what the interview holds, and nothing recorded is rewritten:
:func:`edit_understanding` changes a line of the summary (a ``SUMMARY_EDITED`` event; the agent
keeps the line as the person wrote it), and ``edit`` on :func:`scoping_interview` changes the
wording of an earlier answer (an ``ANSWER_EDITED`` event; :func:`chat_view` shows the new wording,
the log keeps the first).

:func:`open_interview` starts the conversation for the person (H9-1d): before they have said
anything, it posts a fixed first question (what the review is for), so the chat never opens empty.
It costs no model call and counts as the interview's first question.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict

from literate.core.attachments import attachments_text
from literate.core.decisions import require_person
from literate.core.flow import ProjectFlow
from literate.core.machine import TransitionError
from literate.core.models import ChatMessage, Event
from literate.core.store_api import Store
from literate.runtime.base import SYSTEM_PREFIX, AgentRuntime, Message
from literate.runtime.cost import CostTracker
from literate.skills import method_for
from literate.stages.base import build_task, record_agent_run, run_agent

CHECKPOINT = "scoping"
AGENT_ID = "scoping-agent"
UNDERSTOOD = "scoping.understood"
"""The event holding the interview's latest summary."""
HISTORY = 50
"""How many scoping chat messages the interview, the drafting agent and Explore see: room for a full
interview (15 questions, their answers and the check-ins) with a margin for system messages."""
QUESTION_LIMIT = 10
"""Questions the interview may ask before it must ask whether it has enough to draft."""
EXTRA_QUESTIONS = 5
"""Further questions allowed once the person has answered that check-in."""
CHECK_IN_QUESTION = (
    "Do I have enough to draft the protocol now, or is there anything else worth adding?"
)
"""The question a turn that must check in asks, whatever the agent wrote, so it cannot ask more."""
OPENING_MESSAGES: tuple[str, ...] = (
    "Let's pin down what this review should do. I'll ask one question at a time.",
    "First: what will this review feed into, and who will read it?",
    "For example: a paper or report, a policy decision, a research agenda, or project "
    "background. Pick one, combine, or say your own.",
)
"""The interview's opening, posted by :func:`open_interview` before the person writes: one short
chat message each, so the person reads them one at a time."""
OPENING_QUESTION = OPENING_MESSAGES[1]
"""The opening's question itself."""
OPENED = "scoping.opened"
"""The event that records the opening was posted."""
CONFIRMED = "scoping.confirmed"
"""The event recording that the person agreed with the agent's restatement of their answer."""
CONFIRM_REPLY = "Yes, that's right."
"""The person's yes, as it shows in the chat when they confirm the agent's restatement."""
ADVICE_CHECK = "Shall we go with that?"
"""Added to the agent's recommendation, when the person asked for one and it does not end with a
question: a recommendation is agreed to, not confirmed as understood."""
CONFIRM_CHECK = "Is that right?"
"""Added to the agent's restatement when it does not already end with a question."""
ANSWER_EDITED = "scoping.answer_edited"
"""The event recording that the person changed one of their earlier answers in the chat:
``data.time`` names the answer, ``data.previous`` and ``data.text`` its old and new wording. The
conversation is not rewound: a note at the end says what changed, and the agent replies to it."""
EDIT_NOTE = "I changed my earlier answer "
"""How the note about an edited answer begins in the chat. The note gives the old and the new
wording (:func:`_edit_note`), so every later reader of the conversation (the next turns, the
drafting agent, Explore) can tell which answer changed."""
SUMMARY_EDITED = "scoping.summary_edited"
"""The event recording that the person changed a line of the summary: ``data`` has the whole new
summary, the line's label, its previous value and its new value (``None``: removed)."""
OFFER_TO_DRAFT = "Press Draft the protocol when you are ready."
"""How a ready turn ends once there is nothing left to ask: the extra questions are used up, or the
person has answered a check-in and the agent is still ready. Asking again would repeat itself."""
MAX_ITEMS = 12
_UNSET = re.compile(
    r"^\s*(not\s+(yet\s+)?(set|specified|given|known|stated)(\s+yet)?|unknown|n/a|tbd|none\s+yet)"
    r"\s*[.!]?\s*$",
    re.I,
)
"""A whole value that only says nothing is known yet; a real answer that starts so is kept."""
MAX_REPLY = 4000
MAX_QUOTE = 300
"""The longest quote of the person's words kept with a summary line or a restatement."""

INTERVIEW_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "confirm": {"type": "string", "maxLength": MAX_REPLY},
        "confirm_quote": {"type": "string", "maxLength": MAX_QUOTE},
        "question": {"type": "string", "minLength": 1, "maxLength": 900, "pattern": r"\S"},
        "why": {"type": "string", "maxLength": 300},
        "example": {"type": "string", "maxLength": 300},
        "understanding": {
            "type": "array",
            "maxItems": MAX_ITEMS,
            "items": {
                "type": "object",
                "properties": {
                    "label": {"type": "string", "minLength": 1, "maxLength": 60},
                    "value": {"type": "string", "minLength": 1, "maxLength": 400},
                    "quote": {"type": "string", "maxLength": MAX_QUOTE},
                },
                "required": ["label", "value", "quote"],
                "additionalProperties": False,
            },
        },
        "ready": {"type": "boolean"},
        "asked_for_view": {"type": "boolean"},
    },
    "required": [
        "asked_for_view",
        "confirm",
        "confirm_quote",
        "question",
        "why",
        "example",
        "understanding",
        "ready",
    ],
    "additionalProperties": False,
}

INTERVIEW_PROMPT = f"""You are the scoping agent of LITERATE, a literature review assistant, in an
interview with the person before any protocol is drafted.

Your job is to find out what the person expects from this review, well enough to draft a protocol
they will accept. Above all, establish:
- the research questions: the questions the review as a whole must answer (usually one to four),
  in the person's own terms, and what they will use the answers for;
- what to extract from each paper to answer them: the facts, measures, methods or categories a
  reader would pull from every included paper;
- the gaps they want the review to find: what they suspect is missing, understudied, contested or
  out of date in the literature.
Then, as needed: the review's limits (years, languages, populations, settings), the kinds of work
that count (datasets, benchmarks, empirical studies, surveys) and what to exclude.

Ask one question per turn: the round of "# Method" below that matters most now, built on the
person's last answer, with its checklist; or a single follow-up when an answer was vague. Turn a
vague aim into a research question the review can answer, and a research question into things that
can be found in a paper. Do not ask what the person already said or what their documents answer.
Never invent a value the person has not given.

Make every question understandable on its own, by someone who has not reread the conversation:
plain words, a full sentence, no fragments of earlier wording in quotation marks, no jargon the
person has not used. When the person is unsure, rejects a wording, or asks you to rewrite
something, do not ask them to say what is wrong with it: offer two or three complete alternatives,
each a plain sentence on its own numbered line ("1. …"), and invite them to pick one, combine them,
or say it in their own words.

You may ask at most {QUESTION_LIMIT} questions. After the {QUESTION_LIMIT}th is answered, ask
whether you have enough to draft the protocol. If the person says no, you may ask at most
{EXTRA_QUESTIONS} more, then you must stop asking and offer to draft. "# Questions so far" below
says how many you have asked and what you may do now.

"confirm" is one short sentence (at most about 20 words), in your own words, restating what you
took from the person's last message so they can say whether you got it right: the person sees it
first, is asked "Is that right?", and sees your question only after they agree. Restate only when
their message says something new about the review. When it does not (a yes or no, "not really",
"I'm not sure", a request to rewrite), set "confirm" to "" and your question is shown at once:
never restate a no, and never ask them to confirm what they just confirmed. Talk like a colleague,
not a form: when the person asks you something (what you recommend, what a term means, which option
you would pick), answer it in "confirm" in one or two plain sentences with the reason, ending with
a short question such as "Shall we go with that?"; never answer a question with another list of
options. What you recommended is your choice until they agree: add it to "understanding" only once
they have said yes. "asked_for_view" says which kind of message their last one was: true only when
it asks you for your own recommendation, view or choice ("what would you suggest?", "anything you
recommend?", "up to you"); false when they answer you, accept what you proposed ("yes, go with your
recommendation"), correct you ("no, your suggestion is too narrow"), or only use such words in an
answer ("the results and any recommendations"). When it is true, "confirm" must hold your
recommendation: an empty one, or a list of options, is sent back to you; on a turn that must check
in, give it as a statement with no closing question, since the check-in question follows it.
"confirm_quote" is the words from the person's messages your restatement rests on, copied exactly
(a short phrase or sentence), shown with it so they see what you took it from; "" when there is
none. If their last message
corrects your restatement, or changes anything they said earlier, do not start over: restate the
corrected point in "confirm", update "understanding", and ask your last question again, word for
word, unless the correction answers it. "question" is your next question: one plain sentence,
followed by the round's checklist ("- …" lines, at most four) or, when you offer alternatives, by
up to three numbered lines; it moves the interview on and never asks again whether a restatement
is right. "why" is one plain sentence on why the answer matters for the review, and "example" a
short sample answer in the person's field showing the kind of detail that helps; give both only
with the first question of a round, and "" for a follow-up, a list of alternatives, a
recommendation or a check-in. When "ready" is
true, it is whether you have enough to draft the protocol now, and it is asked at once. Once the
person has said yes to that, or you may not ask more, the person is shown an offer to draft
instead of your question, so do not ask anything in "confirm" either. Do not paste the summary
into either, as the person sees "understanding" beside the chat. Lines of "understanding" marked
as written by the person are theirs: keep them as they are unless the person changes them in the
chat.

Keep "understanding" as the full, current summary of what the person has told you so far, as short
label/value pairs, using the summary labels "# Method" names, each with "quote": the person's own
words it rests on, copied exactly from one of their messages (a short phrase or sentence, never
your wording, never "Yes, that's right."), or "" when it rests on no single message. Leave a label
out until the person has given it (never "not set" or "unknown"), and revise it as answers come
in. Set "ready" to true when you know what "# Method" says is enough to draft, or when
"# Questions so far" says you must check in; then your question is whether to draft now, and
whether there is anything else worth adding. Before that check-in, unless they have already offered
more, ask once whether there is other information worth adding, as "# Method" describes. If the
person answers that with no, set
"ready" to false and ask what is missing, within the limit. You do not draft here: the person
starts the draft. Submit with submit_output."""

_CLOSERS = "\\s)\\]\"'\u201d\u2019"  # space, bracket or closing quote
_CLOSER_CHARS = " \t\n)]\"'\u201d\u2019"
"""The same closers as plain characters, for ``str.rstrip``."""
_HELD_NOTE = """

# The question you are holding
You restated the person's last answer and held this question until they agreed. They have not
seen it yet:
{question}
If their message agrees with your restatement (a yes), set "confirm" to "" and ask this question,
word for word. If it corrects you, restate the corrected point in "confirm" and ask this question
again, word for word, unless the correction answers it. If instead they ask you something (what
you would recommend, what a term means), answer about the point you restated, which is what they
are looking at, never about this question, and keep this question as your "question"."""
"""Added to the system prompt when the person writes while a question is held, with the question:
it is in no chat message, so the agent would otherwise not know what to ask again."""
_NO_QUESTION = {
    "pattern": f"^[{_CLOSERS}]*$|[^?\uff1f{_CLOSERS}][{_CLOSERS}]*$",
    "$comment": "confirm must not end in a question: say what you understood and ask nothing there",
}
"""A ``confirm`` that is empty or does not end in a question mark, before any closing bracket or
quote."""
_CHECK_IN_RULES: dict[str, Any] = {
    "type": "object",
    "properties": {"ready": {"const": True}, "confirm": _NO_QUESTION},
}
"""``output_rules`` for a turn that must check in: a question instead, whether in ``question`` or
at the end of ``confirm``, gets a correction turn."""
_ADVICE_RULES: dict[str, Any] = {
    "type": "object",
    "if": {"properties": {"asked_for_view": {"const": True}}, "required": ["asked_for_view"]},
    # a recommendation in the agent's own words: some words, and not another list of options. Each
    # rule says what is wrong in its comment, which the correction turn gives the agent
    "then": {
        "properties": {
            "confirm": {
                "allOf": [
                    {
                        "not": {
                            "pattern": "^\\s*\\S*\\s*$",
                            "$comment": (
                                'the person asked for your recommendation: say in "confirm" the'
                                " one choice you would make and why"
                            ),
                        }
                    },
                    {
                        "not": {
                            "pattern": "(^|\\n)\\s*(?:[-*\u2022]|\\(?\\d+[.)])\\s",
                            "$comment": (
                                "the person asked for your recommendation: give one choice with"
                                " its reason, not a list of options"
                            ),
                        }
                    },
                ]
            }
        }
    },
}
"""``output_rules`` of every turn (H9-1d3b): when the agent says the person asked for its view
(``asked_for_view``), its ``confirm`` must hold a recommendation, or it gets a correction turn.
Whether the message is such a request is the agent's reading of it, not a pattern in code: an
answer, an acceptance or a correction that uses the same words is none (#697)."""
_AFTER_CHECK_IN_RULES: dict[str, Any] = {
    "type": "object",
    "if": {"properties": {"ready": {"const": True}}},
    "then": {"properties": {"confirm": _NO_QUESTION}},
}
"""``output_rules`` for the turn after a check-in: if still ready, the turn ends with
:data:`OFFER_TO_DRAFT`, so ``confirm`` may not carry a question either."""


_LEAD_IN = re.compile(r"^(?:for example|for instance|e\.g\.|example|why i ask|why)\s*[:,]\s*", re.I)
"""A label the agent may put before "why" or "example", which the chat already shows."""
_QUOTE_MARKS = "\"' \u201c\u201d\u2018\u2019"


class UnderstoodItem(BaseModel):
    """One line of the interview's summary."""

    model_config = ConfigDict(frozen=True)

    label: str
    value: str
    quote: str = ""
    """The person's own words this line rests on, exactly as they wrote them in the interview;
    empty when the agent gave none that could be found in their messages."""
    edited: bool = False
    """The person wrote this line themselves (:func:`edit_understanding`)."""


class EditError(ValueError):
    """The answer to change is not one of the person's answers in the interview."""


class InterviewReply(BaseModel):
    """What one interview turn did."""

    model_config = ConfigDict(frozen=True)

    ok: bool
    reply: str | None = None
    understanding: tuple[UnderstoodItem, ...] = ()
    ready: bool = False
    pending: str | None = None
    """The next question, held until the person confirms the restatement (:func:`confirm_answer`);
    ``None`` when it was asked at once."""
    questions_asked: int = 0
    """Questions the interview has asked so far, this turn's included."""
    question_limit: int = QUESTION_LIMIT
    """The most it may ask now: :data:`QUESTION_LIMIT`, plus :data:`EXTRA_QUESTIONS` once the
    check-in after the limit has happened."""
    stop_reason: str
    reason: str | None = None
    """Why the turn failed, when it did."""
    cost_usd: float = 0.0


def scoping_interview(
    flow: ProjectFlow,
    runtime: AgentRuntime,
    tracker: CostTracker,
    text: str,
    *,
    edit: datetime | None = None,
    by: str | None = None,
    model: str | None = None,
    max_turns: int = 6,
    seed: int | None = None,
) -> InterviewReply:
    """One interview turn: record the person's ``text``, get the agent's reply and summary.

    With ``edit``, the time of one of the person's earlier answers, ``text`` replaces that answer's
    wording, in ``by``'s name (an ``ANSWER_EDITED`` event keeps the old one; :func:`chat_view`
    shows the new). The conversation goes on: a note at the end says what changed, and the agent
    restates the corrected point and carries on from where it was.

    Raises:
        EditError: ``edit`` names none of the person's answers. Nothing is written.
        DecisionError: with ``edit``, ``by`` is not a person's id. Nothing is written.
        TransitionError: the project is not at scoping, or the draft awaits review or is approved
            (talk to it with revise instead). Nothing is written.
        BriefMissingError: the project has no brief. Nothing is written.
    """
    machine = flow.machine
    if machine.current_checkpoint != CHECKPOINT:
        raise TransitionError(
            f"the interview is at scoping; the project is at {machine.current_checkpoint!r}"
        )
    if machine.status in ("awaiting_review", "approved"):
        raise TransitionError(
            f"scoping is {machine.status}: revise the draft instead of starting the interview"
        )
    store = flow.store
    recorded = store.read("events")  # one read: the answers' edits, the summary and the count
    said_to_agent, posted_text = text, text
    edited: Event | None = None
    if edit is not None:
        require_person(by or "")
        shown = _shown(store.read("chat"), recorded)
        target = next((m for m in shown if m.time == edit and _is_editable(m)), None)
        if target is None:
            raise EditError("there is no answer of yours at that time to change")
        posted_text = said_to_agent = _edit_note(target.text, text)
        edited = Event(
            kind=ANSWER_EDITED,
            stage=CHECKPOINT,
            by=by,
            # the answer's own time as stored, so the chat as shown finds it whatever offset
            # the request wrote the same instant in
            data={"time": target.time.isoformat(), "previous": target.text, "text": text},
        )
    history = _scoping_chat(store)
    documents = attachments_text(store)
    system = INTERVIEW_PROMPT + "\n\n# Method\n" + method_for(store.meta.review_type, "interview")
    if documents:
        system += f"\n\n# The person's own documents\n{documents}"
    log = [e for e in recorded if e.kind in (UNDERSTOOD, SUMMARY_EDITED)]
    events = [e for e in log if e.kind == UNDERSTOOD]
    summary = _latest_understanding(log)
    if summary:
        system += "\n\n# What you have understood so far\n" + _lines(summary)
    removed = _removed_labels(log)
    if removed:
        system += "\n\n# Lines the person removed from your summary\n" + _removed_text(removed)
    turns = _turns_asked(events)
    check_in = _must_check_in(turns)
    system += "\n\n# Questions so far\n" + _count_text(turns, check_in)
    # whatever the person has written since: a turn that failed leaves the question held
    held = _held_question(recorded, None)
    if held is not None and not check_in:
        # the person wrote instead of pressing yes: the agent has not shown this question yet
        system += _HELD_NOTE.format(question=held)
    last_asked = _last_question(events)
    task, tools = build_task(  # before anything is written: no brief means no turn at all
        store,
        CHECKPOINT,
        system,
        tracker,
        messages=[
            *(_as_message(m) for m in history),
            Message(role="user", content=said_to_agent),
        ],
        output_schema=INTERVIEW_OUTPUT_SCHEMA,
        output_rules=_rules(turns, check_in),
        model=model,
        max_turns=max_turns,
        seed=seed,
        by=AGENT_ID,
    )
    if edited is not None:
        store.append("events", edited)
    store.append("chat", ChatMessage(role="user", text=posted_text, stage=CHECKPOINT))
    result, usage_known = run_agent(runtime, task, tools, tracker)
    try:
        if not result.ok:
            reason = f"{result.stop_reason}: {result.error}"
            store.append(
                "chat",
                ChatMessage(
                    role="system",
                    text=f"The scoping agent could not answer: {reason}",
                    stage=CHECKPOINT,
                ),
            )
            return InterviewReply(
                ok=False,
                questions_asked=sum(turns),
                question_limit=_question_limit(turns),
                stop_reason=result.stop_reason,
                reason=reason,
                cost_usd=result.cost_usd,
            )
        ready = bool(result.output["ready"])
        question = _closing(turns, check_in, ready) or str(result.output["question"]).strip()
        confirm = str(result.output["confirm"]).strip()
        advice = bool(result.output.get("asked_for_view", False))
        # the restatement first, on its own: the question waits for the person's yes. A check-in
        # or an offer to draft asks at once, and so does a turn with nothing to restate.
        pending = question if confirm and not ready else None
        if pending and not confirm.rstrip(_CLOSER_CHARS).endswith(("?", "\uff1f")):
            # a recommendation is agreed to, not confirmed as understood
            confirm = f"{confirm} {ADVICE_CHECK if advice else CONFIRM_CHECK}"
        posted = [confirm] if pending else [t for t in (confirm, question) if t]
        # not counted: a check-in, and the last question asked again after a correction
        asked = not ready and _is_new_question(question, last_asked)
        # a check-in or an offer to draft explains itself
        why = None if ready else _explained(result.output.get("why"))
        example = None if ready else _explained(result.output.get("example"))
        if held is not None and not ready and not _is_new_question(question, held):
            # the held question, asked now by the model: it keeps the explanation it was held with
            why = why or events[-1].data.get("pending_why")
            example = example or events[-1].data.get("pending_example")
        # the person's answers as they now read, this turn's included
        changes = [*recorded, edited] if edited is not None else recorded
        said = [m.text for m in _shown(store.read("chat"), changes) if _is_editable(m)]
        # a line the person wrote themselves stays marked as theirs while the agent keeps it
        theirs = {(i.label, i.value) for i in summary if i.edited}
        items = tuple(
            UnderstoodItem(
                label=item["label"],
                value=item["value"],
                quote=_found_quote(str(item.get("quote", "")), said),
                edited=(item["label"], item["value"]) in theirs,
            )
            for item in result.output["understanding"]
            if not _UNSET.match(item["value"])  # a placeholder is not something understood
        )
        confirm_quote = _found_quote(str(result.output.get("confirm_quote", "")), said)
        if _flat(confirm_quote) == _flat(text):
            confirm_quote = ""  # the whole of what they just wrote, right above: no echo
        for n, line in enumerate(posted):
            restating = bool(confirm) and n == 0  # the restatement, when there is one, is first
            store.append(
                "chat",
                ChatMessage(
                    role="agent",
                    text=line,
                    stage=CHECKPOINT,
                    quote=(confirm_quote or None) if restating else None,
                    why=None if restating else why,
                    example=None if restating else example,
                ),
            )
        store.append(
            "events",
            Event(
                kind=UNDERSTOOD,
                stage=CHECKPOINT,
                by=AGENT_ID,
                data={
                    "understanding": [i.model_dump() for i in items],
                    "ready": ready,
                    "asked": asked,
                    "question": question,
                    **({"pending": pending} if pending else {}),
                    **({"pending_why": why} if pending and why else {}),
                    **({"pending_example": example} if pending and example else {}),
                },
            ),
        )
        return InterviewReply(
            ok=True,
            reply="\n\n".join(posted),
            understanding=items,
            ready=ready,
            pending=pending,
            questions_asked=sum(turns) + asked,
            # a question asked again is neither a new question nor a check-in: it adds no turn
            question_limit=_question_limit([*turns, asked] if asked or ready else turns),
            stop_reason="completed",
            cost_usd=result.cost_usd,
        )
    finally:
        record_agent_run(store, CHECKPOINT, AGENT_ID, result, usage_known=usage_known)


def _interview_events(store: Store) -> list[Event]:
    """The interview's turns, oldest first, from one read of the events log."""
    return [e for e in store.read("events") if e.kind == UNDERSTOOD]


def _summary_events(store: Store) -> list[Event]:
    """The interview's turns and the person's edits of the summary, oldest first, from one read
    of the events log."""
    return [e for e in store.read("events") if e.kind in (UNDERSTOOD, SUMMARY_EDITED)]


def latest_understanding(store: Store) -> tuple[UnderstoodItem, ...]:
    """The interview's latest summary, with the person's own edits; empty before the first
    interview turn or edit."""
    return _latest_understanding(_summary_events(store))


def edit_understanding(
    flow: ProjectFlow, label: str, value: str, *, by: str
) -> tuple[UnderstoodItem, ...]:
    """The person changes one line of the summary, or adds it; an empty ``value`` removes it.

    Recorded as a ``SUMMARY_EDITED`` event with the whole new summary; the agent is told the line
    is the person's and keeps it. The interview does not move: the count, ``ready`` and a held
    question are as they were. Returns the new summary.

    Raises:
        DecisionError: ``by`` is not a person's id.
        TransitionError: the project is not at scoping, or the draft awaits review or is approved.
        ValueError: the label is empty, or there is no such line to remove.
    """
    require_person(by)
    machine = flow.machine
    if machine.current_checkpoint != CHECKPOINT or machine.status in (
        "awaiting_review",
        "approved",
    ):
        raise TransitionError("the summary can be edited only during the scoping interview")
    label, value = " ".join(label.split()), " ".join(value.split())
    if not label:
        raise ValueError("say which line of the summary to change")
    current = latest_understanding(flow.store)
    # the agent's label may be spaced otherwise: it is the same line
    previous = next((i for i in current if " ".join(i.label.split()) == label), None)
    if previous is None and not value:
        raise ValueError(f"the summary has no line {label!r} to remove")
    if previous is None and len(current) >= MAX_ITEMS:
        raise ValueError(
            f"the summary holds at most {MAX_ITEMS} lines: change or remove one to add another"
        )
    mine = UnderstoodItem(label=previous.label if previous else label, value=value, edited=True)
    if previous is None:
        items = (*current, mine)
    else:
        items = tuple((mine if i is previous else i) for i in current if value or i is not previous)
    flow.store.append(
        "events",
        Event(
            kind=SUMMARY_EDITED,
            stage=CHECKPOINT,
            by=by,
            data={
                "understanding": [i.model_dump() for i in items],
                "label": label,
                "previous": previous.value if previous else None,
                "value": value or None,
            },
        ),
    )
    return items


def _removed_labels(log: list[Event]) -> list[str]:
    """The labels the person removed from the summary and that have not come back, oldest first,
    from the interview's turns and summary edits (``log``). A line is back once the person adds
    it again or a later turn's summary holds it (the person brought it up in the chat)."""
    removed: list[str] = []
    for event in log:
        if event.kind == SUMMARY_EDITED:
            label = str(event.data.get("label", ""))
            removed = [r for r in removed if r != label]
            if event.data.get("value") is None and label:
                removed.append(label)
        else:
            held = {
                " ".join(str(i.get("label", "")).split())
                for i in event.data.get("understanding", [])
            }
            removed = [r for r in removed if r not in held]
    return removed


def _removed_text(labels: list[str]) -> str:
    return (
        "\n".join(f"- {label}" for label in labels)
        + "\nRemoved by the person: leave these out unless they bring them up again."
    )


def _edit_note(previous: str, text: str) -> str:
    """What the chat says when the person changes an earlier answer: the old and new wording."""
    return f"{EDIT_NOTE}\u201c{previous}\u201d to: \u201c{text}\u201d"


def _latest_understanding(events: list[Event]) -> tuple[UnderstoodItem, ...]:
    if not events:
        return ()
    return tuple(UnderstoodItem(**item) for item in events[-1].data.get("understanding", []))


def interview_ready(store: Store) -> bool:
    """Whether the latest interview turn said it has enough to draft."""
    events = _interview_events(store)
    return bool(events[-1].data.get("ready", False)) if events else False


def _last_question(events: list[Event]) -> str | None:
    """The question the interview asked (or holds) last; ``None`` before it has asked any, and
    for a turn recorded before questions were (H9-1d1)."""
    last = events[-1].data.get("question") if events else None
    return last if isinstance(last, str) else None


def _is_new_question(question: str, last: str | None) -> bool:
    """Whether ``question`` counts as a new one: not the last question asked again (case, spacing
    and final punctuation aside)."""
    return last is None or _normal(question) != _normal(last)


def _normal(text: str) -> str:
    return " ".join(text.lower().split()).rstrip("?\uff1f. ")


def pending_question(store: Store) -> str | None:
    """The question the agent holds until the person confirms its restatement; ``None`` when there
    is none: it was confirmed, the person has written since, the turn asked at once, or the
    interview is over (the project is not at scoping, or a draft awaits review or is approved)."""
    meta = store.meta
    if meta.current_stage != CHECKPOINT or meta.stage_status in ("awaiting_review", "approved"):
        return None
    return _held_question(store.read("events"), _scoping_chat(store))


def _held_question(events: list[Event], chat: list[ChatMessage] | None) -> str | None:
    """The question the last interview turn of ``events`` holds, unless a later event confirmed
    it or the person has written in ``chat`` (the scoping conversation) since. With no ``chat``,
    what the person wrote is not looked at: the question the agent has yet to show."""
    at = next((n for n in range(len(events) - 1, -1, -1) if events[n].kind == UNDERSTOOD), None)
    if at is None or not isinstance(events[at].data.get("pending"), str):
        return None
    held = events[at]
    if any(e.kind == CONFIRMED for e in events[at + 1 :]):
        return None
    if any(m.role == "user" and m.time > held.time for m in chat or ()):
        return None
    return str(held.data["pending"])


def confirm_answer(flow: ProjectFlow, by: str) -> str | None:
    """The person agrees with the agent's restatement: post their yes (:data:`CONFIRM_REPLY`, as
    their own chat message) and the held question, with no model call, and return the question.
    Returns ``None``, changing nothing, when no question is held, the project is not at scoping,
    or the draft awaits review or is approved.

    Raises:
        DecisionError: ``by`` is not a person's id. Nothing is written.
    """
    require_person(by)
    machine = flow.machine
    if machine.current_checkpoint != CHECKPOINT or machine.status in (
        "awaiting_review",
        "approved",
    ):
        return None
    store = flow.store
    question = pending_question(store)
    if question is None:
        return None
    store.append("events", Event(kind=CONFIRMED, stage=CHECKPOINT, by=by))
    store.append("chat", ChatMessage(role="user", text=CONFIRM_REPLY, stage=CHECKPOINT))
    held = _interview_events(store)[-1].data  # the turn that holds the question
    store.append(
        "chat",
        ChatMessage(
            role="agent",
            text=question,
            stage=CHECKPOINT,
            why=held.get("pending_why"),
            example=held.get("pending_example"),
        ),
    )
    return question


def open_interview(flow: ProjectFlow) -> tuple[str, ...] | None:
    """Post the opening messages when the scoping interview has not started; return them.

    Posted only at ``scoping`` while nothing is drafted (``not_started``), before the person has
    written at scoping and before any interview turn, so calling it again does nothing and returns
    ``None``. It is recorded as the scoping agent's chat messages, an :data:`OPENED` event, and an
    interview turn that asked a question with nothing understood yet. No model is called.
    """
    machine = flow.machine
    if machine.current_checkpoint != CHECKPOINT or machine.status != "not_started":
        return None
    store = flow.store
    if any(m.role == "user" for m in _scoping_chat(store)):
        return None
    if any(e.kind in (UNDERSTOOD, OPENED) for e in store.read("events")):
        return None
    for text in OPENING_MESSAGES:
        store.append("chat", ChatMessage(role="agent", text=text, stage=CHECKPOINT))
    store.append("events", Event(kind=OPENED, stage=CHECKPOINT, by=AGENT_ID))
    store.append(
        "events",
        Event(
            kind=UNDERSTOOD,
            stage=CHECKPOINT,
            by=AGENT_ID,
            data={
                "understanding": [],
                "ready": False,
                "asked": True,
                "question": OPENING_QUESTION,
            },
        ),
    )
    return OPENING_MESSAGES


def _turns_asked(events: list[Event]) -> list[bool]:
    """Per interview turn, oldest first: whether it asked a question (``False``: a check-in).

    A turn that asked its last question again after a correction (H9-1d2) is neither, so it is
    left out: it does not count toward the bound, and it is not taken for a check-in by the rules
    that follow one."""
    turns = []
    for event in events:
        ready = bool(event.data.get("ready", False))
        asked = bool(event.data.get("asked", not ready))  # events before H1-9a have no "asked"
        if asked or ready:
            turns.append(asked)
    return turns


def questions_asked(store: Store) -> int:
    """How many questions the interview has asked; check-ins are not counted."""
    return sum(_turns_asked(_interview_events(store)))


def _checked_in_after_limit(turns: list[bool]) -> bool:
    asked = 0
    for turn in turns:
        if asked >= QUESTION_LIMIT and not turn:
            return True
        asked += turn
    return False


def question_limit(store: Store) -> int:
    """The most questions the interview may ask now: :data:`QUESTION_LIMIT`, and
    :data:`EXTRA_QUESTIONS` more once it has checked in after reaching that limit."""
    return _question_limit(_turns_asked(_interview_events(store)))


def _question_limit(turns: list[bool]) -> int:
    return QUESTION_LIMIT + (EXTRA_QUESTIONS if _checked_in_after_limit(turns) else 0)


def must_check_in(store: Store) -> bool:
    """Whether the next interview turn must ask whether to draft rather than ask a question: the
    limit is reached and either no check-in has followed it or the extra questions are used up."""
    return _must_check_in(_turns_asked(_interview_events(store)))


def _must_check_in(turns: list[bool]) -> bool:
    asked = sum(turns)
    if asked >= QUESTION_LIMIT + EXTRA_QUESTIONS:
        return True
    return asked >= QUESTION_LIMIT and not _checked_in_after_limit(turns)


def _rules(turns: list[bool], check_in: bool) -> dict[str, Any]:
    """The turn's ``output_rules``: what the bound asks of this turn, and always that a turn the
    agent itself marks as asked for its view gives one (:data:`_ADVICE_RULES`)."""
    if check_in:
        return {"allOf": [_CHECK_IN_RULES, _ADVICE_RULES]}
    if turns and not turns[-1]:
        return {"allOf": [_AFTER_CHECK_IN_RULES, _ADVICE_RULES]}
    return _ADVICE_RULES


def _closing(turns: list[bool], check_in: bool, ready: bool) -> str | None:
    """The fixed line a turn ends with instead of the agent's own question, or ``None``.

    A forced check-in asks :data:`CHECK_IN_QUESTION`: ``ready`` alone would let a model word a
    further question as a check-in. Once nothing is left to ask, because the extra questions are
    used up or the last turn was a check-in the agent is still ready after, the turn offers the
    draft (:data:`OFFER_TO_DRAFT`) instead of asking again (#260)."""
    if check_in and sum(turns) >= QUESTION_LIMIT + EXTRA_QUESTIONS:
        return OFFER_TO_DRAFT
    if ready and turns and not turns[-1]:
        return OFFER_TO_DRAFT
    if check_in:
        return CHECK_IN_QUESTION
    return None


def _count_text(turns: list[bool], check_in: bool) -> str:
    asked, limit = sum(turns), _question_limit(turns)
    said = f"You have asked {asked} of at most {limit} questions."
    if asked >= QUESTION_LIMIT + EXTRA_QUESTIONS:
        return (
            f"{said} You may not ask more: set ready to true, confirm what you have and offer to "
            "draft the protocol now."
        )
    if check_in:
        return (
            f"{said} You must now ask whether you have enough to draft the protocol (ready: "
            'true); do not ask another question this turn, in "confirm" either: a recommendation'
            " the person asked for is given there as a statement."
        )
    if limit > QUESTION_LIMIT:
        return (
            f"{said} The person said you did not have enough yet: you may ask {limit - asked} "
            "more, then you must offer to draft."
        )
    return f"{said} You may ask {limit - asked} more before you check in."


def conversation_text(store: Store) -> str | None:
    """The scoping conversation so far and the latest summary, for the drafting agent and for
    Explore; ``None`` when there has been no conversation."""
    history = _scoping_chat(store)
    log = _summary_events(store)
    summary = _latest_understanding(log)
    if not history and not summary:
        return None
    parts = []
    if history:
        who = {"user": "Person", "agent": "You", "system": "System"}
        parts.append(
            "The conversation so far (oldest first):\n"
            + "\n".join(f"{who[m.role]}: {m.text}" for m in history)
        )
    if summary:
        parts.append("What you understood in the interview:\n" + _lines(summary))
    removed = _removed_labels(log)
    if removed:
        parts.append("Lines the person removed from that summary:\n" + _removed_text(removed))
    return "\n\n".join(parts)


def _scoping_chat(store: Store) -> list[ChatMessage]:
    return [m for m in store.read("chat") if m.stage == CHECKPOINT][-HISTORY:]


def chat_view(store: Store) -> list[ChatMessage]:
    """The project chat as the person sees it: an answer they changed shows its new wording, with
    ``edited_from`` its first one. The chat log keeps every message as it was written."""
    return _shown(store.read("chat"), store.read("events"))


def _shown(chat: list[ChatMessage], events: list[Event]) -> list[ChatMessage]:
    """``chat`` with each answer the ``events`` say was changed in its latest wording."""
    changes = {
        e.data["time"]: e.data["text"]
        for e in events
        if e.kind == ANSWER_EDITED and isinstance(e.data.get("time"), str)
    }
    if not changes:
        return chat
    return [
        m.model_copy(update={"text": changes[when], "edited_from": m.text})
        if m.role == "user" and (when := m.time.isoformat()) in changes
        else m
        for m in chat
    ]


def _is_editable(message: ChatMessage) -> bool:
    """One of the person's answers they can change: not their yes, not a note about an edit."""
    return _is_answer(message) and not message.text.startswith(EDIT_NOTE)


def _lines(items: tuple[UnderstoodItem, ...]) -> str:
    return "\n".join(
        f"- {item.label}: {item.value}"
        + (" (written by the person: keep it as it is)" if item.edited else "")
        + (f' (the person said: "{item.quote}")' if item.quote else "")
        for item in items
    )


def _is_answer(message: ChatMessage) -> bool:
    """One of the person's own messages in the interview (their yes to a restatement aside)."""
    return message.stage == CHECKPOINT and message.role == "user" and message.text != CONFIRM_REPLY


def _explained(value: object) -> str | None:
    """The agent's "why" or "example" without a label it may have put first; ``None`` if empty."""
    return _LEAD_IN.sub("", str(value or "").strip()) or None


def _flat(text: str) -> str:
    return " ".join(text.split()).casefold().strip(_QUOTE_MARKS + ".")


def _found_quote(quote: str, said: list[str]) -> str:
    """``quote`` as the person wrote it, when it is in one of their messages (spacing, case, the
    kind of apostrophe or quote mark, and surrounding quote marks aside) as whole words;
    otherwise "": a quote is never the agent's own wording."""
    words = quote.strip(_QUOTE_MARKS).split()
    if len(" ".join(words)) < 3:
        return ""
    pattern = re.compile(
        r"(?<!\w)" + r"\s+".join(_same_marks(word) for word in words) + r"(?!\w)", re.IGNORECASE
    )
    for text in said:
        found = pattern.search(" ".join(text.split()))
        if found:
            return found.group(0)  # the person's exact words, not the agent's copy of them
    return ""


def _same_marks(word: str) -> str:
    """A pattern for ``word`` in which a straight or curly apostrophe, or quote mark, matches
    either kind."""
    kinds = ("'\u2018\u2019", '"\u201c\u201d')
    return "".join(
        next((f"[{marks}]" for marks in kinds if char in marks), re.escape(char)) for char in word
    )


def _as_message(message: ChatMessage) -> Message:
    if message.role == "agent":
        return Message(role="assistant", content=message.text)
    prefix = SYSTEM_PREFIX if message.role == "system" else ""
    return Message(role="user", content=prefix + message.text)
