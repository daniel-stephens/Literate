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
answer. Asked for its view ("anything you recommend?"), the agent must give one
(:func:`_asks_for_advice`).

:func:`open_interview` starts the conversation for the person (H9-1d): before they have said
anything, it posts a fixed first question (what the review is for), so the chat never opens empty.
It costs no model call and counts as the interview's first question.
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, ConfigDict

from literate.core.attachments import attachments_text
from literate.core.decisions import require_person
from literate.core.flow import ProjectFlow
from literate.core.machine import TransitionError
from literate.core.models import ChatMessage, Event
from literate.core.store_api import Store
from literate.runtime.base import AgentRuntime, Message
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
ADVICE_CHECK = "Shall we go with that?"
"""Added to the agent's recommendation, when it was asked for one and does not end with a
question."""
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
CONFIRM_CHECK = "Is that right?"
"""Added to the agent's restatement when it does not already end with a question."""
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
a short question such as "Shall we go with that?", and put what you recommended into
"understanding"; never answer a question with another list of options. "confirm_quote" is the words
from the person's messages your restatement rests on, copied exactly (a short phrase or sentence),
shown with it so they see what you took it from; "" when there is none. If their last message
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
into either, as the person sees "understanding" beside the chat.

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
again, word for word, unless the correction answers it."""
"""Added to the system prompt when the person writes while a question is held, with the question:
it is in no chat message, so the agent would otherwise not know what to ask again."""
_NO_QUESTION = {"pattern": f"^[{_CLOSERS}]*$|[^?\uff1f{_CLOSERS}][{_CLOSERS}]*$"}
"""A ``confirm`` that is empty or does not end in a question mark, before any closing bracket or
quote."""
_CHECK_IN_RULES: dict[str, Any] = {
    "type": "object",
    "properties": {"ready": {"const": True}, "confirm": _NO_QUESTION},
}
"""``output_rules`` for a turn that must check in: a question instead, whether in ``question`` or
at the end of ``confirm``, gets a correction turn."""
_AFTER_CHECK_IN_RULES: dict[str, Any] = {
    "type": "object",
    "if": {"properties": {"ready": {"const": True}}},
    "then": {"properties": {"confirm": _NO_QUESTION}},
}
"""``output_rules`` for the turn after a check-in: if still ready, the turn ends with
:data:`OFFER_TO_DRAFT`, so ``confirm`` may not carry a question either."""


_ASKS_FOR_ADVICE = re.compile(
    r"\b(?:"
    # "what would you recommend", "anything you suggest", "which would you pick"
    r"(?:what|which|anything|something|whatever|how|do|would|could|can)\b[^.!?\n]{0,40}?"
    r"\byou(?:['\u2019]d)?\s+(?:recommend|suggest|advise|pick|choose|go\s+with|think)"
    r"|your\s+(?:recommendations?|suggestions?|advice|call|choice|pick|view|opinion|best\s+guess)"
    r"|any\s+(?:advice|suggestions?|recommendations?)"
    r"|up\s+to\s+you|you\s+(?:pick|choose|decide|tell\s+me)"
    r")\b",
    re.IGNORECASE,
)
"""A message that asks the agent for its recommendation rather than answering it: a request form
("what would you suggest", "any advice", "up to you"), never the bare words, which ordinary
answers use ("NIST's recommendations", "papers that suggest a mechanism")."""
_OWN_ADVICE = re.compile(
    r"^\s*(?:i|we)(?:['\u2019]d| would)?\s+(?:recommend|suggest)", re.IGNORECASE
)
"""The person giving their own recommendation ("I recommend English only"): an answer."""
_ADVICE_RULES: dict[str, Any] = {
    "type": "object",
    "properties": {
        # a recommendation in the agent's own words, not an empty restatement or another list
        "confirm": {"minLength": 20, "not": {"pattern": "(^|\\n)\\s*1[.)]"}},
    },
}
"""``output_rules`` for a turn answering a request for advice: a reply without a recommendation
gets a correction turn."""
_ADVICE_NOTE = """

# The person asked for your recommendation
Their last message asks what you recommend about your last question. Answer that question now in
"confirm" (not a different one, and not whether to draft): name the one choice you would make for
this review and why, in one or two plain sentences, and end by asking whether to go with it (for
example "Shall we go with that?"). Do not offer a list of options instead. Put your recommendation
into "understanding". Your "question" is what you would ask next once they agree: never another
check of the recommendation."""
_ANSWER_THIS = """
Your last question, the one to answer, was:
{question}
Recommend an answer to exactly that question (one of its options, or your own), even if your
summary already holds a value for it: that may be your own guess, and the person is asking you to
choose."""
"""Added to :data:`_ADVICE_NOTE` with the agent's last question."""
_ADVICE_HELD = """
You restated the person's answer and they have not agreed to it yet; your recommendation is about
that question and what you restated, not about the question you are holding. You hold this
question, which they have not seen. It is not the one to answer: make it your "question", to ask
once they agree with your recommendation:
{question}"""
"""Added to :data:`_ADVICE_NOTE`, in place of :data:`_HELD_NOTE`, when the person asks for a
recommendation while a question is held."""
_ADVICE_AFTER_CHECK_IN = """

# The person asked what you would add
You asked whether you have enough to draft, and their reply asks for your recommendation. In
"confirm", recommend the one thing you would still settle or add before drafting, and why, in one
or two plain sentences, ending by asking whether to go with it (for example "Shall we go with
that?"). Set "ready" to false, and make your "question" the next thing you would ask once they
agree. If you would add nothing, say so in "confirm" and still set "ready" to false: the person
decides when to draft."""
"""The advice note for the turn after a check-in: the question to answer is the check-in itself,
so the agent recommends what to add, not an answer to "do I have enough"."""
_ADVICE_AFTER_CHECK_IN_RULES: dict[str, Any] = {
    "type": "object",
    "properties": {"ready": {"const": False}, "confirm": {"minLength": 20}},
}
"""``output_rules`` for that turn: a recommendation, with the interview still open."""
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
    model: str | None = None,
    max_turns: int = 6,
    seed: int | None = None,
) -> InterviewReply:
    """One interview turn: record the person's ``text``, get the agent's reply and summary.

    Raises:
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
    history = _scoping_chat(store)
    documents = attachments_text(store)
    system = INTERVIEW_PROMPT + "\n\n# Method\n" + method_for(store.meta.review_type, "interview")
    if documents:
        system += f"\n\n# The person's own documents\n{documents}"
    recorded = store.read("events")  # one read: the summary, the count and a held question
    events = [e for e in recorded if e.kind == UNDERSTOOD]
    summary = _latest_understanding(events)
    if summary:
        system += "\n\n# What you have understood so far\n" + _lines(summary)
    turns = _turns_asked(events)
    check_in = _must_check_in(turns)
    system += "\n\n# Questions so far\n" + _count_text(turns, check_in)
    # whatever the person has written since: a turn that failed leaves the question held
    held = _held_question(recorded, None)
    last_asked = _last_question(events)
    # asked for its view, the agent must give one; a turn that must check in checks in instead
    advice = not check_in and _asks_for_advice(text)
    after_check_in = bool(turns) and not turns[-1]
    if advice and after_check_in:
        system += _ADVICE_AFTER_CHECK_IN
    elif advice and held is not None:
        # the person is looking at the restatement of their answer to the question before the
        # held one: that is what the recommendation is about
        seen = _last_question(events[:-1])
        system += _ADVICE_NOTE + (_ANSWER_THIS.format(question=seen) if seen else "")
        system += _ADVICE_HELD.format(question=held)
    elif advice:
        system += _ADVICE_NOTE + (_ANSWER_THIS.format(question=last_asked) if last_asked else "")
    elif held is not None and not check_in:
        # the person wrote instead of pressing yes: the agent has not shown this question yet
        system += _HELD_NOTE.format(question=held)
    task, tools = build_task(  # before anything is written: no brief means no turn at all
        store,
        CHECKPOINT,
        system,
        tracker,
        messages=[*(_as_message(m) for m in history), Message(role="user", content=text)],
        output_schema=INTERVIEW_OUTPUT_SCHEMA,
        output_rules=_rules(turns, check_in, advice),
        model=model,
        max_turns=max_turns,
        seed=seed,
        by=AGENT_ID,
    )
    store.append("chat", ChatMessage(role="user", text=text, stage=CHECKPOINT))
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
        # the restatement first, on its own: the question waits for the person's yes. A check-in
        # or an offer to draft asks at once, and so does a turn with nothing to restate.
        pending = question if confirm and not ready else None
        if pending and not confirm.rstrip(_CLOSER_CHARS).endswith(("?", "\uff1f")):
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
        said = [m.text for m in store.read("chat") if _is_answer(m)]  # this turn's included
        items = tuple(
            UnderstoodItem(
                label=item["label"],
                value=item["value"],
                quote=_found_quote(str(item.get("quote", "")), said),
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


def latest_understanding(store: Store) -> tuple[UnderstoodItem, ...]:
    """The interview's latest summary; empty before the first interview turn."""
    return _latest_understanding(_interview_events(store))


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


def _rules(turns: list[bool], check_in: bool, advice: bool = False) -> dict[str, Any] | None:
    """The turn's ``output_rules``: a forced check-in, or what follows a check-in and, when the
    person asked for a recommendation, that it gives one."""
    if check_in:
        return _CHECK_IN_RULES
    if turns and not turns[-1]:  # the turn after a check-in
        return _ADVICE_AFTER_CHECK_IN_RULES if advice else _AFTER_CHECK_IN_RULES
    return _ADVICE_RULES if advice else None


def _asks_for_advice(text: str) -> bool:
    """Whether the person's message asks the agent what it recommends."""
    return _ASKS_FOR_ADVICE.search(text) is not None and not _OWN_ADVICE.match(text)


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
            "true); do not ask another question this turn."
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


def _scoping_chat(store: Store) -> list[ChatMessage]:
    return [m for m in store.read("chat") if m.stage == CHECKPOINT][-HISTORY:]


def _lines(items: tuple[UnderstoodItem, ...]) -> str:
    return "\n".join(
        f"- {item.label}: {item.value}"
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
    prefix = "[system] " if message.role == "system" else ""
    return Message(role="user", content=prefix + message.text)
