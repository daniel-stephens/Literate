"""Tests for the protocol document (H1-2a)."""

from __future__ import annotations

from typing import Any

import jsonschema
import pytest
from pydantic import ValidationError

from literate.core.protocol import (
    MAX_QUESTIONS,
    SCOPING_OUTPUT_SCHEMA,
    Criterion,
    Protocol,
    ProtocolError,
    Question,
    Recommendation,
    is_duplicate,
    merge_questions,
    normalise_question,
    parse_question_list,
    protocol_from_output,
    protocol_from_yaml,
    protocol_to_yaml,
)


def _output(**changes: Any) -> dict[str, Any]:
    output: dict[str, Any] = {
        "review_question": "How are LLMs evaluated on long-document reasoning?",
        "questions": [
            {"text": "Which benchmark is used?", "answer_type": "text"},
            {"text": "Is the benchmark released?", "answer_type": "yes_no"},
            {
                "text": "What kind of document?",
                "answer_type": "category",
                "categories": ["narrative", "technical", "legal"],
            },
        ],
        "inclusion": ["Evaluates an LLM", "Inputs over 10k tokens"],
        "exclusion": ["Not in English"],
        "recommendation": {"review_type": "scoping", "reason": "Broad, mapping question."},
        "clarifying_questions": ["Should multimodal documents count?"],
    }
    output.update(changes)
    return output


# ---- the model and its file form -----------------------------------------------------------------


def test_round_trip() -> None:
    protocol = protocol_from_output(_output())
    text = protocol_to_yaml(protocol)
    assert protocol_from_yaml(text) == protocol
    assert text.index("review_question") < text.index("questions")  # model order, not sorted
    assert protocol_to_yaml(protocol_from_yaml(text)) == text


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("questions: [unclosed", "not valid YAML"),
        ("just a string", "invalid protocol"),
        ("review_question: x\nquestions: []\n", "invalid protocol"),
        (
            "review_question: x\nquestions:\n- {id: Q1, text: a}\n- {id: Q1, text: b}\n",
            "unique",
        ),
        (
            "review_question: x\nquestions:\n- {id: Q1, text: a, duplicate_of: Q9}\n",
            "unknown question Q9",
        ),
        (
            "review_question: x\nquestions:\n- {id: Q1, text: a}\n"
            "inclusion:\n- {id: E1, text: b}\n",
            "starting with I",
        ),
        ("review_question: x\nquestions:\n- {id: Q1, text: a, extra: 1}\n", "invalid protocol"),
    ],
)
def test_bad_files(text: str, reason: str) -> None:
    with pytest.raises(ProtocolError, match=reason):
        protocol_from_yaml(text)


def test_error_message_is_short() -> None:
    with pytest.raises(ProtocolError) as info:
        protocol_from_yaml("review_question: " + "x" * 5000 + "\nquestions: []\n")
    assert len(str(info.value)) < 400


def test_models_are_frozen() -> None:
    protocol = protocol_from_output(_output())
    with pytest.raises(ValidationError):
        protocol.questions[0].text = "changed"  # type: ignore[misc]
    assert isinstance(protocol.questions, tuple)


@pytest.mark.parametrize(
    ("answer_type", "categories", "ok"),
    [
        ("text", (), True),
        ("yes_no", (), True),
        ("number", (), True),
        ("category", ("a", "b"), True),
        ("category", ("a",), False),
        ("category", ("a", "a"), False),
        ("category", ("a", " "), False),
        ("text", ("a", "b"), False),
        ("yes_no", ("yes",), False),
    ],
)
def test_answer_types(answer_type: str, categories: tuple[str, ...], ok: bool) -> None:
    data = {"id": "Q1", "text": "q", "answer_type": answer_type, "categories": categories}
    if ok:
        assert Question.model_validate(data).answer_type == answer_type
    else:
        with pytest.raises(ValueError):
            Question.model_validate(data)


def test_blank_question_refused() -> None:
    with pytest.raises(ValueError):
        Question(id="Q1", text="   ")


# ---- the agent's output --------------------------------------------------------------------------


def test_schema_is_valid_and_bounded() -> None:
    jsonschema.Draft202012Validator.check_schema(SCOPING_OUTPUT_SCHEMA)

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("type") == "array":
                assert "maxItems" in node, node
            if node.get("type") == "string" and "enum" not in node:
                assert "maxLength" in node, node
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(SCOPING_OUTPUT_SCHEMA)


def test_ids_assigned_in_order() -> None:
    protocol = protocol_from_output(_output())
    assert [q.id for q in protocol.questions] == ["Q1", "Q2", "Q3"]
    assert [c.id for c in protocol.inclusion] == ["I1", "I2"]
    assert [c.id for c in protocol.exclusion] == ["E1"]
    assert all(q.source == "agent" and q.duplicate_of is None for q in protocol.questions)
    assert protocol.questions[2].categories == ("narrative", "technical", "legal")
    assert protocol.recommendation == Recommendation(
        review_type="scoping", reason="Broad, mapping question."
    )
    assert protocol.clarifying_questions == ("Should multimodal documents count?",)


def test_clarifying_questions_optional() -> None:
    output = _output()
    del output["clarifying_questions"]
    assert protocol_from_output(output).clarifying_questions == ()


@pytest.mark.parametrize(
    "output",
    [
        _output(recommendation={"review_type": "umbrella", "reason": "x"}),
        _output(questions=[]),
        _output(questions=[{"text": "q", "answer_type": "free"}]),
        _output(questions=[{"text": "q", "answer_type": "category", "categories": ["one"]}]),
        _output(questions=[{"text": "q", "answer_type": "text", "id": "Q7"}]),
        _output(inclusion=["x" * 1001]),
        _output(questions=[{"text": "q", "answer_type": "text"}] * (MAX_QUESTIONS + 1)),
        _output(surprise=True),
        {"review_question": "x"},
        "not an object",
    ],
)
def test_invalid_output(output: Any) -> None:
    with pytest.raises(ProtocolError, match="scoping output"):
        protocol_from_output(output)


# ---- a user's question list ----------------------------------------------------------------------


def test_parse_plain_text() -> None:
    text = (
        "# My questions\n\n- Which benchmark is used?\n2. How long are the inputs?\n"
        "Q3: Is the code released?\n* Who annotated the data?\n(5) What metric?\n"
    )
    questions = parse_question_list(text.encode(), "questions.txt")
    assert [q.text for q in questions] == [
        "Which benchmark is used?",
        "How long are the inputs?",
        "Is the code released?",
        "Who annotated the data?",
        "What metric?",
    ]
    assert [q.id for q in questions] == ["Q1", "Q2", "Q3", "Q4", "Q5"]
    assert all(q.source == "user" and q.answer_type == "text" for q in questions)


def test_parse_utf8_bom() -> None:
    assert parse_question_list("﻿What?\n".encode(), "q.md")[0].text == "What?"


@pytest.mark.parametrize(
    "text",
    [
        "- Which benchmark?\n- Is it released?\n",
        "questions:\n- Which benchmark?\n- {text: 'Is it released?', answer_type: yes_no}\n",
    ],
)
def test_parse_yaml(text: str) -> None:
    questions = parse_question_list(text, "q.yaml")
    assert [q.text for q in questions] == ["Which benchmark?", "Is it released?"]
    assert all(q.source == "user" for q in questions)


def test_parse_yaml_category() -> None:
    text = "- {text: 'Domain?', answer_type: category, categories: [bio, cs]}\n"
    (question,) = parse_question_list(text, "q.yml")
    assert question.categories == ("bio", "cs")


@pytest.mark.parametrize(
    ("data", "filename", "reason"),
    [
        (b"", "q.txt", "no questions"),
        (b"# only a heading\n\n", "q.md", "no questions"),
        (b"\xff\xfe\x00", "q.txt", "not UTF-8"),
        ("[unclosed", "q.yaml", "not valid YAML"),
        ("", "q.yaml", "no questions"),
        ("a: 1", "q.yaml", "expected a list"),
        ("- [nested]", "q.yaml", "string or a mapping"),
        ("- {text: q, id: Q9}", "q.yaml", "string or a mapping"),
        ("- {text: q, answer_type: category}", "q.yaml", "two distinct categories"),
        ("\n".join(f"q{n}" for n in range(MAX_QUESTIONS + 1)), "q.txt", "at most"),
    ],
)
def test_parse_errors(data: bytes | str, filename: str, reason: str) -> None:
    with pytest.raises(ProtocolError, match=reason):
        parse_question_list(data, filename)


# ---- merging -------------------------------------------------------------------------------------


def test_normalise_and_duplicates() -> None:
    assert normalise_question("  Which BENCHMARK is used?? ") == "which benchmark is used"
    assert is_duplicate("Which benchmark is used?", "which benchmark is used")
    assert is_duplicate("Which benchmark is used?", "Which benchmarks are used?")
    assert not is_duplicate("Which benchmark is used?", "Is the code released?")


def test_merge_keeps_everything_and_flags_duplicates() -> None:
    user = parse_question_list("Which benchmark is used?\nWho funded it?\n", "q.txt")
    agent = protocol_from_output(_output()).questions
    merged = merge_questions(user, agent)
    assert [q.id for q in merged] == ["Q1", "Q2", "Q3", "Q4", "Q5"]
    assert [q.source for q in merged] == ["user", "user", "agent", "agent", "agent"]
    assert [q.text for q in merged[:2]] == ["Which benchmark is used?", "Who funded it?"]
    assert merged[2].text == "Which benchmark is used?" and merged[2].duplicate_of == "Q1"
    assert merged[3].duplicate_of is None and merged[4].duplicate_of is None
    assert merged[4].categories == ("narrative", "technical", "legal")
    # the merged set is a valid protocol
    protocol = protocol_from_output(_output()).model_copy(update={"questions": merged})
    assert protocol_from_yaml(protocol_to_yaml(protocol)).questions == merged


def test_merge_without_user_questions() -> None:
    agent = protocol_from_output(_output()).questions
    assert merge_questions((), agent) == agent


def test_merge_renumbers_user_ids() -> None:
    user = (Question(id="Q7", text="A?", source="agent"),)
    (only,) = merge_questions(user, ())
    assert only.id == "Q1" and only.source == "user"


def test_criterion_ids() -> None:
    with pytest.raises(ValueError):
        Criterion(id="X1", text="x")
    assert Criterion(id="E2", text="x").id == "E2"
    with pytest.raises(ProtocolError):
        protocol_from_yaml(
            "review_question: x\nquestions:\n- {id: Q1, text: a}\n"
            "exclusion:\n- {id: E1, text: b}\n- {id: E1, text: c}\n"
        )


def test_protocol_requires_questions() -> None:
    with pytest.raises(ValueError):
        Protocol(review_question="x", questions=())


@pytest.mark.parametrize(
    "question",
    [
        {"text": "q", "answer_type": "category", "categories": ["one"]},
        {"text": "q", "answer_type": "category", "categories": ["a", "a"]},
        {"text": "q", "answer_type": "category", "categories": ["a", " "]},
        {"text": "q", "answer_type": "category"},
        {"text": "q", "answer_type": "text", "categories": ["a", "b"]},
        {"text": "q", "answer_type": "yes_no", "categories": []},
        {"text": "   ", "answer_type": "text"},
        {"text": "q", "answer_type": "category", "categories": ["a", "b" * 201]},
    ],
)
def test_schema_refuses_what_the_model_refuses(question: dict[str, Any]) -> None:
    """The runtime only checks the schema, so the schema must reject every unusable question."""
    output = _output(questions=[question])
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(output, SCOPING_OUTPUT_SCHEMA)
    with pytest.raises(ProtocolError):
        protocol_from_output(output)


@pytest.mark.parametrize(
    "changes",
    [
        {"review_question": "  "},
        {"exclusion": [" "]},
        {"recommendation": {"review_type": "rapid", "reason": "\n"}},
        {"clarifying_questions": ["\t"]},
    ],
)
def test_blank_text_refused_everywhere(changes: dict[str, Any]) -> None:
    output = _output(**changes)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(output, SCOPING_OUTPUT_SCHEMA)
    protocol = protocol_from_output(_output())
    data = protocol.model_dump(mode="json")
    if "exclusion" in changes:
        data["exclusion"] = [{"id": "E1", "text": " "}]
    else:
        data.update(changes)
    with pytest.raises(ValidationError):
        Protocol.model_validate(data)


def test_category_length_bounded_in_the_model() -> None:
    with pytest.raises(ValidationError):
        Question(id="Q1", text="q", answer_type="category", categories=("a", "b" * 201))
    text = "- {text: q, answer_type: category, categories: [a, " + "b" * 201 + "]}"
    with pytest.raises(ProtocolError):
        parse_question_list(text, "q.yaml")


def test_hash_questions_are_not_headings() -> None:
    questions = parse_question_list("# Title\n## Part\n#\n#tags used?\n", "q.md")
    assert [q.text for q in questions] == ["#tags used?"]


# ---- suggestions (H1-6) --------------------------------------------------------------------------


def test_suggestion_shapes() -> None:
    from literate.core.protocol import Suggestion

    with pytest.raises(ValueError):
        Suggestion(id="S1", kind="inclusion", text="x", answer_type="yes_no")
    with pytest.raises(ValueError):
        Suggestion(id="S1", kind="question", text="x", answer_type="category", categories=("a",))
    assert Suggestion(id="S1", kind="question", text="x", answer_type="number").kind == "question"


def test_at_most_ten_suggestions_and_ids_unique() -> None:
    from literate.core.protocol import protocol_from_output

    output = {
        "review_question": "Q?",
        "questions": [{"text": "A?", "answer_type": "text"}],
        "inclusion": [],
        "exclusion": [],
        "recommendation": {"review_type": "scoping", "reason": "r"},
        "suggestions": {
            "inclusion": [f"I {n}" for n in range(8)],
            "exclusion": ["E a", "E b", "E c"],
        },
    }
    protocol = protocol_from_output(output)
    assert [s.id for s in protocol.suggestions] == [f"S{n}" for n in range(1, 11)]
    assert protocol.suggestions[-1].text == "E b"  # cut at ten, in order: "E c" is dropped


def test_accept_into_an_empty_criteria_list() -> None:
    from literate.core.protocol import accept_suggestion, protocol_from_output

    output = {
        "review_question": "Q?",
        "questions": [{"text": "A?", "answer_type": "text"}],
        "inclusion": [],
        "exclusion": [],
        "recommendation": {"review_type": "scoping", "reason": "r"},
        "suggestions": {"inclusion": ["Peer reviewed"]},
    }
    accepted = accept_suggestion(protocol_from_output(output), "S1")
    assert [(c.id, c.text) for c in accepted.inclusion] == [("I1", "Peer reviewed")]
    assert accepted.suggestions == ()
