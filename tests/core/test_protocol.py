"""Tests for the protocol document (H1-2a)."""

from __future__ import annotations

from typing import Any

import jsonschema
import pytest
from pydantic import ValidationError

from literate.core.protocol import (
    MAX_QUESTIONS,
    MAX_RESEARCH_QUESTIONS,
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
from tests.stages.test_scoping import EXTRACT


def _output(**changes: Any) -> dict[str, Any]:
    output: dict[str, Any] = {
        "review_question": "How are LLMs evaluated on long-document reasoning?",
        "research_questions": ["Which benchmarks are used?", "Which documents are tested?"],
        "questions": [
            {"text": "Which benchmark is used?", "answer_type": "text", **EXTRACT},
            {"text": "Is the benchmark released?", "answer_type": "yes_no", **EXTRACT},
            {
                "text": "What kind of document?",
                "answer_type": "category",
                "categories": ["narrative", "technical", "legal"],
                "kind": "extract",
                "serves": ["RQ2"],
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
        "research_questions": ["R?"],
        "questions": [{"text": "A?", "answer_type": "text", **EXTRACT}],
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
        "research_questions": ["R?"],
        "questions": [{"text": "A?", "answer_type": "text", **EXTRACT}],
        "inclusion": [],
        "exclusion": [],
        "recommendation": {"review_type": "scoping", "reason": "r"},
        "suggestions": {"inclusion": ["Peer reviewed"]},
    }
    accepted = accept_suggestion(protocol_from_output(output), "S1")
    assert [(c.id, c.text) for c in accepted.inclusion] == [("I1", "Peer reviewed")]
    assert accepted.suggestions == ()


# ---- research questions (H1-9b) ------------------------------------------------------------------


def _with_rqs(**changes: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "review_question": "How are LLMs evaluated on long documents?",
        "research_questions": [
            {"id": "RQ1", "text": "Which benchmarks are used?"},
            {"id": "RQ2", "text": "What is missing from them?"},
        ],
        "questions": [
            {"id": "Q1", "text": "Which benchmark is used?", "serves": ["RQ1"]},
            {"id": "Q2", "text": "Which tasks are never tested?", "kind": "gap", "serves": ["RQ2"]},
        ],
    }
    data.update(changes)
    return data


def test_research_questions_round_trip_and_old_protocols_still_load() -> None:
    protocol = Protocol.model_validate(_with_rqs())
    assert [r.id for r in protocol.research_questions] == ["RQ1", "RQ2"]
    assert protocol.questions[1].kind == "gap" and protocol.questions[1].serves == ("RQ2",)
    assert protocol_from_yaml(protocol_to_yaml(protocol)) == protocol
    old = protocol_from_yaml(
        "review_question: How?\nquestions:\n- id: Q1\n  text: Which benchmark?\n"
    )  # a protocol from before research questions
    assert old.research_questions == ()
    assert old.questions[0].kind == "extract" and old.questions[0].serves == ()


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        (
            {"research_questions": [{"id": "RQ1", "text": "a"}, {"id": "RQ1", "text": "b"}]},
            "research question ids must be unique",
        ),
        ({"research_questions": [{"id": "R1", "text": "a"}]}, "RQ"),
        (
            {"questions": [{"id": "Q1", "text": "Which?", "serves": ["RQ3"]}]},
            "serves unknown research question RQ3",
        ),
        (
            {"questions": [{"id": "Q1", "text": "Which?", "serves": ["RQ1", "RQ1"]}]},
            "twice",
        ),
        (
            {"questions": [{"id": "Q1", "text": "Any?", "answer_type": "yes_no", "kind": "gap"}]},
            "gap question is answered across papers as text",
        ),
        (
            {
                "research_questions": [
                    {"id": f"RQ{n}", "text": "a"} for n in range(1, MAX_RESEARCH_QUESTIONS + 2)
                ]
            },
            "at most",
        ),
    ],
)
def test_research_question_rules(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        Protocol.model_validate(_with_rqs(**changes))


def test_output_numbers_research_questions_and_maps_questions() -> None:
    output = _output(
        questions=[
            {"text": "Which benchmark is used?", "answer_type": "text", **EXTRACT},
            {
                "text": "Which document types are never tested?",
                "answer_type": "text",
                "kind": "gap",
                "serves": ["RQ1", "RQ2"],
            },
        ]
    )
    protocol = protocol_from_output(output)
    assert [(r.id, r.text) for r in protocol.research_questions] == [
        ("RQ1", "Which benchmarks are used?"),
        ("RQ2", "Which documents are tested?"),
    ]
    assert [(q.kind, q.serves) for q in protocol.questions] == [
        ("extract", ("RQ1",)),
        ("gap", ("RQ1", "RQ2")),
    ]


@pytest.mark.parametrize(
    "output",
    [
        _output(research_questions=[]),
        {k: v for k, v in _output().items() if k != "research_questions"},
        _output(questions=[{"text": "Which?", "answer_type": "text"}]),  # no kind or serves
        _output(
            questions=[{"text": "Which?", "answer_type": "text", "kind": "extract", "serves": []}]
        ),
        _output(
            questions=[{"text": "Any?", "answer_type": "yes_no", "kind": "gap", "serves": ["RQ1"]}]
        ),
        _output(
            questions=[
                {
                    "text": "Which?",
                    "answer_type": "category",
                    "categories": ["a", "b"],
                    "kind": "gap",
                    "serves": ["RQ1"],
                }
            ]
        ),
    ],
)
def test_output_must_map_every_question(output: dict[str, Any]) -> None:
    with pytest.raises(ProtocolError, match="scoping output"):
        protocol_from_output(output)


def test_output_refuses_a_research_question_that_does_not_exist() -> None:
    output = _output(
        questions=[{"text": "Which?", "answer_type": "text", "kind": "extract", "serves": ["RQ3"]}]
    )  # two research questions drafted
    with pytest.raises(ProtocolError, match="unknown research question RQ3"):
        protocol_from_output(output)


def test_a_persons_yaml_list_may_set_the_kind() -> None:
    (gap,) = parse_question_list(
        "- text: Which populations are missing?\n  kind: gap\n", "mine.yaml"
    )
    assert gap.kind == "gap" and gap.serves == () and gap.source == "user"


def test_output_refuses_a_research_question_no_question_serves() -> None:
    output = _output(  # RQ2 is drafted but nothing serves it
        questions=[{"text": "Which?", "answer_type": "text", "kind": "extract", "serves": ["RQ1"]}]
    )
    with pytest.raises(ProtocolError, match="no question serves RQ2"):
        protocol_from_output(output)


def test_a_protocol_needs_an_extract_question() -> None:
    data = _with_rqs(
        questions=[{"id": "Q1", "text": "Which tasks are never tested?", "kind": "gap"}]
    )
    with pytest.raises(ValidationError, match="at least one extract question"):
        Protocol.model_validate(data)
    both = Protocol.model_validate(_with_rqs())
    assert [q.id for q in both.extract_questions] == ["Q1"]
    assert [q.id for q in both.gap_questions] == ["Q2"]


# ---- #224: what changed between two drafts ------------------------------------------------------


def _draft(**changes: Any) -> Any:
    from tests.stages.test_scoping import _output

    return protocol_from_output(_output(**changes))


def test_protocol_changes_nothing_changed() -> None:
    from literate.core.protocol import protocol_changes

    assert protocol_changes(_draft(), _draft()) == ()
    # clarifying questions are asked in the chat, not part of what the draft says
    assert protocol_changes(_draft(), _draft(clarifying_questions=[])) == ()


def test_protocol_changes_names_each_part_by_text() -> None:
    from literate.core.protocol import protocol_changes

    old = _draft()
    new = _draft(
        review_question="How are LLMs evaluated on long documents?",
        questions=[  # the first question removed: ids shift, but texts match
            {"text": "Is the benchmark released?", "answer_type": "text", **EXTRACT},
            {"text": "Which tasks are measured?", "answer_type": "text", **EXTRACT},
        ],
        inclusion=["Evaluates an LLM", "Published 2019 or later"],
        exclusion=[],
        recommendation={"review_type": "systematic", "reason": "Effects."},
    )
    assert protocol_changes(old, new) == (
        "Review question: now “How are LLMs evaluated on long documents?”",
        "Questions: added “Which tasks are measured?”; removed “Which benchmark is used?”; "
        "changed “Is the benchmark released?”",  # its answer type
        "Inclusion: added “Published 2019 or later”",
        "Exclusion: removed “Written in a language other than English”",
        "Recommended review type: now systematic",
    )


def test_protocol_changes_shortens_long_lists_and_texts() -> None:
    from literate.core.protocol import protocol_changes

    long = "A criterion " + "that goes on " * 10
    new = _draft(inclusion=["Evaluates an LLM", *(f"Criterion {n}" for n in range(5)), long])
    (line,) = protocol_changes(_draft(), new)
    assert line.startswith(
        "Inclusion: added “Criterion 0”, “Criterion 1”, “Criterion 2” and 3 more"
    )
    rq = protocol_changes(_draft(), _draft(research_questions=[long]))
    assert rq[0].startswith("Research questions: added “A criterion that goes on")
    assert "…”" in rq[0] and "removed “Which benchmarks are used, and are they open?”" in rq[0]


def test_protocol_changes_serves_recommendation_and_outcome_descriptions() -> None:
    # #425 R1-1, R1-2: what a reader sees, even when no text changed
    from literate.core.protocol import Outcome, protocol_changes

    old = _draft(
        research_questions=["Which benchmarks?", "Are they open?"],
        questions=[
            {"text": "Which benchmark is used?", "answer_type": "text", **EXTRACT},
            {
                "text": "Is the benchmark released?",
                "answer_type": "text",
                "kind": "extract",
                "serves": ["RQ1", "RQ2"],
            },
        ],
    )
    moved = old.questions[0].model_copy(update={"serves": ("RQ1", "RQ2")})
    new = old.model_copy(update={"questions": (moved, old.questions[1]), "recommendation": None})
    assert protocol_changes(old, new) == (
        "Questions: changed “Which benchmark is used?”",
        "Recommended review type: none recommended now",
    )
    with_outcome = old.model_copy(update={"outcomes": (Outcome(id="O1", name="Accuracy"),)})
    described = with_outcome.model_copy(
        update={"outcomes": (Outcome(id="O1", name="Accuracy", description="Exact match"),)}
    )
    assert protocol_changes(with_outcome, described) == ("Outcomes: changed “Accuracy”",)
    assert protocol_changes(old, with_outcome) == ("Outcomes: added “Accuracy”",)
