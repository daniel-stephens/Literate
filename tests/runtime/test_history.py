"""A chat history that starts with the agent, in the runtimes that are not OpenAI (#668).

The scoping interview opens with the agent's own question (H9-1d), so the first interview turn's
history is three assistant messages and then the person's answer.
"""

from __future__ import annotations

from literate.runtime.anthropic_adapter import _history_to_wire
from literate.runtime.base import (
    AGENT_FIRST_CUE,
    TRANSCRIPT_NOTE,
    AgentTask,
    Message,
    transcript,
)
from literate.runtime.codex_adapter import SUBMIT_HINT, _prompt

OPENED = [
    Message(role="assistant", content="Let's pin down what this review should do."),
    Message(role="assistant", content="First: what will this review feed into?"),
    Message(role="user", content="A section of a NIST report."),
]


def test_the_anthropic_history_never_starts_with_the_assistant() -> None:
    wire = _history_to_wire(OPENED)
    assert [turn["role"] for turn in wire] == ["user", "assistant", "assistant", "user"]
    assert wire[0]["content"] == AGENT_FIRST_CUE
    # the agent's opening is still sent as the agent's, and the person's answer as theirs
    assert wire[1]["content"] == "Let's pin down what this review should do."
    assert wire[-1] == {"role": "user", "content": "A section of a NIST report."}


def test_a_history_that_starts_with_the_person_is_sent_as_it_is() -> None:
    usual = [
        Message(role="user", content="Benchmarks."),
        Message(role="assistant", content="Noted."),
    ]
    assert _history_to_wire(usual) == [
        {"role": "user", "content": "Benchmarks."},
        {"role": "assistant", "content": "Noted."},
    ]
    assert _history_to_wire([]) == []


def test_a_single_prompt_says_who_spoke_once_the_agent_has() -> None:
    assert transcript(OPENED) == (
        f"{TRANSCRIPT_NOTE}\n\n"
        "You: Let's pin down what this review should do.\n\n"
        "You: First: what will this review feed into?\n\n"
        "Person: A section of a NIST report."
    )
    assert '"You" marks your own earlier messages' in TRANSCRIPT_NOTE


def test_the_applications_notes_are_not_given_as_the_persons() -> None:
    # review of #727, R1-3: a stage marks its own notes "[system] " among the user messages
    history = [
        *OPENED,
        Message(role="user", content="[system] The scoping agent could not answer: timeout"),
        Message(role="user", content="Shall I say it again?"),
    ]
    text = transcript(history)
    assert "System: The scoping agent could not answer: timeout" in text
    assert "Person: [system]" not in text and "Person: Shall I say it again?" in text


def test_a_single_prompt_of_the_persons_messages_alone_is_unchanged() -> None:
    only = [Message(role="user", content="Screen this paper."), Message(role="user", content="")]
    assert transcript(only) == "Screen this paper."
    assert transcript([]) == ""


def test_the_codex_prompt_labels_the_agents_opening() -> None:
    task = AgentTask(
        system="You are the scoping agent.",
        messages=OPENED,
        stage="scoping",
        budget_remaining_usd=1.0,
    )
    prompt = _prompt(task)
    assert prompt.startswith("You are the scoping agent." + SUBMIT_HINT)
    assert prompt.endswith(transcript(OPENED))
    assert "You: First: what will this review feed into?" in prompt
