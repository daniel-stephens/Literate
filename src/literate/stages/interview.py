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
How to ask, and the framework for the project's review type, come from :mod:`literate.skills`
(H1-10).

Before each next question the agent checks it understood: it restates the person's answer and
asks whether that is right, and holds the question (``pending`` on the turn's ``UNDERSTOOD``
event). :func:`confirm_answer` (the person says yes) posts the held question with no model call; a
correction typed instead is an ordinary turn. A correction never rewinds the conversation: the
person says in the chat what to change, about the last answer or an earlier one, the agent restates
the corrected point, updates its summary and asks its question again, and that repeat does not
count as a new question (:func:`_is_new_question`). A turn that checks in ("do I have enough
to draft?") asks at once: the check-in is itself the confirmation.

:func:`open_interview` starts the conversation for the person: before they have said anything, it
posts a fixed first question (what the review is for), so the chat never opens empty. It costs no
model call and counts as the interview's first question.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict

from literate.core.attachments import attachments_text
from literate.core.flow import ProjectFlow
from literate.core.machine import TransitionError
from literate.core.models import ChatMessage, Event
from literate.core.store import ProjectStore
from literate.runtime.base import AgentRuntime, Message
from literate.runtime.cost import CostTracker
from literate.skills import method_for
from literate.stages.base import build_task, record_agent_run, run_agent

CHECKPOINT = "scoping"
AGENT_ID = "scoping-agent"
UNDERSTOOD = "scoping.understood"
"""The event holding the interview's latest summary."""
HISTORY = 50
"""How many scoping chat messages the interview and the drafting agent see: room for a full
interview (15 questions, their answers and the check-ins) with a margin for system messages."""
QUESTION_LIMIT = 10
"""Questions the interview may ask before it must ask whether it has enough to draft."""
EXTRA_QUESTIONS = 5
"""Further questions allowed once the person has answered that check-in."""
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
CONFIRMED = "scoping.confirmed"
"""The event recording that the person confirmed the agent's restatement of their answer."""
CONFIRM_REPLY = "Yes, that's right."
"""The person's yes, as it shows in the chat when they confirm the agent's restatement."""
CONFIRM_CHECK = "Is that right?"
ADVICE_CHECK = "Shall we go with that?"
"""Added to the agent's recommendation, when asked for one, when it does not end with a question."""
"""Added to the agent's restatement when it does not already end with a question."""
ANSWER_EDITED = "scoping.answer_edited"
"""The event recording that the person changed one of their earlier answers in the chat:
``data.time`` names the answer, ``data.previous`` and ``data.text`` its old and new wording. The
conversation is not rewound: a note at the end says what changed, and the agent replies to it."""
EDIT_NOTE = "I changed an earlier answer to: "
"""How the note about an edited answer begins in the chat."""
SUMMARY_EDITED = "scoping.summary_edited"
"""The event recording that the person changed a line of the summary on the page: ``data`` has the
whole new summary, the line's label, its previous value and its new value (``None``: removed)."""
OPENED = "scoping.opened"
"""The event that records the opening question was posted."""
READY_NOTE = (
    "That's enough for a first draft. Press Draft the protocol when you're ready, or tell me"
    " anything else to add."
)
"""What the agent says, instead of asking again, when the person has answered the check-in and
it has enough: the person starts the draft."""
CHECK_IN_QUESTION = (
    "Do I have enough to draft the protocol now, or is there anything else worth adding?"
)
"""The question a turn that must check in asks, whatever the agent wrote, so it cannot ask more."""
MAX_ITEMS = 12
_UNSET = re.compile(
    r"^\s*(not\s+(yet\s+)?(set|specified|given|known|stated)(\s+yet)?|unknown|n/a|tbd|none\s+yet)"
    r"\s*[.!]?\s*$",
    re.I,
)
"""A whole value that only says nothing is known yet; a real answer that starts so is kept."""
MAX_REPLY = 4000

INTERVIEW_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "confirm": {"type": "string", "maxLength": MAX_REPLY},
        "confirm_quote": {"type": "string", "maxLength": 300},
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
                    "quote": {"type": "string", "maxLength": 300},
                },
                "required": ["label", "value", "quote"],
                "additionalProperties": False,
            },
        },
        "ready": {"type": "boolean"},
    },
    "required": [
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
each a plain sentence on its own numbered line ("1. …"), say how they differ in a few words if
that helps, and invite them to pick one, combine them, or say it in their own words.

You may ask at most {QUESTION_LIMIT} questions. After the {QUESTION_LIMIT}th is answered, ask
whether you have enough to draft the protocol. If the person says no, you may ask at most
{EXTRA_QUESTIONS} more, then you must stop asking and offer to draft. "# Questions so far" below
says how many you have asked and what you may do now.

Keep every message short: the person reads them one at a time in a chat. "confirm" is one short
sentence (at most about 20 words), in your own words, restating what you took from the person's last
message so they can say whether you got it right; the person sees it first and is asked "Is that
right?", and sees your question only after they agree. Talk like a colleague, not a form. When the
person asks you something (what you recommend, what a term means, which option you would pick,
"anything you suggest?"), answer it in "confirm": your recommendation or answer in one or two plain
sentences with the reason, ending with a short question such as "Shall we go with that?"; never
answer a question with another list of options. Put what you recommended into "understanding", as it
is what the review uses if they agree. Otherwise, restate only when the person's message says
something new about the review; when it does not (a yes or no, "not really", "I'm not sure", a
request to rewrite, a question to you), set "confirm" to "" and answer with your question directly:
never restate a no, and never ask them to confirm what they just confirmed. Your question always
moves the interview on; it never asks again whether a restatement or a wording is right.
"confirm_quote" is the words from the person's messages your restatement rests on, copied exactly (a
short phrase or sentence), shown with it so they see what you took it from; "" when there is none.
If their last message corrects your previous restatement, or changes anything they said earlier, do
not start over: restate the corrected point in "confirm", update "understanding", and ask your last
question again, word for word, unless the correction answers it. "question" is your next question:
one plain sentence, followed by the round's checklist ("- …" lines, at most four) or, when you offer
alternatives, by up to three numbered lines of one plain sentence each; "why" is one plain sentence
on why the answer matters for the review, and "example" a short sample answer in the person's field
showing the kind of detail that helps; give both only with the first question of a round, and "" for
a follow-up, a list of alternatives, a recommendation or a check-in; when "ready" is true, it is
whether you have enough to draft the protocol now, asked at once. When "ready" is true, "confirm"
never says you have enough to draft (your question asks them that); leave it "" unless their last
message said something new to restate. The person sees "confirm", then the question; do not paste
the summary into either, as the person sees "understanding" beside the chat. Lines of
"understanding" marked as written by the person are theirs: keep them as they are unless the person
changes them in the chat.

Keep "understanding" as the full, current summary of what the person has told you so far, as short
label/value pairs, using the summary labels "# Method" names, each with "quote": the person's own
words it rests on, copied exactly from one of their messages (a short phrase or sentence, never
your wording, never "Yes, that's right."), or "" when it rests on no single message. Leave a label
out until the person has given it (never "not set" or "unknown"), and revise it as answers come
in. Set "ready" to true
when you know what "# Method" says is enough to draft, or when "# Questions so far" says you must
check in; then your question is whether to draft now, and whether there is anything else worth
adding. Before that check-in, unless they have already offered more, ask once whether there is
other information worth adding, as "# Method" describes. If the person answers that with no, set
"ready" to false and ask what is missing, within the limit. You do not draft here: the person
starts the draft. Submit with submit_output."""

_CHECK_IN_RULES: dict[str, Any] = {
    "type": "object",
    "properties": {"ready": {"const": True}},
}
"""``output_rules`` for a turn that must check in: a question instead gets a correction turn."""

_ASKS_FOR_ADVICE = re.compile(
    r"\b(recommend\w*|suggest\w*|advise|advice|your (?:call|choice|pick|view|opinion)"
    r"|you (?:pick|choose|decide)|up to you|what would you|which would you|what do you think"
    r"|whatever you think|you tell me|your best guess)\b",
    re.IGNORECASE,
)
"""A message that asks the agent for its recommendation rather than answering it."""

_OWN_ADVICE = re.compile(r"^\s*(?:i|we)(?:'d| would)?\s+(?:recommend|suggest)", re.IGNORECASE)
"""The person giving their own recommendation ("I recommend English only"): an answer."""


def _turn_rules(*, check_in: bool, advice: bool) -> dict[str, Any] | None:
    """The turn's ``output_rules``: a check-in, a recommendation, both, or none."""
    rules = [r for r, on in ((_CHECK_IN_RULES, check_in), (_ADVICE_RULES, advice)) if on]
    if not rules:
        return None
    return rules[0] if len(rules) == 1 else {"allOf": rules}


def _asks_for_advice(text: str) -> bool:
    """Whether the person's message asks the agent what it recommends."""
    return _ASKS_FOR_ADVICE.search(text) is not None and not _OWN_ADVICE.match(text)


_ANSWER_THIS = """
Your last question, the one to answer, was:
{question}
Recommend an answer to exactly that question (one of its options, or your own), even if your
summary already holds a value for it: that may be your own guess, and the person is asking you to
choose."""
"""Added to :data:`_ADVICE_NOTE` with the agent's last question."""

_ADVICE_RULES: dict[str, Any] = {
    "type": "object",
    "properties": {
        # a recommendation in the agent's own words, not an empty restatement and another list
        "confirm": {"minLength": 20, "not": {"pattern": "(^|\\n)\\s*1[.)]"}},
    },
}
"""``output_rules`` for a turn answering a request for advice: a reply without a recommendation
gets a correction turn."""

_ADVICE_NOTE = """

# The person asked for your recommendation
Their last message asks what you recommend about your last question. Answer that question now in
"confirm" (not a different one, and not whether to draft): name the one choice you would make for
this review and why, in one or two plain sentences, and end by asking whether to go
with it (for example "Shall we go with that?"). Do not offer a list of options instead. Put your
recommendation into "understanding". Your "question" is what you would ask next once they agree:
never another check of the recommendation ("Shall we use that?")."""


class UnderstoodItem(BaseModel):
    """One line of the interview's summary."""

    model_config = ConfigDict(frozen=True)

    label: str
    value: str
    quote: str = ""
    """The person's own words this line rests on, exactly as they wrote them in the interview;
    empty when the agent gave none that could be found in their messages."""
    edited: bool = False
    """The person wrote this line themselves on the page (:func:`edit_understanding`)."""


class EditError(ValueError):
    """The answer to edit is not one of the person's answers in the interview."""


class InterviewReply(BaseModel):
    """What one interview turn did."""

    model_config = ConfigDict(frozen=True)

    ok: bool
    reply: str | None = None
    understanding: tuple[UnderstoodItem, ...] = ()
    ready: bool = False
    pending: str | None = None
    """The next question, held until the person confirms the restatement (:func:`confirm_answer`);
    ``None`` when it was asked at once (a check-in)."""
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
    model: str | None = None,
    max_turns: int = 6,
    seed: int | None = None,
) -> InterviewReply:
    """One interview turn: record the person's ``text``, get the agent's reply and summary.

    With ``edit``, the time of one of the person's earlier answers, ``text`` replaces that answer's
    wording (an ``ANSWER_EDITED`` event keeps the old one; :func:`chat_view` shows the new). The
    conversation goes on: a note at the end says what changed, and the agent restates the
    corrected point and carries on from where it was.

    Raises:
        EditError: ``edit`` names none of the person's answers. Nothing is written.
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
    said_to_agent, posted_text = text, text
    edited: Event | None = None
    if edit is not None:
        target = next((m for m in chat_view(store) if m.time == edit and _is_editable(m)), None)
        if target is None:
            raise EditError("there is no answer of yours at that time to change")
        previous = target.text
        posted_text = f"{EDIT_NOTE}\u201c{text}\u201d"
        said_to_agent = f"I changed my earlier answer \u201c{previous}\u201d to: \u201c{text}\u201d"
        edited = Event(
            kind=ANSWER_EDITED,
            stage=CHECKPOINT,
            by="person",
            data={"time": edit.isoformat(), "previous": previous, "text": text},
        )
    history = _scoping_chat(store)
    documents = attachments_text(store)
    system = INTERVIEW_PROMPT + "\n\n# Method\n" + method_for(store.meta.review_type, "interview")
    if documents:
        system += f"\n\n# The person's own documents\n{documents}"
    summary = latest_understanding(store)
    if summary:
        system += "\n\n# What you have understood so far\n" + _lines(summary)
    turns = _turns_asked(store)
    last_asked = _last_question(store)
    # the person is answering a check-in: when the agent has enough, it does not ask again
    answering_check_in = interview_ready(store)
    check_in = _must_check_in(turns)
    system += "\n\n# Questions so far\n" + _count_text(turns, check_in)
    advice = edit is None and _asks_for_advice(text)
    if advice:
        system += _ADVICE_NOTE
        if last_asked and last_asked != CHECK_IN_QUESTION:
            system += _ANSWER_THIS.format(question=last_asked)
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
        output_rules=_turn_rules(check_in=check_in, advice=advice),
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
        # a turn that must check in asks the fixed question: ready alone would let a model word a
        # further question as a check-in
        question = CHECK_IN_QUESTION if check_in else str(result.output["question"]).strip()
        if bool(result.output["ready"]) and answering_check_in:
            question = READY_NOTE
        why = _LEAD_IN.sub("", str(result.output.get("why", "")).strip()) or None
        example = _LEAD_IN.sub("", str(result.output.get("example", "")).strip()) or None
        if bool(result.output["ready"]):
            why = example = None  # a check-in, or the note that it has enough, explains itself
        confirm = str(result.output["confirm"]).strip()
        said = [m.text for m in store.read("chat") if _is_answer(m)]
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
        ready = bool(result.output["ready"])
        # the restatement first, on its own; the next question waits for the person's yes, except
        # a check-in, which asks at once (it is itself the confirmation)
        # no restatement (a yes, a no, a request to rewrite): the question comes at once
        pending = None if ready or not confirm else question
        if pending and not confirm.endswith("?"):
            confirm = f"{confirm} {ADVICE_CHECK if advice else CONFIRM_CHECK}"
        posted = [confirm] if pending else [t for t in (confirm, question) if t]
        # a check-in is not one of the questions counted, nor is a question asked again after a
        # correction
        asked = not ready and _is_new_question(question, last_asked)
        for n, text in enumerate(posted):
            restating = bool(confirm) and n == 0  # the restatement, when there is one, comes first
            store.append(
                "chat",
                ChatMessage(
                    role="agent",
                    text=text,
                    stage=CHECKPOINT,
                    quote=(confirm_quote or None) if restating else None,
                    # the question explains itself: why it is asked, and an example answer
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
            question_limit=_question_limit([*turns, asked]),
            stop_reason="completed",
            cost_usd=result.cost_usd,
        )
    finally:
        record_agent_run(store, CHECKPOINT, AGENT_ID, result, usage_known=usage_known)


def _understood(store: ProjectStore) -> list[Event]:
    """The interview turns, oldest first."""
    return [e for e in store.read("events") if e.kind == UNDERSTOOD]


def _last_question(store: ProjectStore) -> str | None:
    """The question the agent asked (or holds) last, before this turn; ``None`` before the
    interview has asked anything."""
    turns = _understood(store)
    if not turns:
        return None
    last = turns[-1].data.get("question", turns[-1].data.get("pending"))
    return last if isinstance(last, str) else None


def _is_new_question(question: str, last: str | None) -> bool:
    """Whether ``question`` counts as a new one: not the last question asked again."""
    return last is None or _normal(question) != _normal(last)


def _normal(text: str) -> str:
    return " ".join(text.lower().split()).rstrip("?. ")


def latest_understanding(store: ProjectStore) -> tuple[UnderstoodItem, ...]:
    """The interview's latest summary, with the person's own edits; empty before the first
    interview turn."""
    latest = next(
        (e for e in reversed(store.read("events")) if e.kind in (UNDERSTOOD, SUMMARY_EDITED)),
        None,
    )
    if latest is None:
        return ()
    return tuple(UnderstoodItem(**item) for item in latest.data.get("understanding", []))


def edit_understanding(
    flow: ProjectFlow, label: str, value: str, *, by: str
) -> tuple[UnderstoodItem, ...]:
    """The person changes one line of the summary on the page, or adds it; an empty ``value``
    removes it. Recorded as a ``SUMMARY_EDITED`` event with the whole new summary; the agent
    keeps the line as the person wrote it.

    Raises:
        TransitionError: the project is not at scoping, or the draft awaits review or is approved.
        ValueError: no person, or an empty label.
    """
    machine = flow.machine
    if machine.current_checkpoint != CHECKPOINT or machine.status in (
        "awaiting_review",
        "approved",
    ):
        raise TransitionError("the summary can be edited only during the scoping interview")
    label, value = label.strip(), value.strip()
    if not by.strip() or not label:
        raise ValueError("an edit needs the person's name and the line's label")
    current = latest_understanding(flow.store)
    previous = next((i for i in current if i.label == label), None)
    mine = UnderstoodItem(label=label, value=value, edited=True)
    if previous is None:
        items = (*current, mine) if value else current
    else:
        items = tuple(
            (mine if i is previous else i) for i in current if not (i is previous and not value)
        )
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


def pending_question(store: ProjectStore) -> str | None:
    """The question the agent holds until the person confirms its restatement; ``None`` when
    there is none (it was confirmed, the person wrote since, or the turn asked at once)."""
    turns = _understood(store)
    if not turns or not isinstance(turns[-1].data.get("pending"), str):
        return None
    held = turns[-1]
    confirmed = any(e.kind == CONFIRMED and e.time > held.time for e in store.read("events"))
    wrote = any(m.role == "user" and m.time > held.time for m in _scoping_chat(store))
    return None if confirmed or wrote else str(held.data["pending"])


def confirm_answer(flow: ProjectFlow) -> str | None:
    """The person confirms the agent's restatement: post their yes (:data:`CONFIRM_REPLY`, as
    their own chat message) and the held question (no model call), and return the question;
    ``None``, changing nothing, when no question is held."""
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
    store.append("events", Event(kind=CONFIRMED, stage=CHECKPOINT, by="person"))
    store.append("chat", ChatMessage(role="user", text=CONFIRM_REPLY, stage=CHECKPOINT))
    held = _understood(store)[-1].data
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


def interview_ready(store: ProjectStore) -> bool:
    """Whether the latest interview turn said it has enough to draft."""
    turns = _understood(store)
    return bool(turns[-1].data.get("ready", False)) if turns else False


def open_interview(flow: ProjectFlow) -> tuple[str, ...] | None:
    """Post the opening messages when the scoping interview has not started; return them.

    It is posted only at ``scoping`` while nothing is drafted (``not_started``), before the person
    has written at scoping and before any interview turn, so calling it again does nothing and
    returns ``None``. It is recorded as the scoping agent's chat message, an ``OPENED`` event, and
    an interview turn that asked a question (with nothing understood yet).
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


def _turns_asked(store: ProjectStore) -> list[bool]:
    """Per interview turn, oldest first: whether it asked a question (``False``: a check-in)."""
    return [
        bool(e.data.get("asked", not e.data.get("ready", False)))  # events before H1-9a
        for e in _understood(store)
    ]


def questions_asked(store: ProjectStore) -> int:
    """How many questions the interview has asked; check-ins are not counted."""
    return sum(_turns_asked(store))


def _checked_in_after_limit(turns: list[bool]) -> bool:
    asked = 0
    for turn in turns:
        if asked >= QUESTION_LIMIT and not turn:
            return True
        asked += turn
    return False


def question_limit(store: ProjectStore) -> int:
    """The most questions the interview may ask now: :data:`QUESTION_LIMIT`, and
    :data:`EXTRA_QUESTIONS` more once it has checked in after reaching that limit."""
    return _question_limit(_turns_asked(store))


def _question_limit(turns: list[bool]) -> int:
    return QUESTION_LIMIT + (EXTRA_QUESTIONS if _checked_in_after_limit(turns) else 0)


def must_check_in(store: ProjectStore) -> bool:
    """Whether the next interview turn must ask whether to draft rather than ask a question: the
    limit is reached and either no check-in has followed it or the extra questions are used up."""
    return _must_check_in(_turns_asked(store))


def _must_check_in(turns: list[bool]) -> bool:
    asked = sum(turns)
    if asked >= QUESTION_LIMIT + EXTRA_QUESTIONS:
        return True
    return asked >= QUESTION_LIMIT and not _checked_in_after_limit(turns)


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
            "true); do not ask another question this turn."
        )
    if limit > QUESTION_LIMIT:
        return (
            f"{said} The person said you did not have enough yet: you may ask {limit - asked} "
            "more, then you must offer to draft."
        )
    return f"{said} You may ask {limit - asked} more before you check in."


def conversation_text(store: ProjectStore) -> str | None:
    """The scoping conversation so far and the latest summary, for the drafting agent; ``None``
    when there has been no conversation."""
    history = _scoping_chat(store)
    summary = latest_understanding(store)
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
    return "\n\n".join(parts)


def chat_view(store: ProjectStore) -> list[ChatMessage]:
    """The project chat as the person sees it: an answer they changed shows its new wording, with
    ``edited_from`` its first one. ``chat.jsonl`` keeps every message as it was written."""
    changes = {
        e.data["time"]: e.data["text"]
        for e in store.read("events")
        if e.kind == ANSWER_EDITED and isinstance(e.data.get("time"), str)
    }
    if not changes:
        return store.read("chat")
    return [
        m.model_copy(update={"text": changes[when], "edited_from": m.text})
        if m.role == "user" and (when := m.time.isoformat()) in changes
        else m
        for m in store.read("chat")
    ]


def _is_editable(message: ChatMessage) -> bool:
    """One of the person's answers they can change: not their yes, not a note about an edit."""
    return _is_answer(message) and not message.text.startswith(EDIT_NOTE)


def _scoping_chat(store: ProjectStore) -> list[ChatMessage]:
    """The scoping conversation the agents see: its last :data:`HISTORY` messages."""
    return [m for m in store.read("chat") if m.stage == CHECKPOINT][-HISTORY:]


def _lines(items: tuple[UnderstoodItem, ...]) -> str:
    return "\n".join(
        f"- {item.label}: {item.value}"
        + (" (written by the person: keep it as it is)" if item.edited else "")
        + (f' (the person said: "{item.quote}")' if item.quote else "")
        for item in items
    )


def _flat(text: str) -> str:
    return " ".join(text.split()).casefold().strip(_QUOTE_MARKS + ".")


def _is_answer(message: ChatMessage) -> bool:
    """One of the person's own messages in the interview (their yes to a restatement aside)."""
    return message.stage == CHECKPOINT and message.role == "user" and message.text != CONFIRM_REPLY


_LEAD_IN = re.compile(r"^(?:for example|for instance|e\.g\.|example|why i ask|why)\s*[:,]\s*", re.I)
"""A label the agent may put before "why" or "example", which the chat already shows."""

_QUOTE_MARKS = "\"' \u201c\u201d\u2018\u2019"


def _found_quote(quote: str, said: list[str]) -> str:
    """``quote`` as the person wrote it, when it is in one of their messages (spacing, case and
    surrounding quote marks aside); otherwise "": a quote is never the agent's own wording."""
    wanted = " ".join(quote.strip(_QUOTE_MARKS).split())
    if len(wanted) < 3:
        return ""
    for text in said:
        flat = " ".join(text.split())
        at = flat.casefold().find(wanted.casefold())
        if at >= 0:
            return flat[at : at + len(wanted)]  # the person's exact words, not the agent's copy
    return ""


def _as_message(message: ChatMessage) -> Message:
    if message.role == "agent":
        return Message(role="assistant", content=message.text)
    prefix = "[system] " if message.role == "system" else ""
    return Message(role="user", content=prefix + message.text)
